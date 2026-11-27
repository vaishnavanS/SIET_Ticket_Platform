import logging
import time
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.contrib.auth.models import User
from django.views.decorators.http import require_http_methods
from django.views.decorators.csrf import csrf_protect
from django.middleware.csrf import get_token
from django.contrib.auth.views import PasswordResetView, PasswordResetConfirmView
from django.db.models import Count, Q
from django.core.cache import cache
from django.core.paginator import Paginator
from .forms import AdminUserCreationForm, TechnicianGroupForm, CategoryForm
from .models import UserProfile, UserRole, TechnicianGroup
from tickets.models import Category, Ticket, TicketStatus

logger = logging.getLogger(__name__)

# Security: Rate limiting constants
MAX_LOGIN_ATTEMPTS = 5
LOGIN_LOCKOUT_SECONDS = 300  # 5 minutes temporary lockout


def get_client_ip(request):
    """Retrieve client IP address taking reverse proxies into account."""
    x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
    if x_forwarded_for:
        return x_forwarded_for.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR', '127.0.0.1')


def admin_required(view_func):
    """Allow only active users with the application admin role."""
    @login_required(login_url='accounts:login')
    def wrapped_view(request, *args, **kwargs):
        if not request.user.is_staff or request.user.profile.role != UserRole.ADMIN:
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


@require_http_methods(["GET", "POST"])
@csrf_protect
def login_view(request):
    """User login view with IP brute-force rate limiting and security lockout."""
    if request.user.is_authenticated:
        return redirect('accounts:dashboard')

    ip = get_client_ip(request)
    lockout_key = f"login_lockout_{ip}"
    attempts_key = f"login_attempts_{ip}"

    # Check if this IP is currently locked out (render HTTP 200 HTML so mobile browsers don't show a blank 429 error)
    remaining_lockout = _get_lockout_remaining_seconds(lockout_key)
    if remaining_lockout > 0:
        if request.method == 'POST':
            logger.warning(f"Blocked login attempt from locked-out IP {ip}")
        return render(request, 'accounts/login.html', {
            'is_locked_out': True,
            'lockout_remaining_seconds': remaining_lockout,
        })

    entered_username = ''
    if request.method == 'POST':
        username = request.POST.get('username', '').strip()
        entered_username = username
        password = request.POST.get('password', '')

        # Try to authenticate with username or email
        user = None
        if '@' in username:
            try:
                user_obj = User.objects.get(email=username)
                user = authenticate(request, username=user_obj.username, password=password)
            except User.DoesNotExist:
                user = None
        else:
            user = authenticate(request, username=username, password=password)

        if user is not None:
            # Check if user is active and not suspended
            try:
                profile = user.profile
                if not profile.is_active or profile.is_suspended:
                    messages.error(request, 'Your account is inactive or suspended. Please contact admin.')
                    return redirect('accounts:login')
            except UserProfile.DoesNotExist:
                messages.error(request, 'User profile not found. Please contact admin.')
                return redirect('accounts:login')

            # Reset failed attempts counters on success
            cache.delete(attempts_key)
            cache.delete(lockout_key)
            logger.info(f"Successful login for user '{user.username}' (role: {profile.role}) from IP {ip}")

            login(request, user)

            # Handle remember me
            remember_me = request.POST.get('remember_me', False)
            if not remember_me:
                request.session.set_expiry(0)

            return redirect('accounts:dashboard')
        else:
            attempts = cache.get(attempts_key, 0) + 1
            cache.set(attempts_key, attempts, timeout=LOGIN_LOCKOUT_SECONDS)
            logger.warning(f"Failed login attempt ({attempts}/{MAX_LOGIN_ATTEMPTS}) for user '{username}' from IP {ip}")

            if attempts >= MAX_LOGIN_ATTEMPTS:
                lockout_until = time.time() + LOGIN_LOCKOUT_SECONDS
                cache.set(lockout_key, lockout_until, timeout=LOGIN_LOCKOUT_SECONDS)
                logger.error(f"IP {ip} locked out for {LOGIN_LOCKOUT_SECONDS}s after {attempts} failed login attempts")
                return render(request, 'accounts/login.html', {
                    'is_locked_out': True,
                    'lockout_remaining_seconds': LOGIN_LOCKOUT_SECONDS,
                    'entered_username': entered_username,
                })
            else:
                remaining = MAX_LOGIN_ATTEMPTS - attempts
                messages.error(request, f'Invalid username/email or password. {remaining} attempt(s) remaining before temporary lockout.')

    return render(request, 'accounts/login.html', {
        'entered_username': entered_username,
    })


