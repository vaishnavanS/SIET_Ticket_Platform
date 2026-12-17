import functools
import hashlib
import ipaddress
import logging
import re
import time
from django.conf import settings
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.password_validation import validate_password
from django.contrib import messages
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.views.decorators.http import require_http_methods
from django.views.decorators.csrf import csrf_protect
from django.middleware.csrf import get_token
from django.contrib.auth.views import PasswordResetView, PasswordResetConfirmView
from django.db import IntegrityError, transaction
from django.db.models import Count, Q, ProtectedError
from django.core.cache import cache
from django.core.paginator import Paginator
from django.urls import reverse, reverse_lazy
from .context_processors import is_active_admin
from .forms import AdminUserCreationForm, SelfRegistrationForm, CategoryForm, classify_college_email
from .models import UserProfile, UserRole, AccountType
from tickets.models import Category, Ticket, TicketStatus
from tickets.privacy import get_display_reporter, get_display_technician

logger = logging.getLogger(__name__)

# Security: Rate limiting constants (Campus-NAT safe)
MAX_LOGIN_ATTEMPTS = 5
MAX_IP_LOGIN_ATTEMPTS = 100  # High NAT-safe IP ceiling for shared campus Wi-Fi egress
LOGIN_LOCKOUT_SECONDS = 300  # 5 minutes temporary lockout
AUTH_EMAIL_RATE_LIMIT = 5    # Max auth emails (register/resend/reset) per IP per 10 min
AUTH_EMAIL_WINDOW_SECONDS = 600


def _sanitize_log(value, max_len=100):
    """Strip CR/LF/tabs before logging untrusted values to prevent CRLF log injection."""
    return re.sub(r'[\r\n\t]+', ' ', str(value or '')).strip()[:max_len]


def _atomic_cache_incr(key, timeout):
    """Atomically increment a cache counter (safe on Redis/Valkey and LocMemCache)."""
    cache.add(key, 0, timeout=timeout)
    try:
        return cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=timeout)
        return 1


def _parse_int_pk(raw_value):
    s = str(raw_value or '').strip()
    return int(s) if s.isdigit() else None


def get_client_ip(request):
    """
    Retrieve validated client IP address, trusting X-Forwarded-For / X-Real-IP ONLY when
    REMOTE_ADDR is an explicitly trusted reverse proxy (e.g. host Nginx).
    Prevents X-Forwarded-For spoofing and CRLF header injection.
    """
    remote_addr = (request.META.get('REMOTE_ADDR') or '127.0.0.1').strip()
    trusted_proxies = getattr(settings, 'TRUSTED_PROXY_IPS', {'127.0.0.1', '::1'})

    candidate = remote_addr
    if remote_addr in trusted_proxies:
        xff = request.META.get('HTTP_X_FORWARDED_FOR', '')
        if xff:
            # Walk rightmost-to-leftmost to skip trusted proxies and find the real client hop
            hops = [h.strip() for h in xff.split(',') if h.strip()]
            for hop in reversed(hops):
                if hop not in trusted_proxies:
                    candidate = hop
                    break
        elif request.META.get('HTTP_X_REAL_IP'):
            candidate = request.META.get('HTTP_X_REAL_IP', '').strip()

    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        try:
            return str(ipaddress.ip_address(remote_addr))
        except ValueError:
            return '127.0.0.1'


def admin_required(view_func):
    """Allow only active, non-suspended users with the canonical admin role."""
    @functools.wraps(view_func)
    @login_required(login_url='accounts:login')
    def wrapped_view(request, *args, **kwargs):
        if not is_active_admin(request.user):
            return redirect('accounts:dashboard')
        return view_func(request, *args, **kwargs)
    return wrapped_view


def instructor_required(view_func):
    """Allow only active, non-suspended users with the Instructor (Incharge) role."""
    @functools.wraps(view_func)
    @login_required(login_url='accounts:login')
    def wrapped_view(request, *args, **kwargs):
        profile = getattr(request.user, 'profile', None)
        if not request.user.is_active or not profile or not profile.is_active or profile.is_suspended or profile.role != UserRole.INSTRUCTOR:
            return redirect('accounts:dashboard')
        return view_func(request, *args, **kwargs)
    return wrapped_view


def technician_required(view_func):
    """Allow only active, non-suspended users with the Technician role."""
    @functools.wraps(view_func)
    @login_required(login_url='accounts:login')
    def wrapped_view(request, *args, **kwargs):
        profile = getattr(request.user, 'profile', None)
        if not request.user.is_active or not profile or not profile.is_active or profile.is_suspended or profile.role != UserRole.TECHNICIAN:
            return redirect('accounts:dashboard')
        return view_func(request, *args, **kwargs)
    return wrapped_view


def normal_user_required(view_func):
    """Allow only active, non-suspended users whose role is Normal User."""
    @functools.wraps(view_func)
    @login_required(login_url='accounts:login')
    def wrapped_view(request, *args, **kwargs):
        profile = getattr(request.user, 'profile', None)
        if not request.user.is_active or not profile or not profile.is_active or profile.is_suspended or profile.role != UserRole.NORMAL_USER:
            return redirect('accounts:dashboard')
        return view_func(request, *args, **kwargs)
    return wrapped_view


def _get_lockout_remaining_seconds(lockout_key):
    """Return remaining lockout seconds for a cached lockout entry, or 0 if not locked."""
    lockout_value = cache.get(lockout_key)
    if not lockout_value:
        return 0
    if isinstance(lockout_value, (int, float)) and not isinstance(lockout_value, bool):
        remaining = int(lockout_value - time.time())
        if remaining <= 0:
            cache.delete(lockout_key)
            return 0
        return remaining
    return LOGIN_LOCKOUT_SECONDS


def _login_identity_key(ip, identifier):
    norm = (identifier or '').strip().lower()
    digest = hashlib.sha256(norm.encode('utf-8')).hexdigest()[:16]
    return f"login_attempts_{ip}_{digest}", f"login_lockout_{ip}_{digest}"


