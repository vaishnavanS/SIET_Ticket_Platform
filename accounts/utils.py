import ipaddress
import logging
import re
import smtplib
import socket
from datetime import timedelta
from email.utils import formataddr
from urllib.parse import urlparse

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import EmailMultiAlternatives, get_connection
from django.core.signing import BadSignature, SignatureExpired, TimestampSigner
from django.core.validators import URLValidator, validate_email
from django.db import models, transaction
from django.urls import reverse
from django.utils import timezone

logger = logging.getLogger(__name__)
signer = TimestampSigner(salt='siet-email-verification')

SENSITIVE_NOTIFICATION_TYPES = {'password_reset', 'email_verification'}
ALLOWED_SMTP_PORTS = {25, 465, 587, 2525}


def sanitize_header_text(value: str, max_length: int = 100) -> str:
    """Strip CR/LF and angle brackets from email display headers to prevent header injection."""
    cleaned = re.sub(r'[\r\n<>]+', ' ', str(value or '')).strip()
    return cleaned[:max_length] or 'SIET Helpdesk'


def validate_smtp_host(host: str) -> str:
    """
    Validate an SMTP hostname/IP to mitigate SSRF against loopback, cloud metadata
    (169.254.169.254), and internal private services unless ALLOW_PRIVATE_SMTP_HOSTS=True.
    """
    host = (host or '').strip()
    if not host or any(c.isspace() or ord(c) < 32 for c in host) or len(host) > 255:
        raise ValidationError("Invalid SMTP hostname.")
    if '/' in host or '@' in host or ':' in host:
        raise ValidationError("SMTP host must be a plain hostname or IPv4 address (without scheme or port).")

    allow_private = bool(getattr(settings, 'ALLOW_PRIVATE_SMTP_HOSTS', False))

    def _check_ip(ip_obj):
        if ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_unspecified:
            raise ValidationError("SMTP host resolves to a restricted link-local/metadata IP address.")
        if not allow_private and (ip_obj.is_loopback or ip_obj.is_private or ip_obj.is_reserved):
            raise ValidationError(
                "SMTP host resolves to a private or loopback IP address. "
                "Set ALLOW_PRIVATE_SMTP_HOSTS=True if using an internal campus mail relay."
            )

    try:
        _check_ip(ipaddress.ip_address(host))
        return host
    except ValueError:
        pass

    lower = host.lower()
    if not allow_private and lower in ('localhost', 'localhost.localdomain'):
        raise ValidationError("Loopback SMTP hosts are disabled.")

    # Resolve DNS when reachable (skip blocking error if offline/sandboxed; check any returned IPs)
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        for info in infos:
            addr = info[4][0]
            try:
                _check_ip(ipaddress.ip_address(addr))
            except ValueError:
                continue
    except socket.gaierror:
        # Hostname syntax validated; actual connect will fail if unresolvable
        pass
    return host


def validate_site_url(url: str) -> str:
    """Validate an HTTP/HTTPS base URL (blocks javascript:, data:, CRLF, and malformed URLs)."""
    url = (url or '').strip().rstrip('/')
    if not url:
        return ''
    if any(c in url for c in ('\r', '\n', ' ', '\t')):
        raise ValidationError("Base URL contains invalid whitespace or control characters.")
    validator = URLValidator(schemes=['http', 'https'])
    validator(url)
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise ValidationError("Base URL must use http:// or https:// with a valid host.")
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip('/')