def csrf_failure_view(request, reason=""):
    """Render a friendly SIET-themed page on CSRF failures instead of Django's blank 403 error."""
    ip = get_client_ip(request)
    logger.warning(f"CSRF verification failure on {request.path} from IP {ip}: {reason}")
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
    logger.info(f"User '{username}' logged out.")
    return redirect('accounts:login')


@login_required(login_url='accounts:login')
def dashboard_view(request):
    """Send each authenticated user to their role dashboard."""
    role = request.user.profile.role
    if role == UserRole.ADMIN:
        return redirect('accounts:admin_dashboard')
    if role == UserRole.TECHNICIAN:
        return redirect('accounts:technician_dashboard')
    return redirect('accounts:user_dashboard')


@admin_required
def admin_dashboard(request):
    status_counts = [
        {'label': 'Open', 'value': Ticket.objects.filter(status=TicketStatus.OPEN).count(), 'class': 'open'},
        {'label': 'In progress', 'value': Ticket.objects.filter(status=TicketStatus.IN_PROGRESS).count(), 'class': 'progress'},
        {'label': 'Resolved', 'value': Ticket.objects.filter(status=TicketStatus.RESOLVED).count(), 'class': 'resolved'},
        {'label': 'Closed', 'value': Ticket.objects.filter(status=TicketStatus.CLOSED).count(), 'class': 'closed'},
    ]
    urgency_counts = [
        {'label': 'Low', 'value': Ticket.objects.filter(urgency='low').count(), 'class': 'low'},
        {'label': 'Medium', 'value': Ticket.objects.filter(urgency='medium').count(), 'class': 'medium'},
        {'label': 'High', 'value': Ticket.objects.filter(urgency='high').count(), 'class': 'high'},
        {'label': 'Critical', 'value': Ticket.objects.filter(urgency='critical').count(), 'class': 'critical'},
    ]
    context = {
        'user_count': User.objects.count(),
        'technician_count': UserProfile.objects.filter(role=UserRole.TECHNICIAN).count(),
        'open_count': Ticket.objects.filter(status=TicketStatus.OPEN).count(),
        'breached_count': Ticket.objects.filter(is_sla_breached=True).count(),
        'recent_users': User.objects.select_related('profile').order_by('-date_joined')[:8],
        'recent_tickets': Ticket.objects.select_related('reporter', 'assigned_technician').order_by('-created_at')[:8],
        'status_counts': status_counts,
        'urgency_counts': urgency_counts,
        'total_tickets': Ticket.objects.count(),
    }
    return render(request, 'accounts/admin_dashboard.html', context)


@admin_required
@require_http_methods(['GET', 'POST'])
def admin_create_user(request):
    form = AdminUserCreationForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        form.save()
        return redirect('accounts:admin_users')
    return render(request, 'accounts/admin_create_user.html', {'form': form})