@require_http_methods(["GET", "POST"])
@csrf_protect
def login_view(request):
    """
    Campus-NAT safe login view:
      - Rate limits per (identifier, IP) at 5 attempts / 5 min so one student's typos
        behind campus NAT never lock out the other 5,500+ users on the same Wi-Fi egress IP.
      - Enforces a separate high IP-level burst cap (100 attempts / 5 min) against spraying.
      - Uses atomic cache increments and dummy password hashing to avoid email timing oracles.
    """
    if request.user.is_authenticated:
        return redirect('accounts:dashboard')

    ip = get_client_ip(request)
    ip_lockout_key = f"login_ip_lockout_{ip}"
    ip_attempts_key = f"login_ip_attempts_{ip}"

    remaining_ip_lockout = _get_lockout_remaining_seconds(ip_lockout_key)
    if remaining_ip_lockout > 0:
        if request.method == 'POST':
            logger.warning("Blocked login attempt from burst-locked IP %s", ip)
        return render(request, 'accounts/login.html', {
            'is_locked_out': True,
            'lockout_remaining_seconds': remaining_ip_lockout,
        })

    entered_username = ''
    if request.method == 'POST':
        username = request.POST.get('username', '').strip()
        entered_username = username
        password = request.POST.get('password', '')
        safe_username = _sanitize_log(username)

        acct_attempts_key, acct_lockout_key = _login_identity_key(ip, username)
        remaining_acct_lockout = _get_lockout_remaining_seconds(acct_lockout_key)
        if remaining_acct_lockout > 0:
            logger.warning("Blocked login attempt for locked identifier '%s' from IP %s", safe_username, ip)
            return render(request, 'accounts/login.html', {
                'is_locked_out': True,
                'lockout_remaining_seconds': remaining_acct_lockout,
                'entered_username': entered_username,
            })

        # Authenticate via college email (case-insensitive) or username
        user = None
        if '@' in username:
            user_obj = User.objects.filter(email__iexact=username).first()
            if user_obj:
                user = authenticate(request, username=user_obj.username, password=password)
            else:
                # Timing-side-channel mitigation: run password hasher even on missing email
                User().set_password(password)
        else:
            user = authenticate(request, username=username, password=password)

        if user is not None:
            try:
                profile = user.profile
                if not user.is_active or not profile.is_active or profile.is_suspended:
                    messages.error(request, 'Your account is inactive or suspended. Please contact admin.')
                    return redirect('accounts:login')
                is_admin_acct = user.is_superuser or (user.is_staff and profile.role == UserRole.ADMIN)
                if not is_admin_acct and user.email and not classify_college_email(user.email):
                    messages.error(
                        request,
                        'Only official @srishakthi.ac.in (Students) and @siet.ac.in (Staff) email accounts are permitted to sign in.'
                    )
                    return render(request, 'accounts/login.html', {'entered_username': entered_username})
                if profile.requires_email_verification and not profile.is_email_verified:
                    messages.error(
                        request,
                        'Please verify your college email address using the link sent to your inbox before signing in.'
                    )
                    return render(request, 'accounts/login.html', {
                        'entered_username': entered_username,
                        'unverified_email': user.email,
                    })
            except UserProfile.DoesNotExist:
                messages.error(request, 'User profile not found. Please contact admin.')
                return redirect('accounts:login')

            # Reset ONLY this identifier's failure counters on success (never clears campus NAT burst counter)
            cache.delete(acct_attempts_key)
            cache.delete(acct_lockout_key)
            logger.info("Successful login for user '%s' (role: %s) from IP %s", _sanitize_log(user.username), profile.role, ip)

            login(request, user)

            remember_me = request.POST.get('remember_me', False)
            if not remember_me:
                request.session.set_expiry(0)

            return redirect('accounts:dashboard')
        else:
            acct_attempts = _atomic_cache_incr(acct_attempts_key, LOGIN_LOCKOUT_SECONDS)
            ip_attempts = _atomic_cache_incr(ip_attempts_key, LOGIN_LOCKOUT_SECONDS)
            logger.warning(
                "Failed login attempt (%s/%s) for identifier '%s' from IP %s",
                acct_attempts, MAX_LOGIN_ATTEMPTS, safe_username, ip,
            )

            if ip_attempts >= MAX_IP_LOGIN_ATTEMPTS:
                lockout_until = time.time() + LOGIN_LOCKOUT_SECONDS
                cache.set(ip_lockout_key, lockout_until, timeout=LOGIN_LOCKOUT_SECONDS)
                logger.error("IP %s burst-locked for %ss after %s failed attempts", ip, LOGIN_LOCKOUT_SECONDS, ip_attempts)
                return render(request, 'accounts/login.html', {
                    'is_locked_out': True,
                    'lockout_remaining_seconds': LOGIN_LOCKOUT_SECONDS,
                    'entered_username': entered_username,
                })

            if acct_attempts >= MAX_LOGIN_ATTEMPTS:
                lockout_until = time.time() + LOGIN_LOCKOUT_SECONDS
                cache.set(acct_lockout_key, lockout_until, timeout=LOGIN_LOCKOUT_SECONDS)
                logger.error(
                    "Identifier '%s' locked from IP %s for %ss after %s failed login attempts",
                    safe_username, ip, LOGIN_LOCKOUT_SECONDS, acct_attempts,
                )
                return render(request, 'accounts/login.html', {
                    'is_locked_out': True,
                    'lockout_remaining_seconds': LOGIN_LOCKOUT_SECONDS,
                    'entered_username': entered_username,
                })
            else:
                remaining = MAX_LOGIN_ATTEMPTS - acct_attempts
                messages.error(request, f'Invalid username/email or password. {remaining} attempt(s) remaining before temporary lockout.')

    return render(request, 'accounts/login.html', {
        'entered_username': entered_username,
    })


def csrf_failure_view(request, reason=""):
    """Render a friendly SIET-themed page on CSRF failures instead of Django's blank 403 error."""
    ip = get_client_ip(request)
    logger.warning("CSRF verification failure on %s from IP %s: %s", _sanitize_log(request.path, 200), ip, _sanitize_log(reason, 200))
    get_token(request)

    if request.path.rstrip('/') == '/accounts/login':
        if request.user.is_authenticated:
            return redirect('accounts:dashboard')
        messages.error(request, 'Your login form session expired or was already submitted. Please try signing in again.')
        return render(request, 'accounts/login.html')

    return render(request, 'accounts/csrf_error.html', {
        'reason': reason,
    }, status=403)


@login_required(login_url='accounts:login')
def logout_view(request):
    """User logout view"""
    username = request.user.username if request.user.is_authenticated else 'unknown'
    logout(request)
    logger.info("User '%s' logged out.", _sanitize_log(username))
    return redirect('accounts:login')


@require_http_methods(["GET", "POST"])
@csrf_protect
def register_view(request):
    """Self-service college account registration restricted to @srishakthi.ac.in and @siet.ac.in."""
    if request.user.is_authenticated:
        return redirect('accounts:dashboard')

    form = SelfRegistrationForm(request.POST or None)
    if request.method == 'POST':
        ip = get_client_ip(request)
        if _atomic_cache_incr(f"auth_register_rate_{ip}", AUTH_EMAIL_WINDOW_SECONDS) > AUTH_EMAIL_RATE_LIMIT * 4:
            messages.error(request, "Too many registration requests. Please wait a few minutes and try again.")
            return render(request, 'accounts/register.html', {'form': form}, status=429)

        if form.is_valid():
            user = form.save()
            success, msg = send_verification_email(request, user)
            account_label = user.profile.get_account_type_display()
            if success:
                messages.success(
                    request,
                    f"Account created ({account_label})! A verification link has been sent to {user.email}. Please verify your email before logging in."
                )
            else:
                messages.warning(
                    request,
                    f"Account created ({account_label}), but email delivery failed: {msg}. Please contact admin or retry verification."
                )
            return redirect('accounts:login')

    return render(request, 'accounts/register.html', {'form': form})


@require_http_methods(["POST"])
@csrf_protect
def resend_verification_view(request):
    """Rate-limited resend of email verification links for unverified self-registered users."""
    ip = get_client_ip(request)
    email = (request.POST.get('email') or '').strip().lower()
    if email and _atomic_cache_incr(f"auth_resend_rate_{ip}", AUTH_EMAIL_WINDOW_SECONDS) <= AUTH_EMAIL_RATE_LIMIT:
        email_cool_key = f"auth_resend_cool_{hashlib.sha256(email.encode('utf-8')).hexdigest()[:16]}"
        if cache.add(email_cool_key, 1, timeout=120):
            user = User.objects.filter(email__iexact=email, is_active=True).select_related('profile').first()
            if user and hasattr(user, 'profile') and user.profile.is_active and not user.profile.is_email_verified and not user.profile.is_suspended:
                send_verification_email(request, user)
    messages.info(request, "If that unverified college email is registered, a fresh verification link has been queued.")
    return redirect('accounts:login')


@login_required(login_url='accounts:login')
def dashboard_view(request):
    """Send each authenticated user safely to their role dashboard without redirect loops."""
    profile = getattr(request.user, 'profile', None)
    if not request.user.is_active or not profile or not profile.is_active or profile.is_suspended:
        logout(request)
        messages.error(request, "Your account is inactive or missing a valid profile. Please contact administrator.")
        return redirect('accounts:login')

    if is_active_admin(request.user):
        return redirect('accounts:admin_dashboard')
    if profile.role == UserRole.INSTRUCTOR:
        return redirect('accounts:instructor_dashboard')
    if profile.role == UserRole.TECHNICIAN:
        return redirect('accounts:technician_dashboard')
    if profile.role == UserRole.NORMAL_USER:
        return redirect('accounts:user_dashboard')

    # Guard against corrupted/mismatched role (e.g. role=ADMIN without is_staff)
    messages.error(request, "Your role configuration requires administrator review.")
    logout(request)
    return redirect('accounts:login')