def get_lan_ip():
    """Detects the primary active LAN IP address (used only in DEBUG fallback)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(1.0)
        s.connect(('8.8.8.8', 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return '127.0.0.1'


def get_site_base_url(request=None):
    """
    Returns the canonical absolute base URL for links in outgoing emails.
    Priority:
      1. Configured SiteEmailSetting.site_url (validated http/https)
      2. settings.SITE_BASE_URL (environment canonical URL)
      3. Validated request host (only against ALLOWED_HOSTS; never probes 8.8.8.8 unless DEBUG)
    """
    try:
        from accounts.models import SiteEmailSetting
        setting = SiteEmailSetting.get_setting()
        if setting.site_url and setting.site_url.strip():
            return validate_site_url(setting.site_url)
    except Exception:
        pass

    env_base = (getattr(settings, 'SITE_BASE_URL', '') or '').strip().rstrip('/')
    if env_base:
        return env_base

    if request:
        try:
            host = request.get_host()
            if getattr(settings, 'DEBUG', False) and ('localhost' in host or '127.0.0.1' in host):
                lan_ip = get_lan_ip()
                port = request.get_port()
                port_suffix = f":{port}" if port and str(port) not in ('80', '443') else ""
                return f"{request.scheme}://{lan_ip}{port_suffix}"
            return request.build_absolute_uri('/').rstrip('/')
        except Exception:
            pass

    if getattr(settings, 'DEBUG', False):
        return f"http://{get_lan_ip()}:8000"
    return "https://localhost"


def get_site_email_connection():
    """
    Returns configured (connection, from_email_string, site_name)
    based on admin-configured SiteEmailSetting.
    """
    try:
        from accounts.models import SiteEmailSetting
        email_cfg = SiteEmailSetting.get_setting()
        safe_name = sanitize_header_text(email_cfg.site_name)
        from_email = (email_cfg.from_email or '').strip()
        validate_email(from_email)
        from_header = formataddr((safe_name, from_email))

        if email_cfg.smtp_backend != 'smtp':
            if getattr(settings, 'EMAIL_BACKEND', '') == 'django.core.mail.backends.locmem.EmailBackend':
                conn = get_connection('django.core.mail.backends.locmem.EmailBackend')
            else:
                conn = get_connection('django.core.mail.backends.console.EmailBackend')
            return conn, from_header, safe_name

        safe_host = validate_smtp_host(email_cfg.smtp_host)
        use_ssl = bool(email_cfg.smtp_use_ssl)
        use_tls = bool(email_cfg.smtp_use_tls) and not use_ssl
        # Preserve spaces in non-Gmail passwords; trim outer whitespace only
        raw_pwd = (email_cfg.smtp_password or '').strip()
        if safe_host.lower().endswith('gmail.com'):
            raw_pwd = raw_pwd.replace(' ', '')

        conn = get_connection(
            'django.core.mail.backends.smtp.EmailBackend',
            host=safe_host,
            port=email_cfg.smtp_port,
            username=(email_cfg.smtp_user or '').strip(),
            password=raw_pwd,
            use_tls=use_tls,
            use_ssl=use_ssl,
            timeout=10,
        )
        return conn, from_header, safe_name
    except Exception as e:
        logger.warning(f"Falling back to default settings email backend: {e}")
        return get_connection(), getattr(settings, 'DEFAULT_FROM_EMAIL', 'SIET Helpdesk <helpdesk@siet.ac.in>'), "SIET Helpdesk"


def generate_verification_token(user):
    """Generate a signed verification token bound to user ID, normalized email, and profile state."""
    profile = getattr(user, 'profile', None)
    state_stamp = int(profile.updated_at.timestamp()) if (profile and profile.updated_at) else 0
    payload = f"{user.id}:{(user.email or '').strip().lower()}:{state_stamp}"
    return signer.sign(payload)


def verify_token(token, max_age_seconds=86400):
    """
    Verify and unpack a signed token within the expiry window (default 24h).
    Returns (user_id, email) or (None, None) if invalid/expired.
    Supports both 3-part state-bound tokens and legacy 2-part tokens.
    """
    try:
        original = signer.unsign(token, max_age=max_age_seconds)
        parts = original.split(':')
        if len(parts) == 3:
            uid, email, stamp = int(parts[0]), parts[1].strip().lower(), int(parts[2])
            from django.contrib.auth.models import User
            user = User.objects.filter(pk=uid, email__iexact=email).select_related('profile').first()
            if not user or not user.is_active:
                return None, None
            profile = getattr(user, 'profile', None)
            if not profile or not profile.is_active or profile.is_suspended:
                return None, None
            # Reject replay if already verified or profile updated after token issuance
            if profile.is_email_verified:
                return None, None
            current_stamp = int(profile.updated_at.timestamp()) if profile.updated_at else 0
            if stamp and abs(current_stamp - stamp) > 5:
                return None, None
            return uid, email
        if len(parts) == 2:
            return int(parts[0]), parts[1].strip().lower()
    except (BadSignature, SignatureExpired, ValueError) as e:
        logger.warning(f"Verification token failed validation: {e}")
    return None, None


def send_verification_email(request, user):
    """Queues an email verification link to the user's registered college email."""
    if not user.email:
        return False, "No email address is associated with this account."

    token = generate_verification_token(user)
    base_url = get_site_base_url(request)
    path = reverse('accounts:verify_email', kwargs={'token': token})
    verify_url = f"{base_url}{path}"
    user_display = user.get_full_name() or user.username

    _, _, site_name = get_site_email_connection()

    subject = f"[{site_name}] Verify your email address"
    body = f"""Hello {user_display},

Thank you for using the {site_name} Platform.

Please verify that '{user.email}' is your active email address by clicking the link below:

{verify_url}

This verification link is secure and will expire in 24 hours.

Best regards,
{site_name} Administration
"""

    try:
        queue_email(
            recipient_email=user.email,
            recipient_name=user_display,
            subject=subject,
            body=body,
            notification_type='email_verification',
        )
        return True, f"Verification link has been queued and will be sent to {user.email}. Please check your inbox."
    except Exception as e:
        logger.error(f"Failed to queue email verification to {user.email}: {e}")
        return False, "Could not dispatch verification email. Please contact administrator."