@admin_required
def admin_users(request):
    users_qs = User.objects.select_related('profile').prefetch_related('technician_groups').exclude(username='deleted_user').order_by('username')

    # Counts for quick filter pills
    all_users = User.objects.select_related('profile').exclude(username='deleted_user')
    total_count = all_users.count()
    admin_count = all_users.filter(profile__role=UserRole.ADMIN).count()
    tech_count = all_users.filter(profile__role=UserRole.TECHNICIAN).count()
    user_count = all_users.filter(profile__role=UserRole.NORMAL_USER).count()
    suspended_count = all_users.filter(profile__is_suspended=True).count()

    selected_role = request.GET.get('role', '').strip()
    selected_status = request.GET.get('status', '').strip()
    selected_group = request.GET.get('group', '').strip()
    search_query = request.GET.get('q', '').strip()

    if selected_role in [UserRole.ADMIN, UserRole.TECHNICIAN, UserRole.NORMAL_USER]:
        users_qs = users_qs.filter(profile__role=selected_role)

    if selected_status == 'active':
        users_qs = users_qs.filter(profile__is_suspended=False)
    elif selected_status == 'suspended':
        users_qs = users_qs.filter(profile__is_suspended=True)

    if selected_group:
        try:
            users_qs = users_qs.filter(technician_groups__id=int(selected_group))
        except ValueError:
            pass

    if search_query:
        from django.db.models import Q
        users_qs = users_qs.filter(
            Q(username__icontains=search_query) |
            Q(first_name__icontains=search_query) |
            Q(last_name__icontains=search_query) |
            Q(email__icontains=search_query)
        ).distinct()

    technician_groups = TechnicianGroup.objects.all()

    paginator = Paginator(users_qs, 20)  # 20 users per page
    page_number = request.GET.get('page')
    users_page = paginator.get_page(page_number)

    context = {
        'users': users_page,
        'page_obj': users_page,
        'selected_role': selected_role,
        'selected_status': selected_status,
        'selected_group': selected_group,
        'search_query': search_query,
        'total_count': total_count,
        'admin_count': admin_count,
        'tech_count': tech_count,
        'user_count': user_count,
        'suspended_count': suspended_count,
        'technician_groups': technician_groups,
        'role_choices': UserRole.choices,
    }
    return render(request, 'accounts/admin_users.html', context)


@admin_required
@require_http_methods(['POST'])
def admin_user_action(request, user_id, action):
    user = get_object_or_404(User.objects.select_related('profile'), pk=user_id)
    if user == request.user:
        messages.error(request, "You cannot delete or modify your own active admin account.")
        return redirect('accounts:admin_users')

    if action == 'delete':
        if user.username == 'deleted_user':
            messages.error(request, "The system archive account '[Deleted User]' cannot be deleted.")
            return redirect('accounts:admin_users')

        delete_mode = request.POST.get('delete_mode', 'archive')
        username = user.username

        from django.db import transaction
        from tickets.models import Ticket, TicketComment, TicketHistory, TicketNotification

        try:
            with transaction.atomic():
                # 1. Unassign user from any tickets where they were assigned as technician
                Ticket.objects.filter(assigned_technician=user).update(assigned_technician=None)

                # 2. Delete user's personal notifications
                TicketNotification.objects.filter(recipient=user).delete()

                # 3. Clear technician group memberships
                user.technician_groups.clear()

                if delete_mode == 'purge':
                    # Full purge: erase user's reported tickets & all associated comments/history
                    user_tickets = Ticket.objects.filter(reporter=user)
                    TicketNotification.objects.filter(ticket__in=user_tickets).delete()
                    TicketComment.objects.filter(ticket__in=user_tickets).delete()
                    TicketHistory.objects.filter(ticket__in=user_tickets).delete()
                    user_tickets.delete()

                    # Also delete any comments/history this user created on other tickets
                    TicketComment.objects.filter(author=user).delete()
                    TicketHistory.objects.filter(changed_by=user).delete()

                    # Permanently delete user
                    user.delete()
                    messages.success(request, f"User '{username}' and all associated ticket records were permanently purged.")

                else:
                    # Archive mode: Reassign tickets & comments to system '[Deleted User]'
                    archive_user, _ = User.objects.get_or_create(
                        username='deleted_user',
                        defaults={
                            'first_name': 'Deleted',
                            'last_name': 'User',
                            'email': 'deleted@siet.edu.in',
                            'is_active': False,
                        }
                    )
                    archive_user.set_unusable_password()
                    archive_user.is_active = False
                    archive_user.save(update_fields=['password', 'is_active'])

                    if hasattr(archive_user, 'profile'):
                        archive_user.profile.is_active = False
                        archive_user.profile.is_suspended = True
                        archive_user.profile.save(update_fields=['is_active', 'is_suspended', 'updated_at'])

                    Ticket.objects.filter(reporter=user).update(reporter=archive_user)
                    TicketComment.objects.filter(author=user).update(author=archive_user)
                    TicketHistory.objects.filter(changed_by=user).update(changed_by=archive_user)

                    # Permanently delete user
                    user.delete()
                    messages.success(request, f"User '{username}' was permanently deleted. Any submitted tickets and comments were archived under '[Deleted User]'.")

        except Exception as e:
            logger.error(f"Error deleting user {username}: {e}", exc_info=True)
            messages.error(request, f"An error occurred while deleting user '{username}': {str(e)}")

        return redirect('accounts:admin_users')
    elif action == 'suspend':
        user.is_active = False
        user.save(update_fields=['is_active'])
        if hasattr(user, 'profile'):
            user.profile.is_suspended = True
            user.profile.save(update_fields=['is_suspended', 'updated_at'])
        messages.warning(request, f"User '{user.username}' has been suspended.")
    elif action == 'activate':
        user.is_active = True
        user.save(update_fields=['is_active'])
        if hasattr(user, 'profile'):
            user.profile.is_suspended = False
            user.profile.save(update_fields=['is_suspended', 'updated_at'])
        messages.success(request, f"User '{user.username}' has been activated.")
    elif action == 'reset_password':
        new_password = request.POST.get('new_password', '').strip()
        if len(new_password) < 8:
            messages.error(request, "Password must be at least 8 characters long.")
        else:
            user.set_password(new_password)
            user.save()
            messages.success(request, f"Password for user '{user.username}' has been updated.")
    return redirect('accounts:admin_users')