@admin_required
def admin_dashboard(request):
    ticket_agg = Ticket.objects.aggregate(
        total=Count('id'),
        open_c=Count('id', filter=Q(status=TicketStatus.OPEN)),
        in_prog_c=Count('id', filter=Q(status=TicketStatus.IN_PROGRESS)),
        resolved_c=Count('id', filter=Q(status=TicketStatus.RESOLVED)),
        closed_c=Count('id', filter=Q(status=TicketStatus.CLOSED)),
        low_c=Count('id', filter=Q(urgency='low')),
        med_c=Count('id', filter=Q(urgency='medium')),
        high_c=Count('id', filter=Q(urgency='high')),
        crit_c=Count('id', filter=Q(urgency='critical')),
        breached_c=Count('id', filter=Q(is_sla_breached=True)),
    )
    role_agg = UserProfile.objects.aggregate(
        instructor_c=Count('id', filter=Q(role=UserRole.INSTRUCTOR)),
        technician_c=Count('id', filter=Q(role=UserRole.TECHNICIAN)),
    )
    status_counts = [
        {'label': 'Open', 'value': ticket_agg['open_c'], 'class': 'open'},
        {'label': 'In progress', 'value': ticket_agg['in_prog_c'], 'class': 'progress'},
        {'label': 'Resolved', 'value': ticket_agg['resolved_c'], 'class': 'resolved'},
        {'label': 'Closed', 'value': ticket_agg['closed_c'], 'class': 'closed'},
    ]
    urgency_counts = [
        {'label': 'Low', 'value': ticket_agg['low_c'], 'class': 'low'},
        {'label': 'Medium', 'value': ticket_agg['med_c'], 'class': 'medium'},
        {'label': 'High', 'value': ticket_agg['high_c'], 'class': 'high'},
        {'label': 'Critical', 'value': ticket_agg['crit_c'], 'class': 'critical'},
    ]
    context = {
        'user_count': User.objects.count(),
        'instructor_count': role_agg['instructor_c'],
        'technician_count': role_agg['technician_c'],
        'open_count': ticket_agg['open_c'],
        'breached_count': ticket_agg['breached_c'],
        'recent_users': User.objects.select_related('profile').order_by('-date_joined')[:8],
        'recent_tickets': Ticket.objects.select_related('reporter', 'category', 'assigned_instructor', 'assigned_technician').order_by('-created_at')[:8],
        'status_counts': status_counts,
        'urgency_counts': urgency_counts,
        'total_tickets': ticket_agg['total'],
    }
    return render(request, 'accounts/admin_dashboard.html', context)


@admin_required
@require_http_methods(['GET', 'POST'])
def admin_create_user(request):
    form = AdminUserCreationForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        if form.cleaned_data.get('role') == UserRole.ADMIN and not request.user.is_superuser:
            messages.error(request, "Only a superuser administrator can create another Administrator account.")
            return render(request, 'accounts/admin_create_user.html', {'form': form})
        created_user = form.save()
        logger.info("Admin '%s' created user '%s' (role=%s)", _sanitize_log(request.user.username), _sanitize_log(created_user.username), created_user.profile.role)
        return redirect('accounts:admin_users')
    return render(request, 'accounts/admin_create_user.html', {'form': form})


@admin_required
def admin_users(request):
    base_qs = User.objects.select_related('profile').exclude(username='deleted_user')
    user_agg = base_qs.aggregate(
        total=Count('id'),
        admin_c=Count('id', filter=Q(profile__role=UserRole.ADMIN)),
        instructor_c=Count('id', filter=Q(profile__role=UserRole.INSTRUCTOR)),
        tech_c=Count('id', filter=Q(profile__role=UserRole.TECHNICIAN)),
        user_c=Count('id', filter=Q(profile__role=UserRole.NORMAL_USER)),
        suspended_c=Count('id', filter=Q(profile__is_suspended=True)),
    )

    users_qs = base_qs.annotate(
        reported_count=Count('reported_tickets', distinct=True),
        assigned_count=Count('assigned_tickets', distinct=True),
    ).order_by('username')

    selected_role = request.GET.get('role', '').strip()
    selected_status = request.GET.get('status', '').strip()
    search_query = request.GET.get('q', '').strip()

    if selected_role in [UserRole.ADMIN, UserRole.INSTRUCTOR, UserRole.TECHNICIAN, UserRole.NORMAL_USER]:
        users_qs = users_qs.filter(profile__role=selected_role)

    if selected_status == 'active':
        users_qs = users_qs.filter(profile__is_suspended=False)
    elif selected_status == 'suspended':
        users_qs = users_qs.filter(profile__is_suspended=True)

    if search_query:
        users_qs = users_qs.filter(
            Q(username__icontains=search_query) |
            Q(first_name__icontains=search_query) |
            Q(last_name__icontains=search_query) |
            Q(email__icontains=search_query)
        )

    paginator = Paginator(users_qs, 20)
    page_number = request.GET.get('page')
    users_page = paginator.get_page(page_number)

    context = {
        'users': users_page,
        'page_obj': users_page,
        'selected_role': selected_role,
        'selected_status': selected_status,
        'search_query': search_query,
        'total_count': user_agg['total'],
        'admin_count': user_agg['admin_c'],
        'instructor_count': user_agg['instructor_c'],
        'tech_count': user_agg['tech_c'],
        'user_count': user_agg['user_c'],
        'suspended_count': user_agg['suspended_c'],
        'role_choices': UserRole.choices,
        'account_type_choices': AccountType.choices,
    }
    return render(request, 'accounts/admin_users.html', context)


def _active_admin_count_excluding(user_pk):
    return User.objects.filter(
        is_active=True,
        profile__role=UserRole.ADMIN,
        profile__is_active=True,
        profile__is_suspended=False,
    ).exclude(pk=user_pk).count()