def _build_email_message(queued_email, from_header, connection):
    """Build proper MIME message preserving both plain-text body and HTML alternative."""
    msg = EmailMultiAlternatives(
        subject=queued_email.subject,
        body=queued_email.body,
        from_email=from_header or getattr(settings, 'DEFAULT_FROM_EMAIL', 'helpdesk@siet.ac.in'),
        to=[queued_email.recipient_email],
        connection=connection,
    )
    if queued_email.html_message:
        msg.attach_alternative(queued_email.html_message, "text/html")
    return msg


def _mark_email_sent(queued_email):
    """Mark EmailQueue item as SENT and redact sensitive one-time auth token bodies."""
    from accounts.models import EmailQueue
    queued_email.status = EmailQueue.Status.SENT
    queued_email.sent_at = timezone.now()
    queued_email.locked_at = None
    queued_email.next_retry_at = None
    queued_email.error_message = ''
    update_fields = ['status', 'sent_at', 'locked_at', 'next_retry_at', 'error_message']
    if queued_email.notification_type in SENSITIVE_NOTIFICATION_TYPES:
        queued_email.body = '[Redacted sensitive authentication message after delivery]'
        queued_email.html_message = ''
        update_fields.extend(['body', 'html_message'])
    queued_email.save(update_fields=update_fields)


def _mark_email_failed(queued_email, error_text, is_explicit_retry=False):
    """Record delivery failure with exponential backoff; mark FAILED once max_attempts reached."""
    from accounts.models import EmailQueue
    queued_email.attempts += 1
    queued_email.error_message = str(error_text)[:2000]
    queued_email.locked_at = None
    if queued_email.attempts >= queued_email.max_attempts:
        queued_email.status = EmailQueue.Status.FAILED
        queued_email.next_retry_at = None
    else:
        queued_email.status = EmailQueue.Status.PENDING
        backoff_seconds = min(3600, 60 * (2 ** (queued_email.attempts - 1)))
        queued_email.next_retry_at = timezone.now() + timedelta(seconds=backoff_seconds)
    queued_email.save(update_fields=['attempts', 'error_message', 'status', 'locked_at', 'next_retry_at'])


def queue_email(recipient_email, subject, body, html_message=None, recipient_name='', ticket=None, notification_type='general'):
    """
    Saves an outgoing email to the EmailQueue table for asynchronous dispatch.
    Never blocks web requests on external SMTP I/O.
    """
    from accounts.models import EmailQueue
    queued = EmailQueue.objects.create(
        recipient_email=(recipient_email or '').strip().lower(),
        recipient_name=(recipient_name or '')[:150],
        subject=(subject or '')[:255],
        body=body,
        html_message=html_message or '',
        ticket=ticket,
        notification_type=notification_type,
        status=EmailQueue.Status.PENDING,
    )

    # In unit tests using locmem backend, dispatch immediately in-memory so mail.outbox populates.
    if getattr(settings, 'EMAIL_BACKEND', '') == 'django.core.mail.backends.locmem.EmailBackend':
        try:
            dispatch_single_queued_email(queued)
        except Exception as e:
            logger.warning(f"Failed to auto-dispatch queued email in locmem test mode: {e}")

    return queued