@admin_required
@require_http_methods(['GET', 'POST'])
def admin_groups(request):
    if request.method == 'POST':
        action = request.POST.get('action', 'create')
        if action == 'create':
            form = TechnicianGroupForm(request.POST)
            if form.is_valid():
                group = form.save()
                cat_ids = request.POST.getlist('categories')
                if cat_ids:
                    Category.objects.filter(id__in=cat_ids).update(assigned_group=group)
                messages.success(request, f"Technician group '{group.name}' created successfully.")
                return redirect('accounts:admin_groups')
            else:
                messages.error(request, "Please correct the errors in the create group form.")
        elif action == 'edit':
            group_id = request.POST.get('group_id')
            group = get_object_or_404(TechnicianGroup, pk=group_id)
            form = TechnicianGroupForm(request.POST, instance=group)
            if form.is_valid():
                form.save()
                cat_ids = request.POST.getlist('categories')
                Category.objects.filter(assigned_group=group).update(assigned_group=None)
                if cat_ids:
                    Category.objects.filter(id__in=cat_ids).update(assigned_group=group)
                messages.success(request, f"Technician group '{group.name}' updated successfully.")
                return redirect('accounts:admin_groups')
            else:
                messages.error(request, "Failed to update technician group.")
        elif action == 'delete':
            group_id = request.POST.get('group_id')
            group = get_object_or_404(TechnicianGroup, pk=group_id)
            name = group.name
            group.delete()
            messages.success(request, f"Technician group '{name}' deleted successfully.")
            return redirect('accounts:admin_groups')

    form = TechnicianGroupForm()
    from tickets.models import CampusLocation
    groups = TechnicianGroup.objects.prefetch_related('technicians', 'categories', 'campus_locations').all()
    all_categories = Category.objects.all()
    all_technicians = User.objects.filter(profile__role=UserRole.TECHNICIAN, profile__is_active=True)
    all_locations = CampusLocation.objects.filter(is_active=True).order_by('name')
    return render(request, 'accounts/admin_groups.html', {
        'form': form,
        'groups': groups,
        'all_categories': all_categories,
        'all_technicians': all_technicians,
        'all_locations': all_locations,
    })


@admin_required
@require_http_methods(['GET', 'POST'])
def admin_categories(request):
    form = CategoryForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        form.save()
        return redirect('accounts:admin_categories')
    categories = Category.objects.select_related('assigned_group').annotate(ticket_count=Count('tickets'))
    return render(request, 'accounts/admin_categories.html', {'form': form, 'categories': categories})