@admin_required
@require_http_methods(['POST'])
def admin_user_action(request, user_id, action):
    user = get_object_or_404(User.objects.select_related('profile'), pk=user_id)
    if user == request.user:
        messages.error(request, "You cannot delete or modify your own active admin account.")
        return redirect('accounts:admin_users')

    # Only superusers can modify/reset/suspend/delete a superuser account
    if user.is_superuser and not request.user.is_superuser:
        logger.warning(
            "Non-superuser admin '%s' blocked from '%s' on superuser '%s'",
            _sanitize_log(request.user.username), _sanitize_log(action), _sanitize_log(user.username),
        )
        messages.error(request, "Only a superuser administrator can modify a superuser account.")
        return redirect('accounts:admin_users')

    if action == 'delete':
        if user.username == 'deleted_user':
            messages.error(request, "The system archive account '[Deleted User]' cannot be deleted.")
            return redirect('accounts:admin_users')

        delete_mode = request.POST.get('delete_mode', 'archive')
        if delete_mode == 'purge' and not request.user.is_superuser:
            messages.error(request, "Only a superuser administrator can permanently purge ticket records.")
            return redirect('accounts:admin_users')

        username = user.username
        from tickets.models import Ticket, TicketComment, TicketHistory, TicketNotification
        from bookings.models import VenueBooking

        try:
            with transaction.atomic():
                # Lock admin profiles to prevent concurrent deletion of the last active admin
                list(UserProfile.objects.select_for_update().filter(role=UserRole.ADMIN))
                target_profile = getattr(user, 'profile', None)
                if target_profile and target_profile.role == UserRole.ADMIN and _active_admin_count_excluding(user.pk) < 1:
                    messages.error(request, "Cannot delete the last remaining active Administrator account.")
                    return redirect('accounts:admin_users')

                # 1. Unassign user from any tickets/categories where they were technician or incharge instructor
                Ticket.objects.filter(assigned_technician=user).update(assigned_technician=None)
                Ticket.objects.filter(assigned_instructor=user).update(assigned_instructor=None)
                Category.objects.filter(incharge_instructor=user).update(incharge_instructor=None)

                # 2. Delete user's personal notifications
                TicketNotification.objects.filter(recipient=user).delete()

                # 3. Clear technician group memberships
                user.technician_groups.clear()

                # Helper to ensure system archive account exists
                def _get_archive_user():
                    arch, _ = User.objects.get_or_create(
                        username='deleted_user',
                        defaults={
                            'first_name': 'Deleted',
                            'last_name': 'User',
                            'email': 'deleted@siet.edu.in',
                            'is_active': False,
                        }
                    )
                    arch.set_unusable_password()
                    arch.is_active = False
                    arch.save(update_fields=['password', 'is_active'])
                    arch_prof, _ = UserProfile.objects.get_or_create(user=arch)
                    arch_prof.is_active = False
                    arch_prof.is_suspended = True
                    arch_prof.save(update_fields=['is_active', 'is_suspended', 'updated_at'])
                    return arch

                if delete_mode == 'purge':
                    # Preserve VenueBookings under archive account (or clear if none)
                    if VenueBooking.objects.filter(booked_by=user).exists():
                        VenueBooking.objects.filter(booked_by=user).update(booked_by=_get_archive_user())

                    user_tickets = Ticket.objects.filter(reporter=user)
                    TicketNotification.objects.filter(ticket__in=user_tickets).delete()
                    TicketComment.objects.filter(ticket__in=user_tickets).delete()
                    TicketHistory.objects.filter(ticket__in=user_tickets).delete()
                    user_tickets.purge_for_superuser()

                    TicketComment.objects.filter(author=user).delete()
                    TicketHistory.objects.filter(changed_by=user).delete()

                    user.delete()
                    logger.warning("Superuser '%s' purged user '%s' and reported tickets", _sanitize_log(request.user.username), _sanitize_log(username))
                    messages.success(request, f"User '{username}' and all associated ticket records were permanently purged.")

                else:
                    archive_user = _get_archive_user()
                    Ticket.objects.filter(reporter=user).update(reporter=archive_user)
                    TicketComment.objects.filter(author=user).update(author=archive_user)
                    TicketHistory.objects.filter(changed_by=user).update(changed_by=archive_user)
                    VenueBooking.objects.filter(booked_by=user).update(booked_by=archive_user)

                    user.delete()
                    logger.info("Admin '%s' archived and deleted user '%s'", _sanitize_log(request.user.username), _sanitize_log(username))
                    messages.success(request, f"User '{username}' was permanently deleted. Any submitted tickets and comments were archived under '[Deleted User]'.")

        except Exception as e:
            logger.error("Error deleting user %s: %s", _sanitize_log(username), e, exc_info=True)
            messages.error(request, f"An error occurred while deleting user '{username}'. Please check server logs.")

        return redirect('accounts:admin_users')
    elif action == 'suspend':
        with transaction.atomic():
            list(UserProfile.objects.select_for_update().filter(role=UserRole.ADMIN))
            profile, _ = UserProfile.objects.get_or_create(user=user)
            if profile.role == UserRole.ADMIN and _active_admin_count_excluding(user.pk) < 1:
                messages.error(request, "Cannot suspend the last remaining active Administrator account.")
                return redirect('accounts:admin_users')
            user.is_active = False
            user.save(update_fields=['is_active'])
            profile.is_active = False
            profile.is_suspended = True
            profile.save(update_fields=['is_active', 'is_suspended', 'updated_at'])
        logger.warning("Admin '%s' suspended user '%s'", _sanitize_log(request.user.username), _sanitize_log(user.username))
        messages.warning(request, f"User '{user.username}' has been suspended.")
    elif action == 'activate':
        with transaction.atomic():
            user.is_active = True
            user.save(update_fields=['is_active'])
            profile, _ = UserProfile.objects.get_or_create(user=user)
            profile.is_active = True
            profile.is_suspended = False
            profile.save(update_fields=['is_active', 'is_suspended', 'updated_at'])
        logger.info("Admin '%s' activated user '%s'", _sanitize_log(request.user.username), _sanitize_log(user.username))
        messages.success(request, f"User '{user.username}' has been activated.")
    elif action == 'edit_user':
        first_name = request.POST.get('first_name', '').strip()[:150]
        last_name = request.POST.get('last_name', '').strip()[:150]
        email = request.POST.get('email', '').strip().lower()
        department = request.POST.get('department', '').strip()[:100]
        phone_number = request.POST.get('phone_number', '').strip()[:20]
        new_role = request.POST.get('role', '').strip()
        new_account_type = request.POST.get('account_type', '').strip()

        if email:
            try:
                validate_email(email)
            except ValidationError:
                messages.error(request, "Please enter a valid email address.")
                return redirect('accounts:admin_users')
            if User.objects.filter(email__iexact=email).exclude(pk=user.pk).exists():
                messages.error(request, f"Another account already uses the email '{email}'.")
                return redirect('accounts:admin_users')

        valid_roles = dict(UserRole.choices)
        valid_types = dict(AccountType.choices)

        with transaction.atomic():
            profile, _ = UserProfile.objects.select_for_update().get_or_create(user=user)
            old_role = profile.role

            if new_role in valid_roles and new_role != old_role:
                if (new_role == UserRole.ADMIN or old_role == UserRole.ADMIN) and not request.user.is_superuser:
                    messages.error(request, "Only a superuser administrator can promote or demote Administrator accounts.")
                    return redirect('accounts:admin_users')
                if old_role == UserRole.ADMIN and _active_admin_count_excluding(user.pk) < 1:
                    messages.error(request, "Cannot demote the last remaining active Administrator account.")
                    return redirect('accounts:admin_users')
                profile.role = new_role
                user.is_staff = (new_role == UserRole.ADMIN)
                if new_role != UserRole.ADMIN:
                    user.is_superuser = False
                if old_role == UserRole.TECHNICIAN and new_role != UserRole.TECHNICIAN:
                    user.technician_groups.clear()
                    Ticket.objects.filter(assigned_technician=user, status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS]).update(assigned_technician=None)
                if old_role == UserRole.INSTRUCTOR and new_role != UserRole.INSTRUCTOR:
                    Category.objects.filter(incharge_instructor=user).update(incharge_instructor=None)
                    Ticket.objects.filter(assigned_instructor=user, status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS]).update(assigned_instructor=None)

            user.first_name = first_name
            user.last_name = last_name
            user.email = email
            if new_account_type in valid_types:
                profile.account_type = new_account_type
            elif email:
                detected = classify_college_email(email)
                if detected:
                    profile.account_type = detected
            profile.department = department
            profile.phone_number = phone_number
            if email:
                profile.is_email_verified = True
                profile.requires_email_verification = False
            user.save()
            profile.save()

        logger.info("Admin '%s' edited user '%s' (role=%s)", _sanitize_log(request.user.username), _sanitize_log(user.username), profile.role)
        messages.success(request, f"Account '{user.username}' updated successfully.")
    elif action == 'change_role':
        new_role = request.POST.get('role', '').strip()
        new_account_type = request.POST.get('account_type', '').strip()
        valid_roles = dict(UserRole.choices)
        valid_account_types = dict(AccountType.choices)
        if new_role not in valid_roles:
            messages.error(request, "Invalid role selected.")
        else:
            with transaction.atomic():
                profile, _ = UserProfile.objects.select_for_update().get_or_create(user=user)
                old_role = profile.role
                if (new_role == UserRole.ADMIN or old_role == UserRole.ADMIN) and not request.user.is_superuser:
                    messages.error(request, "Only a superuser administrator can promote or demote Administrator accounts.")
                    return redirect('accounts:admin_users')
                if old_role == UserRole.ADMIN and new_role != UserRole.ADMIN and _active_admin_count_excluding(user.pk) < 1:
                    messages.error(request, "Cannot demote the last remaining active Administrator account.")
                    return redirect('accounts:admin_users')
                profile.role = new_role
                if new_account_type in valid_account_types:
                    profile.account_type = new_account_type
                profile.save()
                user.is_staff = (new_role == UserRole.ADMIN)
                if new_role != UserRole.ADMIN:
                    user.is_superuser = False
                user.save(update_fields=['is_staff', 'is_superuser'])
                if old_role == UserRole.TECHNICIAN and new_role != UserRole.TECHNICIAN:
                    user.technician_groups.clear()
                    Ticket.objects.filter(assigned_technician=user, status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS]).update(assigned_technician=None)
                if old_role == UserRole.INSTRUCTOR and new_role != UserRole.INSTRUCTOR:
                    Category.objects.filter(incharge_instructor=user).update(incharge_instructor=None)
                    Ticket.objects.filter(assigned_instructor=user, status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS]).update(assigned_instructor=None)
            logger.info("Admin '%s' changed role of '%s': %s -> %s", _sanitize_log(request.user.username), _sanitize_log(user.username), old_role, new_role)
            messages.success(request, f"Updated '{user.username}' role to {valid_roles[new_role]}.")
    elif action == 'reset_password':
        new_password = request.POST.get('new_password', '')
        try:
            validate_password(new_password, user=user)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect('accounts:admin_users')
        user.set_password(new_password)
        user.save(update_fields=['password'])
        logger.warning("Admin '%s' reset password for user '%s'", _sanitize_log(request.user.username), _sanitize_log(user.username))
        messages.success(request, f"Password for user '{user.username}' has been updated.")
    return redirect('accounts:admin_users')