def dispatch_single_queued_email(queued_email, connection=None, from_header=None):
    """Dispatch a single EmailQueue item safely using EmailMultiAlternatives."""
    conn = connection
    hdr = from_header
    if conn is None:
        conn, hdr, _ = get_site_email_connection()

    try:
        msg = _build_email_message(queued_email, hdr, conn)
        msg.send(fail_silently=False)
        _mark_email_sent(queued_email)
        return True
    except Exception as e:
        _mark_email_failed(queued_email, e)
        raise


def process_email_queue(limit=50, retry_failed=False, email_ids=None):
    """
    Concurrently safe batch processor for EmailQueue.
    1. Reclaims stuck SENDING items older than 5 minutes.
    2. Atomically claims a batch with `select_for_update(skip_locked=True)` and transitions
       claimed rows to `SENDING` BEFORE opening SMTP (prevents duplicate emails across overlapping
       cron runs / Celery workers / admin UI triggers).
    3. When `retry_failed=True`, genuinely retries `FAILED` rows by resetting them for another pass.
    """
    from accounts.models import EmailQueue

    now = timezone.now()
    stale_cutoff = now - timedelta(minutes=5)

    with transaction.atomic():
        # Reclaim orphaned SENDING rows left behind by a killed worker
        EmailQueue.objects.filter(
            status=EmailQueue.Status.SENDING,
            locked_at__lt=stale_cutoff,
        ).update(status=EmailQueue.Status.PENDING, locked_at=None)

        due_q = models.Q(next_retry_at__isnull=True) | models.Q(next_retry_at__lte=now)
        if retry_failed:
            # Include pending rows (below max_attempts) AND explicitly retried failed rows
            base_qs = EmailQueue.objects.filter(
                (models.Q(status=EmailQueue.Status.PENDING, attempts__lt=models.F('max_attempts')) & due_q)
                | models.Q(status=EmailQueue.Status.FAILED)
            )
        else:
            base_qs = EmailQueue.objects.filter(
                models.Q(status=EmailQueue.Status.PENDING, attempts__lt=models.F('max_attempts')) & due_q
            )

        if email_ids is not None:
            base_qs = base_qs.filter(pk__in=email_ids)

        qs = base_qs.select_for_update(skip_locked=True).order_by('created_at')[:limit]
        emails = list(qs)
        if not emails:
            return {'processed': 0, 'sent': 0, 'failed': 0}

        claimed_ids = [em.pk for em in emails]
        if retry_failed:
            # Give previously exhausted FAILED rows a fresh attempt budget
            for em in emails:
                if em.status == EmailQueue.Status.FAILED and em.attempts >= em.max_attempts:
                    em.max_attempts = em.attempts + 1
                    EmailQueue.objects.filter(pk=em.pk).update(max_attempts=em.max_attempts)

        EmailQueue.objects.filter(pk__in=claimed_ids).update(
            status=EmailQueue.Status.SENDING,
            locked_at=now,
        )
        for em in emails:
            em.status = EmailQueue.Status.SENDING
            em.locked_at = now

    conn, from_header, _ = get_site_email_connection()
    sent_count = 0
    fail_count = 0

    try:
        conn.open()
    except Exception as e:
        logger.error(f"Failed to open email connection for queue dispatch: {e}")
        for em in emails:
            _mark_email_failed(em, f"Connection error: {e}")
            fail_count += 1
        return {'processed': len(emails), 'sent': 0, 'failed': fail_count}

    try:
        for em in emails:
            try:
                msg = _build_email_message(em, from_header, conn)
                msg.send(fail_silently=False)
                _mark_email_sent(em)
                sent_count += 1
            except smtplib.SMTPServerDisconnected:
                # Reconnect once if remote SMTP closed an idle/dropped socket mid-batch
                try:
                    conn.close()
                    conn.open()
                    msg = _build_email_message(em, from_header, conn)
                    msg.send(fail_silently=False)
                    _mark_email_sent(em)
                    sent_count += 1
                except Exception as retry_err:
                    _mark_email_failed(em, retry_err)
                    fail_count += 1
            except Exception as e:
                _mark_email_failed(em, e)
                fail_count += 1
    finally:
        try:
            conn.close()
        except Exception:
            pass

    return {'processed': len(emails), 'sent': sent_count, 'failed': fail_count}