@admin_required
@require_http_methods(['GET', 'POST'])
def admin_email_settings(request):
    from .models import SiteEmailSetting, EmailQueue
    from .utils import get_site_email_connection, process_email_queue, get_site_base_url
    from django.core.mail import EmailMessage

    setting = SiteEmailSetting.get_setting()

    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'save_settings':
            setting.site_name = request.POST.get('site_name', 'SIET Helpdesk').strip()
            setting.from_email = request.POST.get('from_email', 'helpdesk@siet.edu.in').strip()
            setting.site_url = request.POST.get('site_url', '').strip()
            setting.smtp_backend = request.POST.get('smtp_backend', 'console')
            setting.smtp_host = request.POST.get('smtp_host', '').strip()
            try:
                setting.smtp_port = int(request.POST.get('smtp_port', 587))
            except ValueError:
                setting.smtp_port = 587
            use_ssl = ('smtp_use_ssl' in request.POST)
            use_tls = ('smtp_use_tls' in request.POST)
            if use_ssl:
                use_tls = False

            setting.smtp_use_tls = use_tls
            setting.smtp_use_ssl = use_ssl
            setting.smtp_user = request.POST.get('smtp_user', '').strip()

            pwd = request.POST.get('smtp_password', '').replace(' ', '').strip()
            if pwd:
                setting.smtp_password = pwd

            setting.save()
            messages.success(request, "Site Email & SMTP settings have been updated successfully.")
            return redirect('accounts:admin_email_settings')

        elif action == 'toggle_mode':
            new_mode = request.POST.get('mode', '').strip()
            if new_mode in ('smtp', 'console'):
                setting.smtp_backend = new_mode
                setting.save()
                if new_mode == 'smtp':
                    messages.success(request, "⚡ Switched to Production (Live SMTP) mode! System is now configured to dispatch real emails.")
                else:
                    messages.info(request, "Switched to Development Console mode. Outgoing emails will be logged to server terminal logs.")
            return redirect('accounts:admin_email_settings')

        elif action == 'test_email':
            test_recipient = request.POST.get('test_recipient', '').strip()
            if not test_recipient:
                messages.error(request, "Please specify a test recipient email address.")
            else:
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
                    messages.success(request, f"✔ Test email was successfully dispatched to '{test_recipient}'!")
                except Exception as e:
                    messages.error(request, f"❌ Failed to dispatch test email: {str(e)}")
            return redirect('accounts:admin_email_settings')

        elif action == 'process_queue':
            stats = process_email_queue(limit=50, retry_failed=True)
            if stats['processed'] == 0:
                messages.info(request, "The outgoing email queue is already clear. No pending emails were found.")
            else:
                messages.success(
                    request,
                    f"✔ Processed {stats['processed']} queued email(s): {stats['sent']} dispatched successfully, {stats['failed']} failed."
                )
            return redirect('accounts:admin_email_settings')

    queue_stats = {
        'pending': EmailQueue.objects.filter(status=EmailQueue.Status.PENDING).count(),
        'sent': EmailQueue.objects.filter(status=EmailQueue.Status.SENT).count(),
        'failed': EmailQueue.objects.filter(status=EmailQueue.Status.FAILED).count(),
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
    tickets = Ticket.objects.select_related('reporter', 'assigned_technician', 'category').order_by('-created_at')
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


@login_required(login_url='accounts:login')
def technician_dashboard(request):
    scope = request.GET.get('scope', 'my_active')
    status_filter = request.GET.get('status', '')

    base_tickets = Ticket.objects.select_related('category', 'reporter', 'assigned_technician', 'assigned_group')

    # Check SLA breach for active tickets
    for ticket in base_tickets.filter(status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS])[:50]:
        ticket.check_sla_breach()

    my_all_tickets = base_tickets.filter(assigned_technician=request.user)
    my_active_tickets = my_all_tickets.filter(status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS])
    my_resolved_tickets = my_all_tickets.filter(status__in=[TicketStatus.RESOLVED, TicketStatus.CLOSED])
    unassigned_tickets = base_tickets.filter(assigned_technician__isnull=True)

    if scope == 'my_resolved':
        tickets = my_resolved_tickets
    elif scope == 'team':
        tickets = base_tickets.all()
    elif scope == 'unassigned':
        tickets = unassigned_tickets
    else:  # default 'my_active'
        scope = 'my_active'
        tickets = my_active_tickets

    if status_filter in dict(TicketStatus.choices):
        tickets = tickets.filter(status=status_filter)

    paginator = Paginator(tickets.order_by('-created_at'), 15)  # 15 tickets per page
    page_number = request.GET.get('page')
    tickets_page = paginator.get_page(page_number)

    context = {
        'tickets': tickets_page,
        'page_obj': tickets_page,
        'scope': scope,
        'my_active_count': my_active_tickets.count(),
        'in_progress_count': my_all_tickets.filter(status=TicketStatus.IN_PROGRESS).count(),
        'my_resolved_count': my_resolved_tickets.count(),
        'team_total_count': base_tickets.count(),
        'unassigned_count': unassigned_tickets.count(),
        'sla_breached_count': my_all_tickets.filter(is_sla_breached=True).count(),
        'selected_status': status_filter,
        'status_choices': TicketStatus.choices,
    }
    return render(request, 'accounts/technician_dashboard.html', context)