@admin_required
@require_http_methods(['GET', 'POST'])
def admin_groups_redirect(request):
    return redirect('accounts:admin_categories')



@admin_required
@require_http_methods(['GET', 'POST'])
def admin_categories(request):
    from tickets.models import IssuePreset, TicketUrgency
    IssuePreset.ensure_default_presets()

    form = CategoryForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        cat = form.save()
        messages.success(request, f"Issue Title '{cat.name}' created successfully.")
        return redirect('accounts:admin_categories')

    categories = (
        Category.objects
        .select_related('incharge_instructor')
        .prefetch_related('issue_presets')
        .annotate(ticket_count=Count('tickets'))
        .order_by('name')
    )
    all_instructors = User.objects.filter(
        profile__role=UserRole.INSTRUCTOR, profile__is_active=True, profile__is_suspended=False
    ).order_by('first_name', 'last_name', 'username')
    return render(request, 'accounts/admin_categories.html', {
        'form': form,
        'categories': categories,
        'all_instructors': all_instructors,
        'urgency_choices': TicketUrgency.choices,
    })


@admin_required
@require_http_methods(['POST'])
def admin_category_update(request, cat_id):
    category = get_object_or_404(Category, pk=cat_id)
    new_name = (request.POST.get('name') or '').strip()[:100]
    new_desc = request.POST.get('description')
    instructor_pk = _parse_int_pk(request.POST.get('incharge_instructor'))

    if new_name and new_name != category.name:
        if not Category.objects.filter(name__iexact=new_name).exclude(pk=category.pk).exists():
            category.name = new_name
    if new_desc is not None:
        category.description = new_desc.strip()

    if instructor_pk:
        instructor = User.objects.filter(
            pk=instructor_pk,
            is_active=True,
            profile__role=UserRole.INSTRUCTOR,
            profile__is_active=True,
            profile__is_suspended=False,
        ).first()
        category.incharge_instructor = instructor
    else:
        category.incharge_instructor = None

    category.save()
    incharge_label = category.incharge_instructor.username if category.incharge_instructor else 'Unassigned'
    messages.success(request, f"Issue Title '{category.name}' updated (Incharge: {incharge_label}).")
    return redirect('accounts:admin_categories')


@admin_required
@require_http_methods(['POST'])
def admin_category_delete(request, cat_id):
    category = get_object_or_404(Category, pk=cat_id)
    if category.tickets.exists():
        messages.error(request, f"Cannot delete '{category.name}' because existing tickets reference it. You can rename it or disable its preset options instead.")
        return redirect('accounts:admin_categories')
    name = category.name
    try:
        category.delete()
        messages.success(request, f"Issue Title '{name}' removed.")
    except ProtectedError:
        messages.error(request, f"Cannot delete '{name}' while presets, form fields, or tickets still reference it.")
    return redirect('accounts:admin_categories')


@admin_required
@require_http_methods(['POST'])
def admin_issue_preset_action(request):
    """Admin CRUD for zero-typing clickable Issue Options (IssuePreset) under each Category."""
    from tickets.models import IssuePreset, TicketUrgency
    action = request.POST.get('action', 'add')

    if action == 'add':
        cat_pk = _parse_int_pk(request.POST.get('category_id'))
        if not cat_pk:
            messages.error(request, "Invalid category selected.")
            return redirect('accounts:admin_categories')
        cat = get_object_or_404(Category, pk=cat_pk)
        title = (request.POST.get('title') or '').strip()[:160]
        desc = (request.POST.get('default_description') or '').strip()
        urgency = request.POST.get('default_urgency', TicketUrgency.MEDIUM)
        if urgency not in dict(TicketUrgency.choices):
            urgency = TicketUrgency.MEDIUM
        if not title:
            messages.error(request, "Please enter an issue option title.")
        else:
            _, created = IssuePreset.objects.get_or_create(
                category=cat,
                title=title,
                defaults={'default_description': desc or title, 'default_urgency': urgency, 'is_active': True},
            )
            if created:
                messages.success(request, f"Added clickable issue option '{title}' under {cat.name}.")
            else:
                messages.warning(request, f"Option '{title}' already exists under {cat.name}.")
    elif action in ('edit', 'toggle', 'delete'):
        preset_pk = _parse_int_pk(request.POST.get('preset_id'))
        if not preset_pk:
            messages.error(request, "Invalid issue option specified.")
            return redirect('accounts:admin_categories')
        preset = get_object_or_404(IssuePreset, pk=preset_pk)
        if action == 'edit':
            title = (request.POST.get('title') or '').strip()[:160]
            desc = (request.POST.get('default_description') or '').strip()
            urgency = request.POST.get('default_urgency', preset.default_urgency)
            if title:
                preset.title = title
            preset.default_description = desc
            if urgency in dict(TicketUrgency.choices):
                preset.default_urgency = urgency
            preset.is_active = ('is_active' in request.POST)
            try:
                preset.save()
                messages.success(request, f"Updated issue option '{preset.title}'.")
            except IntegrityError:
                messages.error(request, f"Another option with title '{preset.title}' already exists in this category.")
        elif action == 'toggle':
            preset.is_active = not preset.is_active
            preset.save(update_fields=['is_active', 'updated_at'])
            messages.success(request, f"Issue option '{preset.title}' is now {'enabled' if preset.is_active else 'hidden'}.")
        elif action == 'delete':
            title = preset.title
            preset.delete()
            messages.success(request, f"Deleted issue option '{title}'.")

    return redirect('accounts:admin_categories')