@login_required(login_url='accounts:login')
def user_dashboard(request):
    from tickets.models import ServiceCatalogItem
    tickets = Ticket.objects.filter(reporter=request.user).select_related('category', 'assigned_technician')
    
    catalog_count = ServiceCatalogItem.objects.filter(is_active=True).count()
    open_count = tickets.filter(status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS]).count()
    closed_count = tickets.filter(status__in=[TicketStatus.RESOLVED, TicketStatus.CLOSED]).count()

    return render(request, 'accounts/user_dashboard.html', {
        'recent_tickets': tickets.order_by('-created_at')[:5],
        'total_count': tickets.count(),
        'open_count': open_count,
        'closed_count': closed_count,
        'catalog_count': catalog_count,
    })




from .utils import send_verification_email, verify_token
from django.conf import settings
from django.urls import reverse_lazy

def verify_email_view(request, token):
    """Verify user's email address from token link"""
    user_id, email = verify_token(token)
    if not user_id or not email:
        messages.error(request, "The email verification link is invalid or has expired. Please request a new verification link from your profile.")
        if request.user.is_authenticated:
            return redirect('accounts:profile')
        return redirect('accounts:login')

    try:
        target_user = User.objects.get(pk=user_id, email=email)
        profile, _ = UserProfile.objects.get_or_create(user=target_user)
        profile.is_email_verified = True
        profile.save(update_fields=['is_email_verified', 'updated_at'])
        messages.success(request, f"✔ Your email address '{email}' has been successfully verified!")
    except User.DoesNotExist:
        messages.error(request, "User account associated with this verification link could not be found.")

    if request.user.is_authenticated:
        return redirect('accounts:profile')
    return redirect('accounts:login')


@login_required(login_url='accounts:login')
def profile_view(request):
    """User profile view with role-specific data and email verification"""
    user = request.user
    profile, created = UserProfile.objects.get_or_create(user=user)

    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'update_profile':
            first_name = request.POST.get('first_name', '').strip()
            last_name = request.POST.get('last_name', '').strip()
            email = request.POST.get('email', '').strip()
            phone_number = request.POST.get('phone_number', '').strip()
            department = request.POST.get('department', '').strip()

            email_changed = (email.lower() != user.email.lower())

            user.first_name = first_name
            user.last_name = last_name
            user.email = email
            user.save()

            profile.phone_number = phone_number
            profile.department = department
            if email_changed:
                profile.is_email_verified = False
            profile.save()

            if email_changed and email:
                success, msg = send_verification_email(request, user)
                if success:
                    messages.warning(request, f"Profile updated! A verification link was sent to '{email}'. Please check your inbox to verify.")
                else:
                    messages.warning(request, f"Profile updated, but we could not dispatch verification email: {msg}")
            else:
                messages.success(request, "Your profile details have been updated successfully.")
            return redirect('accounts:profile')

        elif action == 'send_verification':
            if not user.email:
                messages.error(request, "Please configure your email address in Edit Profile first.")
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
    }

    if profile.role == UserRole.NORMAL_USER:
        user_tickets = Ticket.objects.filter(reporter=user)
        context.update({
            'total_tickets': user_tickets.count(),
            'open_tickets': user_tickets.filter(status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS]).count(),
            'resolved_tickets': user_tickets.filter(status__in=[TicketStatus.RESOLVED, TicketStatus.CLOSED]).count(),
            'recent_tickets': user_tickets.order_by('-created_at')[:4],
        })
    elif profile.role == UserRole.TECHNICIAN:
        tech_tickets = Ticket.objects.filter(assigned_technician=user)
        assigned_groups = user.technician_groups.all()
        context.update({
            'total_assigned': tech_tickets.count(),
            'active_assigned': tech_tickets.filter(status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS]).count(),
            'resolved_assigned': tech_tickets.filter(status__in=[TicketStatus.RESOLVED, TicketStatus.CLOSED]).count(),
            'sla_breached_count': tech_tickets.filter(is_sla_breached=True).count(),
            'assigned_groups': assigned_groups,
            'recent_tickets': tech_tickets.order_by('-created_at')[:4],
        })
    elif profile.role == UserRole.ADMIN or user.is_staff:
        context.update({
            'total_system_users': User.objects.count(),
            'total_categories': Category.objects.count(),
            'total_system_tickets': Ticket.objects.count(),
            'total_groups': TechnicianGroup.objects.count(),
            'recent_tickets': Ticket.objects.order_by('-created_at')[:4],
        })

    return render(request, 'accounts/profile.html', context)