@admin_required
@require_http_methods(['GET', 'POST'])
def admin_email_settings(request):
    from .models import SiteEmailSetting, EmailQueue
    from .utils import (
        get_site_email_connection,
        process_email_queue,
        get_site_base_url,
        sanitize_header_text,
        validate_smtp_host,
        validate_site_url,
    )
    from django.core.mail import EmailMessage

    setting = SiteEmailSetting.get_setting()

    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'save_settings':
            site_name = sanitize_header_text(request.POST.get('site_name', 'SIET Helpdesk'), max_length=100)
            from_email = request.POST.get('from_email', 'helpdesk@siet.ac.in').strip()
            raw_site_url = request.POST.get('site_url', '').strip()
            smtp_backend = request.POST.get('smtp_backend', 'console').strip()
            smtp_host = request.POST.get('smtp_host', '').strip()

            if smtp_backend not in ('smtp', 'console'):
                messages.error(request, "Invalid email backend selected.")
                return redirect('accounts:admin_email_settings')

            try:
                validate_email(from_email)
            except ValidationError:
                messages.error(request, "Please enter a valid 'From' email address.")
                return redirect('accounts:admin_email_settings')

            try:
                validated_site_url = validate_site_url(raw_site_url)
            except ValidationError as exc:
                messages.error(request, f"Invalid Base URL: {exc.message}")
                return redirect('accounts:admin_email_settings')

            if smtp_backend == 'smtp' or smtp_host:
                try:
                    smtp_host = validate_smtp_host(smtp_host)
                except ValidationError as exc:
                    messages.error(request, f"Invalid SMTP Host: {exc.message}")
                    return redirect('accounts:admin_email_settings')

            try:
                smtp_port = int(request.POST.get('smtp_port', 587))
                if not (1 <= smtp_port <= 65535):
                    raise ValueError()
            except ValueError:
                messages.error(request, "SMTP port must be a valid port number between 1 and 65535.")
                return redirect('accounts:admin_email_settings')

            security_protocol = request.POST.get('security_protocol', '').strip().lower()
            if security_protocol == 'tls':
                use_tls, use_ssl = True, False
            elif security_protocol == 'ssl':
                use_tls, use_ssl = False, True
            elif security_protocol == 'none':
                use_tls, use_ssl = False, False
            else:
                use_ssl = ('smtp_use_ssl' in request.POST)
                use_tls = ('smtp_use_tls' in request.POST)
                if use_ssl:
                    use_tls = False

            setting.site_name = site_name
            setting.from_email = from_email
            setting.site_url = validated_site_url
            setting.smtp_backend = smtp_backend
            setting.smtp_host = smtp_host
            setting.smtp_port = smtp_port
            setting.smtp_use_tls = use_tls
            setting.smtp_use_ssl = use_ssl
            setting.smtp_user = request.POST.get('smtp_user', '').strip()[:255]

            raw_pwd = request.POST.get('smtp_password', '').strip()
            if raw_pwd:
                if smtp_host.lower().endswith('gmail.com'):
                    raw_pwd = raw_pwd.replace(' ', '')
                setting.smtp_password = raw_pwd

            setting.save()
            logger.info("Admin '%s' updated SMTP settings (backend=%s, host=%s)", _sanitize_log(request.user.username), smtp_backend, _sanitize_log(smtp_host))
            messages.success(request, "Site Email & SMTP settings have been updated successfully.")
            return redirect('accounts:admin_email_settings')

        elif action == 'test_connection':
            if setting.smtp_backend == 'smtp':
                try:
                    validate_smtp_host(setting.smtp_host)
                except ValidationError as exc:
                    messages.error(request, f"Blocked unsafe SMTP host: {exc.message}")
                    return redirect('accounts:admin_email_settings')
            conn, _, _ = get_site_email_connection()
            try:
                conn.open()
                conn.close()
                if setting.smtp_backend == 'console':
                    messages.info(request, "Console backend active: no external SMTP socket opened. Switch to Live SMTP to verify your mail server.")
                else:
                    messages.success(request, f"SMTP handshake succeeded with {setting.smtp_host}:{setting.smtp_port}.")
            except Exception as e:
                logger.warning("SMTP test_connection failed (%s:%s): %s", setting.smtp_host, setting.smtp_port, e)
                messages.error(request, f"SMTP connection failed ({setting.smtp_host}:{setting.smtp_port}). Verify host, port, TLS/SSL mode, and credentials in server logs.")
            return redirect('accounts:admin_email_settings')

        elif action == 'toggle_mode':
            new_mode = request.POST.get('mode', '').strip()
            if new_mode in ('smtp', 'console'):
                setting.smtp_backend = new_mode
                setting.save()
                if new_mode == 'smtp':
                    messages.success(request, "Switched to Production (Live SMTP) mode. The system will now dispatch real emails.")
                else:
                    messages.info(request, "Switched to Development Console mode. Outgoing emails will be logged to server terminal logs.")
            return redirect('accounts:admin_email_settings')

        elif action == 'test_email':
            test_recipient = request.POST.get('test_recipient', '').strip()
            try:
                validate_email(test_recipient)
            except ValidationError:
                messages.error(request, "Please specify a valid test recipient email address.")
                return redirect('accounts:admin_email_settings')

            conn, from_str, site_title = get_site_email_connection()
            try:
                msg = EmailMessage(
                    subject=f"[{site_title}] Outgoing Mail & SMTP Test",
                    body=f"Hello,\n\nThis is a live test notification from {site_title}.\n\nYour outgoing SMTP email configuration is functioning properly and ready for system notifications, email verification, and password resets!\n\nBest regards,\n{site_title} System",
                    from_email=from_str,
                    to=[test_recipient],
                    connection=conn,
                )
                msg.send(fail_silently=False)
                messages.success(request, f"Test email was successfully dispatched to '{test_recipient}'.")
            except Exception as e:
                logger.warning("Test email dispatch to %s failed: %s", _sanitize_log(test_recipient), e)
                messages.error(request, "Failed to dispatch test email. Please check SMTP configuration and server logs.")
            return redirect('accounts:admin_email_settings')

        elif action == 'process_queue':
            stats = process_email_queue(limit=50, retry_failed=True)
            if stats['processed'] == 0:
                messages.info(request, "The outgoing email queue is already clear. No pending emails were found.")
            else:
                messages.success(
                    request,
                    f"Processed {stats['processed']} queued email(s): {stats['sent']} dispatched successfully, {stats['failed']} failed."
                )
            return redirect('accounts:admin_email_settings')

    q_agg = EmailQueue.objects.aggregate(
        pending=Count('id', filter=Q(status=EmailQueue.Status.PENDING)),
        sent=Count('id', filter=Q(status=EmailQueue.Status.SENT)),
        failed=Count('id', filter=Q(status=EmailQueue.Status.FAILED)),
    )
    queue_stats = {
        'pending': q_agg['pending'],
        'sent': q_agg['sent'],
        'failed': q_agg['failed'],
        'recent': EmailQueue.objects.select_related('ticket').order_by('-created_at')[:6],
    }

    auto_detected_url = get_site_base_url(request)

    return render(request, 'accounts/admin_email_settings.html', {
        'setting': setting,
        'queue_stats': queue_stats,
        'auto_detected_url': auto_detected_url,
    })



@admin_required
def admin_tickets(request):
    status = request.GET.get('status', '')
    tickets = Ticket.objects.select_related('reporter', 'assigned_instructor', 'assigned_technician', 'category').order_by('-created_at')
    if status in dict(TicketStatus.choices):
        tickets = tickets.filter(status=status)
    paginator = Paginator(tickets, 20)  # 20 tickets per page
    page_number = request.GET.get('page')
    tickets_page = paginator.get_page(page_number)
    return render(request, 'accounts/admin_tickets.html', {
        'tickets': tickets_page,
        'page_obj': tickets_page,
        'selected_status': status,
        'status_choices': TicketStatus.choices,
    })


@instructor_required
def instructor_dashboard(request):
    """Incharge Instructor workspace: review anonymized incoming category issues and allocate technicians."""
    scope = request.GET.get('scope', 'awaiting')
    status_filter = request.GET.get('status', '')

    incharge_tickets = Ticket.objects.filter(
        Q(assigned_instructor=request.user) |
        Q(assigned_instructor__isnull=True, category__incharge_instructor=request.user)
    ).select_related('category', 'assigned_instructor', 'assigned_technician', 'assigned_group', 'campus_location').distinct()

    counts = incharge_tickets.aggregate(
        all_c=Count('id'),
        awaiting_c=Count('id', filter=Q(assigned_technician__isnull=True) & ~Q(status=TicketStatus.CLOSED)),
        allocated_c=Count('id', filter=Q(assigned_technician__isnull=False, status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS])),
        pending_ver_c=Count('id', filter=Q(status=TicketStatus.RESOLVED)),
        closed_c=Count('id', filter=Q(status=TicketStatus.CLOSED)),
    )

    if scope == 'allocated':
        tickets = incharge_tickets.filter(assigned_technician__isnull=False, status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS])
    elif scope == 'pending_verification':
        tickets = incharge_tickets.filter(status=TicketStatus.RESOLVED)
    elif scope == 'closed':
        tickets = incharge_tickets.filter(status=TicketStatus.CLOSED)
    elif scope == 'all':
        tickets = incharge_tickets
    else:
        scope = 'awaiting'
        tickets = incharge_tickets.filter(assigned_technician__isnull=True).exclude(status=TicketStatus.CLOSED)

    if status_filter in dict(TicketStatus.choices):
        tickets = tickets.filter(status=status_filter)

    paginator = Paginator(tickets.order_by('-created_at'), 15)
    page_number = request.GET.get('page')
    tickets_page = paginator.get_page(page_number)

    for t in tickets_page:
        rep_name, rep_sub, _ = get_display_reporter(t, request.user)
        t.display_reporter_name = rep_name
        t.display_reporter_sub = rep_sub

    available_technicians = User.objects.filter(
        is_active=True,
        profile__role=UserRole.TECHNICIAN,
        profile__is_active=True,
        profile__is_suspended=False,
    ).select_related('profile').order_by('first_name', 'last_name', 'username')

    my_reported_count = Ticket.objects.filter(reporter=request.user).count()

    return render(request, 'accounts/instructor_dashboard.html', {
        'tickets': tickets_page,
        'page_obj': tickets_page,
        'scope': scope,
        'awaiting_count': counts['awaiting_c'],
        'allocated_count': counts['allocated_c'],
        'pending_verification_count': counts['pending_ver_c'],
        'closed_count': counts['closed_c'],
        'all_incharge_count': counts['all_c'],
        'my_reported_count': my_reported_count,
        'selected_status': status_filter,
        'status_choices': TicketStatus.choices,
        'available_technicians': available_technicians,
        'incharge_categories': Category.objects.filter(incharge_instructor=request.user).order_by('name'),
    })


@instructor_required
@require_http_methods(['POST'])
def instructor_allocate_technician(request, ticket_id):
    technician_pk = _parse_int_pk(request.POST.get('technician'))
    if not technician_pk:
        messages.error(request, "Select an active technician.")
        return redirect('accounts:instructor_dashboard')

    technician = User.objects.filter(
        pk=technician_pk,
        is_active=True,
        profile__role=UserRole.TECHNICIAN,
        profile__is_active=True,
        profile__is_suspended=False,
    ).select_related('profile').first()
    if not technician:
        messages.error(request, "Select an active technician.")
        return redirect('accounts:instructor_dashboard')

    with transaction.atomic():
        ticket = get_object_or_404(
            Ticket.objects.select_for_update(of=('self',)).select_related('category', 'reporter'),
            pk=ticket_id,
        )
        # Only the assigned instructor, or category incharge if unassigned, can allocate
        is_authorized = (
            ticket.assigned_instructor_id == request.user.id
            or (ticket.assigned_instructor_id is None and ticket.category and ticket.category.incharge_instructor_id == request.user.id)
        )
        if not is_authorized:
            messages.error(request, "You are not authorized to allocate this ticket.")
            return redirect('accounts:instructor_dashboard')
        if ticket.status in (TicketStatus.RESOLVED, TicketStatus.CLOSED):
            messages.warning(request, "Resolved or closed tickets cannot be allocated.")
            return redirect('accounts:instructor_dashboard')
        if ticket.assigned_technician_id:
            messages.warning(request, "This ticket already has an allocated technician.")
            return redirect('accounts:instructor_dashboard')
        if ticket.assigned_instructor_id is None:
            ticket.assigned_instructor = request.user
            ticket.save(update_fields=['assigned_instructor', 'updated_at'])

        ticket.allocate_technician(technician, assigned_by=request.user)

    messages.success(request, f"Ticket #{ticket.ticket_number} allocated to a technician. Email notification queued.")
    return redirect('accounts:instructor_dashboard')


@technician_required
def technician_dashboard(request):
    """Technician workspace: strictly shows tickets allocated by Incharge."""
    scope = request.GET.get('scope', 'need_to_resolve')
    status_filter = request.GET.get('status', '')

    my_all_tickets = Ticket.objects.filter(
        assigned_technician=request.user
    ).select_related('category', 'reporter', 'assigned_instructor', 'assigned_technician', 'campus_location')

    counts = my_all_tickets.aggregate(
        all_c=Count('id'),
        need_c=Count('id', filter=Q(status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS])),
        in_prog_c=Count('id', filter=Q(status=TicketStatus.IN_PROGRESS)),
        awaiting_c=Count('id', filter=Q(status=TicketStatus.RESOLVED)),
        closed_c=Count('id', filter=Q(status=TicketStatus.CLOSED)),
        resolved_all_c=Count('id', filter=Q(status__in=[TicketStatus.RESOLVED, TicketStatus.CLOSED])),
        breached_c=Count('id', filter=Q(is_sla_breached=True)),
    )

    if scope in ('awaiting_confirmation', 'resolved'):
        scope = 'awaiting_confirmation'
        tickets = my_all_tickets.filter(status=TicketStatus.RESOLVED)
    elif scope == 'closed':
        tickets = my_all_tickets.filter(status=TicketStatus.CLOSED)
    elif scope == 'my_resolved':
        tickets = my_all_tickets.filter(status__in=[TicketStatus.RESOLVED, TicketStatus.CLOSED])
    elif scope in ('all', 'all_allocated'):
        scope = 'all'
        tickets = my_all_tickets
    else:
        scope = 'need_to_resolve'
        tickets = my_all_tickets.filter(status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS])

    if status_filter in dict(TicketStatus.choices):
        tickets = tickets.filter(status=status_filter)

    paginator = Paginator(tickets.order_by('-created_at'), 15)
    page_number = request.GET.get('page')
    tickets_page = paginator.get_page(page_number)

    for t in tickets_page:
        rep_name, rep_sub, _ = get_display_reporter(t, request.user)
        t.display_reporter_name = rep_name
        t.display_reporter_sub = rep_sub

    context = {
        'tickets': tickets_page,
        'page_obj': tickets_page,
        'scope': scope,
        'my_active_count': counts['need_c'],
        'need_to_resolve_count': counts['need_c'],
        'in_progress_count': counts['in_prog_c'],
        'awaiting_confirmation_count': counts['awaiting_c'],
        'closed_count': counts['closed_c'],
        'my_resolved_count': counts['resolved_all_c'],
        'all_allocated_count': counts['all_c'],
        'sla_breached_count': counts['breached_c'],
        'selected_status': status_filter,
        'status_choices': TicketStatus.choices,
    }
    return render(request, 'accounts/technician_dashboard.html', context)


@normal_user_required
def user_dashboard(request):
    counts = Ticket.objects.filter(reporter=request.user).aggregate(
        total=Count('id'),
        open_c=Count('id', filter=Q(status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS])),
        awaiting_c=Count('id', filter=Q(status=TicketStatus.RESOLVED)),
        closed_c=Count('id', filter=Q(status=TicketStatus.CLOSED)),
    )

    return render(request, 'accounts/user_dashboard.html', {
        'total_count': counts['total'],
        'open_count': counts['open_c'],
        'awaiting_confirm_count': counts['awaiting_c'],
        'closed_count': counts['closed_c'],
    })


from .utils import send_verification_email, verify_token


def verify_email_view(request, token):
    """Verify user's email address from state-bound token link."""
    user_id, email = verify_token(token)
    if not user_id or not email:
        messages.error(request, "The email verification link is invalid or has expired. Please request a new verification link from your profile.")
        if request.user.is_authenticated:
            return redirect('accounts:profile')
        return redirect('accounts:login')

    target_user = User.objects.filter(pk=user_id, email__iexact=email, is_active=True).select_related('profile').first()
    if not target_user:
        messages.error(request, "User account associated with this verification link could not be found.")
    else:
        profile, _ = UserProfile.objects.get_or_create(user=target_user)
        if not profile.is_active or profile.is_suspended:
            messages.error(request, "This account is suspended or inactive.")
        else:
            profile.is_email_verified = True
            profile.requires_email_verification = False
            profile.save(update_fields=['is_email_verified', 'requires_email_verification', 'updated_at'])
            messages.success(request, f"Your email address '{email}' has been successfully verified. You can now sign in.")

    if request.user.is_authenticated:
        return redirect('accounts:profile')
    return redirect('accounts:login')