def mask_email_display(email):
    """Helper to mask an email address for safe public confirmation displays"""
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


def password_reset_request_view(request):
    """
    Enhanced password reset view allowing username or email input with
    strict verification and detailed contextual guidance.
    """
    error = None
    identity = ''

    if request.method == 'POST':
        identity = request.POST.get('identity', '').strip()

        if not identity:
            error = "Please enter your username or registered email address."
        else:
            # Case-insensitive lookup by username OR email
            user = User.objects.filter(
                Q(username__iexact=identity) | Q(email__iexact=identity)
            ).first()

            # Only dispatch reset email if user exists, not suspended, has email, and is verified
            profile = getattr(user, 'profile', None) if user else None
            is_suspended = profile.is_suspended if profile else False
            is_verified = profile.is_email_verified if profile else True

            if user:
                if is_suspended:
                    error = "Your account is suspended. Please contact the Network Team to get this resolved."
                elif not user.email:
                    error = "No email address is linked to this account. Please contact the Network Team to get this resolved."
                elif not is_verified:
                    error = "Your email address has not been verified. Please contact the Network Team to get this resolved."
                else:
                    from django.utils.http import urlsafe_base64_encode
                    from django.utils.encoding import force_bytes
                    from django.contrib.auth.tokens import default_token_generator
                    from django.template.loader import render_to_string
                    from django.core.mail import EmailMessage
                    from .utils import get_site_email_connection, get_site_base_url

                    uid = urlsafe_base64_encode(force_bytes(user.pk))
                    token = default_token_generator.make_token(user)
                    base_url = get_site_base_url(request)
                    reset_link = f"{base_url}/accounts/password-reset/{uid}/{token}/"

                    _, _, site_name = get_site_email_connection()
                    subject = f"[{site_name}] Password Reset Request"
                    context = {
                        'user': user,
                        'reset_link': reset_link,
                        'site_name': site_name,
                    }
                    body = render_to_string('accounts/password_reset_email.html', context)

                    try:
                        from .utils import queue_email
                        queue_email(
                            recipient_email=user.email,
                            recipient_name=user.get_full_name() or user.username,
                            subject=subject,
                            body=body,
                            html_message=body,
                            notification_type='password_reset',
                        )
                        logger.info(f"Password reset link queued for {user.email} for user {user.username}")
                    except Exception as e:
                        logger.error(f"Failed to queue password reset email to {user.email}: {e}")

                    request.session['reset_email_masked'] = mask_email_display(user.email)
                    messages.info(request, "If an account matches, a reset link has been sent.")
                    return redirect('accounts:password_reset_done')
            else:
                error = "No account found with this username or email address. Please check your credentials or contact the Network Team to get this resolved."

    return render(request, 'accounts/password_reset.html', {
        'error': error,
        'identity': identity
    })


def password_reset_done_view(request):
    """Displays confirmation of dispatched password reset link with masked email address"""
    masked_email = request.session.pop('reset_email_masked', 'your registered email')
    return render(request, 'accounts/password_reset_done.html', {
        'masked_email': masked_email
    })


class CustomPasswordResetConfirmView(PasswordResetConfirmView):
    """Custom password reset confirm view that updates user password in DB and redirects directly to login"""
    template_name = 'accounts/password_reset_confirm.html'
    success_url = reverse_lazy('accounts:login')

    def form_valid(self, form):
        user = form.save()
        if hasattr(user, 'profile'):
            user.profile.is_email_verified = True
            user.profile.save(update_fields=['is_email_verified', 'updated_at'])
        messages.success(
            self.request,
            "Your password has been successfully reset! You can now log in with your new password."
        )
        return redirect(self.success_url)