@login_required(login_url='accounts:login')
def profile_view(request):
    """User profile view with strict college-domain enforcement and email verification."""
    user = request.user
    profile, _ = UserProfile.objects.get_or_create(user=user)

    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'update_profile':
            first_name = request.POST.get('first_name', '').strip()[:150]
            last_name = request.POST.get('last_name', '').strip()[:150]
            email = request.POST.get('email', '').strip().lower()
            phone_number = request.POST.get('phone_number', '').strip()[:20]
            department = request.POST.get('department', '').strip()[:100]

            old_email = (user.email or '').strip().lower()
            email_changed = (email != old_email)

            if email_changed:
                if not email:
                    messages.error(request, "Email address cannot be blank.")
                    return redirect('accounts:profile')
                try:
                    validate_email(email)
                except ValidationError:
                    messages.error(request, "Please enter a valid email address.")
                    return redirect('accounts:profile')

                if User.objects.filter(email__iexact=email).exclude(pk=user.pk).exists():
                    messages.error(request, "This email address is already registered to another account.")
                    return redirect('accounts:profile')

                # Non-admin accounts must stay within their assigned institutional domain
                # (prevents @srishakthi.ac.in students from self-escalating to @siet.ac.in staff privileges)
                if not is_active_admin(user):
                    new_acct_type = classify_college_email(email)
                    if not new_acct_type:
                        messages.error(request, "Only official @srishakthi.ac.in or @siet.ac.in email addresses are allowed.")
                        return redirect('accounts:profile')
                    if profile.account_type == AccountType.STUDENT and new_acct_type != AccountType.STUDENT:
                        logger.warning(
                            "Blocked student '%s' attempting cross-domain email change to '%s'",
                            _sanitize_log(user.username), _sanitize_log(email),
                        )
                        messages.error(request, "Student accounts cannot switch to a @siet.ac.in staff email. Contact Administrator for role changes.")
                        return redirect('accounts:profile')

            with transaction.atomic():
                user.first_name = first_name
                user.last_name = last_name
                user.email = email
                user.save(update_fields=['first_name', 'last_name', 'email'])

                profile.phone_number = phone_number
                profile.department = department
                if email_changed:
                    profile.is_email_verified = False
                    if not is_active_admin(user):
                        profile.requires_email_verification = True
                profile.save(update_fields=['phone_number', 'department', 'is_email_verified', 'requires_email_verification', 'updated_at'])

            if email_changed and email:
                success, msg = send_verification_email(request, user)
                if success:
                    messages.warning(request, f"Profile updated! A verification link was sent to '{email}'. Please verify your new email.")
                else:
                    messages.warning(request, f"Profile updated, but we could not dispatch verification email: {msg}")
            else:
                messages.success(request, "Your profile details have been updated successfully.")
            return redirect('accounts:profile')

        elif action == 'send_verification':
            if not user.email:
                messages.error(request, "Please configure your email address in Edit Profile first.")
            elif _atomic_cache_incr(f"profile_verify_rate_{user.pk}", AUTH_EMAIL_WINDOW_SECONDS) > AUTH_EMAIL_RATE_LIMIT:
                messages.warning(request, "Too many verification emails requested. Please wait a few minutes.")
            else:
                success, msg = send_verification_email(request, user)
                if success:
                    messages.success(request, f"A fresh verification link was sent to '{user.email}'. Please check your inbox.")
                else:
                    messages.error(request, f"Failed to dispatch verification email: {msg}")
            return redirect('accounts:profile')

    context = {
        'profile': profile,
        'user_role': profile.role,
        'my_reported_total': Ticket.objects.filter(reporter=user).count(),
    }

    if profile.role == UserRole.NORMAL_USER:
        agg = Ticket.objects.filter(reporter=user).aggregate(
            total=Count('id'),
            open_c=Count('id', filter=Q(status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS])),
            res_c=Count('id', filter=Q(status__in=[TicketStatus.RESOLVED, TicketStatus.CLOSED])),
        )
        context.update({
            'total_tickets': agg['total'],
            'open_tickets': agg['open_c'],
            'resolved_tickets': agg['res_c'],
        })
    elif profile.role == UserRole.INSTRUCTOR:
        incharge_tickets = Ticket.objects.filter(
            Q(assigned_instructor=user) | Q(assigned_instructor__isnull=True, category__incharge_instructor=user)
        ).distinct()
        agg = incharge_tickets.aggregate(
            total=Count('id'),
            awaiting=Count('id', filter=Q(assigned_technician__isnull=True) & ~Q(status=TicketStatus.CLOSED)),
            res_c=Count('id', filter=Q(status__in=[TicketStatus.RESOLVED, TicketStatus.CLOSED])),
        )
        context.update({
            'total_incharge': agg['total'],
            'awaiting_allocation': agg['awaiting'],
            'resolved_incharge': agg['res_c'],
            'incharge_categories': Category.objects.filter(incharge_instructor=user),
        })
    elif profile.role == UserRole.TECHNICIAN:
        agg = Ticket.objects.filter(assigned_technician=user).aggregate(
            total=Count('id'),
            active=Count('id', filter=Q(status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS])),
            res_c=Count('id', filter=Q(status__in=[TicketStatus.RESOLVED, TicketStatus.CLOSED])),
            breached=Count('id', filter=Q(is_sla_breached=True)),
        )
        context.update({
            'total_assigned': agg['total'],
            'active_assigned': agg['active'],
            'resolved_assigned': agg['res_c'],
            'sla_breached_count': agg['breached'],
        })
    elif is_active_admin(user):
        context.update({
            'total_system_users': User.objects.count(),
            'total_categories': Category.objects.count(),
            'total_system_tickets': Ticket.objects.count(),
        })

    return render(request, 'accounts/profile.html', context)


def mask_email_display(email):
    """Helper to mask an email address (kept for internal diagnostics; not leaked to unauthenticated callers)."""
    if not email or '@' not in email:
        return 'your registered email'
    name, domain = email.split('@', 1)
    if len(name) <= 2:
        masked_name = name[0] + '*'
    elif len(name) <= 5:
        masked_name = name[0] + '*' * (len(name) - 2) + name[-1]
    else:
        masked_name = name[:2] + '*' * (len(name) - 4) + name[-2:]
    return f"{masked_name}@{domain}"


@require_http_methods(["GET", "POST"])
@csrf_protect
def password_reset_request_view(request):
    """
    Non-enumerating, rate-limited password reset request view.
    Always returns the same generic confirmation for any non-empty identifier so attackers
    cannot probe account existence, suspension status, or email addresses.
    """
    error = None
    identity = ''

    if request.method == 'POST':
        identity = request.POST.get('identity', '').strip()

        if not identity:
            error = "Please enter your username or registered email address."
        else:
            ip = get_client_ip(request)
            if _atomic_cache_incr(f"auth_reset_rate_{ip}", AUTH_EMAIL_WINDOW_SECONDS) > AUTH_EMAIL_RATE_LIMIT * 3:
                messages.error(request, "Too many password reset requests. Please wait a few minutes and try again.")
                return render(request, 'accounts/password_reset.html', {'error': "Too many password reset requests. Please try again later.", 'identity': identity}, status=429)

            user = User.objects.filter(
                Q(username__iexact=identity) | Q(email__iexact=identity)
            ).select_related('profile').first()

            profile = getattr(user, 'profile', None) if user else None
            is_eligible = (
                user is not None
                and user.is_active
                and profile is not None
                and profile.is_active
                and not profile.is_suspended
                and bool(user.email)
                and profile.is_email_verified
            )

            if is_eligible:
                from django.utils.http import urlsafe_base64_encode
                from django.utils.encoding import force_bytes
                from django.contrib.auth.tokens import default_token_generator
                from django.template.loader import render_to_string
                from .utils import get_site_email_connection, get_site_base_url, queue_email

                uid = urlsafe_base64_encode(force_bytes(user.pk))
                token = default_token_generator.make_token(user)
                base_url = get_site_base_url(request)
                reset_path = reverse('accounts:password_reset_confirm', kwargs={'uidb64': uid, 'token': token})
                reset_link = f"{base_url}{reset_path}"

                _, _, site_name = get_site_email_connection()
                subject = f"[{site_name}] Password Reset Request"
                context = {
                    'user': user,
                    'reset_link': reset_link,
                    'site_name': site_name,
                }
                body = render_to_string('accounts/password_reset_email.html', context)

                try:
                    # Plain-text template -> pass html_message='' so email clients preserve line breaks
                    queue_email(
                        recipient_email=user.email,
                        recipient_name=user.get_full_name() or user.username,
                        subject=subject,
                        body=body,
                        html_message='',
                        notification_type='password_reset',
                    )
                    logger.info("Password reset link queued for user '%s'", _sanitize_log(user.username))
                except Exception as e:
                    logger.error("Failed to queue password reset email for user '%s': %s", _sanitize_log(user.username), e)

            # Uniform response regardless of account existence / suspension / verification state
            request.session['reset_email_masked'] = 'your registered college email address'
            return redirect('accounts:password_reset_done')

    return render(request, 'accounts/password_reset.html', {
        'error': error,
        'identity': identity,
    })


def password_reset_done_view(request):
    """Displays generic confirmation without exposing user emails."""
    masked_email = request.session.pop('reset_email_masked', 'your registered college email address')
    return render(request, 'accounts/password_reset_done.html', {
        'masked_email': masked_email,
    })


class CustomPasswordResetConfirmView(PasswordResetConfirmView):
    """Custom password reset confirm view that blocks suspended/inactive accounts and redirects to login."""
    template_name = 'accounts/password_reset_confirm.html'
    success_url = reverse_lazy('accounts:login')

    def form_valid(self, form):
        user = form.user
        profile = getattr(user, 'profile', None)
        if not user.is_active or not profile or not profile.is_active or profile.is_suspended:
            messages.error(self.request, "This account is suspended or inactive and cannot reset its password.")
            return redirect('accounts:login')

        user = form.save()
        profile.is_email_verified = True
        profile.save(update_fields=['is_email_verified', 'updated_at'])
        logger.info("Password reset completed for user '%s'", _sanitize_log(user.username))
        messages.success(
            self.request,
            "Your password has been successfully reset! You can now log in with your new password."
        )
        return redirect(self.success_url)
