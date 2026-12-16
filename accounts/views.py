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
from .forms import AdminUserCreationForm, SelfRegistrationForm, CategoryForm, classify_college_email
from .models import UserProfile, UserRole, AccountType
from tickets.models import Category, Ticket, TicketStatus
from tickets.privacy import get_display_reporter, get_display_technician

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
        profile = getattr(request.user, 'profile', None)
        if not request.user.is_staff or not profile or profile.role != UserRole.ADMIN:
            return redirect('accounts:dashboard')
        return view_func(request, *args, **kwargs)
    return wrapped_view


def instructor_required(view_func):
    """Allow only active users with the Instructor (Incharge) role."""
    @login_required(login_url='accounts:login')
    def wrapped_view(request, *args, **kwargs):
        profile = getattr(request.user, 'profile', None)
        if not profile or profile.role != UserRole.INSTRUCTOR:
            return redirect('accounts:dashboard')
        return view_func(request, *args, **kwargs)
    return wrapped_view


def technician_required(view_func):
    """Allow only active users with the Technician role."""
    @login_required(login_url='accounts:login')
    def wrapped_view(request, *args, **kwargs):
        profile = getattr(request.user, 'profile', None)
        if not profile or profile.role != UserRole.TECHNICIAN:
            return redirect('accounts:dashboard')
        return view_func(request, *args, **kwargs)
    return wrapped_view


def normal_user_required(view_func):
    """Allow only users whose active role is Normal User on the normal dashboard."""
    @login_required(login_url='accounts:login')
    def wrapped_view(request, *args, **kwargs):
        profile = getattr(request.user, 'profile', None)
        if not profile or profile.role != UserRole.NORMAL_USER:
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

        # Try to authenticate with username or college email (case-insensitive)
        user = None
        if '@' in username:
            user_obj = User.objects.filter(email__iexact=username).first()
            if user_obj:
                user = authenticate(request, username=user_obj.username, password=password)
        else:
            user = authenticate(request, username=username, password=password)

        if user is not None:
            # Check if user is active, not suspended, and complies with college domain rules
            try:
                profile = user.profile
                if not profile.is_active or profile.is_suspended:
                    messages.error(request, 'Your account is inactive or suspended. Please contact admin.')
                    return redirect('accounts:login')
                # Enforce allowed college domains (@srishakthi.ac.in / @siet.ac.in) for non-admin accounts with an email
                is_admin_acct = user.is_staff or profile.role == UserRole.ADMIN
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


@require_http_methods(["GET", "POST"])
@csrf_protect
def register_view(request):
    """Self-service college account registration restricted to @srishakthi.ac.in and @siet.ac.in."""
    if request.user.is_authenticated:
        return redirect('accounts:dashboard')

    form = SelfRegistrationForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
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
    """Resend email verification link for unverified self-registered users."""
    email = (request.POST.get('email') or '').strip().lower()
    if email:
        user = User.objects.filter(email__iexact=email).select_related('profile').first()
        if user and hasattr(user, 'profile') and not user.profile.is_email_verified and not user.profile.is_suspended:
            send_verification_email(request, user)
    messages.info(request, "If that unverified college email is registered, a fresh verification link has been queued.")
    return redirect('accounts:login')


@login_required(login_url='accounts:login')
def dashboard_view(request):
    """Send each authenticated user to their role dashboard."""
    role = request.user.profile.role
    if role == UserRole.ADMIN:
        return redirect('accounts:admin_dashboard')
    if role == UserRole.INSTRUCTOR:
        return redirect('accounts:instructor_dashboard')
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
        'instructor_count': UserProfile.objects.filter(role=UserRole.INSTRUCTOR).count(),
        'technician_count': UserProfile.objects.filter(role=UserRole.TECHNICIAN).count(),
        'open_count': Ticket.objects.filter(status=TicketStatus.OPEN).count(),
        'breached_count': Ticket.objects.filter(is_sla_breached=True).count(),
        'recent_users': User.objects.select_related('profile').order_by('-date_joined')[:8],
        'recent_tickets': Ticket.objects.select_related('reporter', 'assigned_instructor', 'assigned_technician').order_by('-created_at')[:8],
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
    users_qs = User.objects.select_related('profile').exclude(username='deleted_user').order_by('username')

    # Counts for quick filter pills
    all_users = User.objects.select_related('profile').exclude(username='deleted_user')
    total_count = all_users.count()
    admin_count = all_users.filter(profile__role=UserRole.ADMIN).count()
    instructor_count = all_users.filter(profile__role=UserRole.INSTRUCTOR).count()
    tech_count = all_users.filter(profile__role=UserRole.TECHNICIAN).count()
    user_count = all_users.filter(profile__role=UserRole.NORMAL_USER).count()
    suspended_count = all_users.filter(profile__is_suspended=True).count()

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
        from django.db.models import Q
        users_qs = users_qs.filter(
            Q(username__icontains=search_query) |
            Q(first_name__icontains=search_query) |
            Q(last_name__icontains=search_query) |
            Q(email__icontains=search_query)
        ).distinct()

    paginator = Paginator(users_qs, 20)  # 20 users per page
    page_number = request.GET.get('page')
    users_page = paginator.get_page(page_number)

    context = {
        'users': users_page,
        'page_obj': users_page,
        'selected_role': selected_role,
        'selected_status': selected_status,
        'search_query': search_query,
        'total_count': total_count,
        'admin_count': admin_count,
        'instructor_count': instructor_count,
        'tech_count': tech_count,
        'user_count': user_count,
        'suspended_count': suspended_count,
        'role_choices': UserRole.choices,
        'account_type_choices': AccountType.choices,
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
                # 1. Unassign user from any tickets/categories where they were technician or incharge instructor
                Ticket.objects.filter(assigned_technician=user).update(assigned_technician=None)
                Ticket.objects.filter(assigned_instructor=user).update(assigned_instructor=None)
                Category.objects.filter(incharge_instructor=user).update(incharge_instructor=None)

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
    elif action == 'edit_user':
        first_name = request.POST.get('first_name', '').strip()
        last_name = request.POST.get('last_name', '').strip()
        email = request.POST.get('email', '').strip().lower()
        department = request.POST.get('department', '').strip()
        phone_number = request.POST.get('phone_number', '').strip()
        new_role = request.POST.get('role', '').strip()
        new_account_type = request.POST.get('account_type', '').strip()

        if email and User.objects.filter(email__iexact=email).exclude(pk=user.pk).exists():
            messages.error(request, f"Another account already uses the email '{email}'.")
            return redirect('accounts:admin_users')

        user.first_name = first_name
        user.last_name = last_name
        user.email = email
        valid_roles = dict(UserRole.choices)
        valid_types = dict(AccountType.choices)

        profile, _ = UserProfile.objects.get_or_create(user=user)
        if new_role in valid_roles:
            profile.role = new_role
            user.is_staff = (new_role == UserRole.ADMIN)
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
        messages.success(request, f"Account '{user.username}' updated successfully.")
    elif action == 'change_role':
        new_role = request.POST.get('role', '').strip()
        new_account_type = request.POST.get('account_type', '').strip()
        valid_roles = dict(UserRole.choices)
        valid_account_types = dict(AccountType.choices)
        if new_role not in valid_roles:
            messages.error(request, "Invalid role selected.")
        else:
            profile, _ = UserProfile.objects.get_or_create(user=user)
            old_role = profile.role
            profile.role = new_role
            if new_account_type in valid_account_types:
                profile.account_type = new_account_type
            profile.save()
            user.is_staff = (new_role == UserRole.ADMIN)
            user.save(update_fields=['is_staff'])
            if old_role == UserRole.TECHNICIAN and new_role != UserRole.TECHNICIAN:
                user.technician_groups.clear()
            messages.success(request, f"Updated '{user.username}' role to {valid_roles[new_role]}.")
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
    new_name = (request.POST.get('name') or '').strip()
    new_desc = request.POST.get('description')
    instructor_id = request.POST.get('incharge_instructor', '').strip()

    if new_name and new_name != category.name:
        if not Category.objects.filter(name__iexact=new_name).exclude(pk=category.pk).exists():
            category.name = new_name
    if new_desc is not None:
        category.description = new_desc.strip()

    if instructor_id:
        instructor = User.objects.filter(
            pk=instructor_id,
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
    category.delete()
    messages.success(request, f"Issue Title '{name}' removed.")
    return redirect('accounts:admin_categories')


@admin_required
@require_http_methods(['POST'])
def admin_issue_preset_action(request):
    """Admin CRUD for zero-typing clickable Issue Options (IssuePreset) under each Category."""
    from tickets.models import IssuePreset, TicketUrgency
    action = request.POST.get('action', 'add')

    if action == 'add':
        cat = get_object_or_404(Category, pk=request.POST.get('category_id'))
        title = (request.POST.get('title') or '').strip()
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
    elif action == 'edit':
        preset = get_object_or_404(IssuePreset, pk=request.POST.get('preset_id'))
        title = (request.POST.get('title') or '').strip()
        desc = (request.POST.get('default_description') or '').strip()
        urgency = request.POST.get('default_urgency', preset.default_urgency)
        if title:
            preset.title = title
        preset.default_description = desc
        if urgency in dict(TicketUrgency.choices):
            preset.default_urgency = urgency
        preset.is_active = ('is_active' in request.POST)
        preset.save()
        messages.success(request, f"Updated issue option '{preset.title}'.")
    elif action == 'toggle':
        preset = get_object_or_404(IssuePreset, pk=request.POST.get('preset_id'))
        preset.is_active = not preset.is_active
        preset.save(update_fields=['is_active', 'updated_at'])
        messages.success(request, f"Issue option '{preset.title}' is now {'enabled' if preset.is_active else 'hidden'}.")
    elif action == 'delete':
        preset = get_object_or_404(IssuePreset, pk=request.POST.get('preset_id'))
        title = preset.title
        preset.delete()
        messages.success(request, f"Deleted issue option '{title}'.")

    return redirect('accounts:admin_categories')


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
            setting.from_email = request.POST.get('from_email', 'helpdesk@siet.ac.in').strip()
            setting.site_url = request.POST.get('site_url', '').strip()
            setting.smtp_backend = request.POST.get('smtp_backend', 'console')
            setting.smtp_host = request.POST.get('smtp_host', '').strip()
            try:
                setting.smtp_port = int(request.POST.get('smtp_port', 587))
            except ValueError:
                setting.smtp_port = 587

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

            setting.smtp_use_tls = use_tls
            setting.smtp_use_ssl = use_ssl
            setting.smtp_user = request.POST.get('smtp_user', '').strip()

            pwd = request.POST.get('smtp_password', '').replace(' ', '').strip()
            if pwd:
                setting.smtp_password = pwd

            setting.save()
            messages.success(request, "Site Email & SMTP settings have been updated successfully.")
            return redirect('accounts:admin_email_settings')

        elif action == 'test_connection':
            conn, _, _ = get_site_email_connection()
            try:
                conn.open()
                conn.close()
                if setting.smtp_backend == 'console':
                    messages.info(request, "Console backend active: no external SMTP socket opened. Switch to Live SMTP to verify your mail server.")
                else:
                    messages.success(request, f"SMTP handshake succeeded with {setting.smtp_host}:{setting.smtp_port}.")
            except Exception as e:
                messages.error(request, f"SMTP connection failed ({setting.smtp_host}:{setting.smtp_port}): {str(e)}")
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
                    messages.success(request, f"Test email was successfully dispatched to '{test_recipient}'.")
                except Exception as e:
                    messages.error(request, f"Failed to dispatch test email: {str(e)}")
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

    for ticket in incharge_tickets.filter(status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS])[:50]:
        ticket.check_sla_breach()

    awaiting_tickets = incharge_tickets.filter(assigned_technician__isnull=True).exclude(status=TicketStatus.CLOSED)
    allocated_active_tickets = incharge_tickets.filter(
        assigned_technician__isnull=False,
        status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS]
    )
    pending_verification_tickets = incharge_tickets.filter(status=TicketStatus.RESOLVED)
    closed_tickets = incharge_tickets.filter(status=TicketStatus.CLOSED)

    if scope == 'allocated':
        tickets = allocated_active_tickets
    elif scope == 'pending_verification':
        tickets = pending_verification_tickets
    elif scope == 'closed':
        tickets = closed_tickets
    elif scope == 'all':
        tickets = incharge_tickets
    else:
        scope = 'awaiting'
        tickets = awaiting_tickets

    if status_filter in dict(TicketStatus.choices):
        tickets = tickets.filter(status=status_filter)

    paginator = Paginator(tickets.order_by('-created_at'), 15)
    page_number = request.GET.get('page')
    tickets_page = paginator.get_page(page_number)

    # Anonymize reporter identity for Instructor view
    for t in tickets_page:
        rep_name, rep_sub, _ = get_display_reporter(t, request.user)
        t.display_reporter_name = rep_name
        t.display_reporter_sub = rep_sub

    available_technicians = User.objects.filter(
        profile__role=UserRole.TECHNICIAN,
        profile__is_active=True,
        profile__is_suspended=False,
    ).select_related('profile').order_by('first_name', 'last_name', 'username')

    my_reported_count = Ticket.objects.filter(reporter=request.user).count()

    return render(request, 'accounts/instructor_dashboard.html', {
        'tickets': tickets_page,
        'page_obj': tickets_page,
        'scope': scope,
        'awaiting_count': awaiting_tickets.count(),
        'allocated_count': allocated_active_tickets.count(),
        'pending_verification_count': pending_verification_tickets.count(),
        'closed_count': closed_tickets.count(),
        'all_incharge_count': incharge_tickets.count(),
        'my_reported_count': my_reported_count,
        'selected_status': status_filter,
        'status_choices': TicketStatus.choices,
        'available_technicians': available_technicians,
        'incharge_categories': Category.objects.filter(incharge_instructor=request.user).order_by('name'),
    })


@instructor_required
@require_http_methods(['POST'])
def instructor_allocate_technician(request, ticket_id):
    ticket = get_object_or_404(Ticket.objects.select_related('category', 'reporter'), pk=ticket_id)
    if ticket.assigned_instructor_id != request.user.id and ticket.category.incharge_instructor_id != request.user.id:
        messages.error(request, "You are not authorized to allocate this ticket.")
        return redirect('accounts:instructor_dashboard')
    if ticket.assigned_technician_id:
        messages.warning(request, "This ticket already has an allocated technician.")
        return redirect('accounts:instructor_dashboard')

    technician_id = request.POST.get('technician')
    technician = User.objects.filter(
        pk=technician_id,
        profile__role=UserRole.TECHNICIAN,
        profile__is_active=True,
        profile__is_suspended=False,
    ).select_related('profile').first()
    if not technician:
        messages.error(request, "Select an active technician.")
        return redirect('accounts:instructor_dashboard')

    ticket.allocate_technician(technician, assigned_by=request.user)
    messages.success(request, f"Ticket #{ticket.ticket_number} allocated to a technician. Email notification queued.")
    return redirect('accounts:instructor_dashboard')


@technician_required
def technician_dashboard(request):
    """Technician workspace: strictly shows tickets allocated by Incharge, split by Need to Solve, Awaiting Client Confirmation, and Closed."""
    scope = request.GET.get('scope', 'need_to_resolve')
    status_filter = request.GET.get('status', '')

    my_all_tickets = Ticket.objects.filter(
        assigned_technician=request.user
    ).select_related('category', 'reporter', 'assigned_instructor', 'assigned_technician', 'campus_location')

    for ticket in my_all_tickets.filter(status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS])[:50]:
        ticket.check_sla_breach()

    need_to_resolve_tickets = my_all_tickets.filter(status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS])
    awaiting_confirmation_tickets = my_all_tickets.filter(status=TicketStatus.RESOLVED)
    closed_tickets = my_all_tickets.filter(status=TicketStatus.CLOSED)
    my_resolved_tickets = my_all_tickets.filter(status__in=[TicketStatus.RESOLVED, TicketStatus.CLOSED])

    if scope in ('awaiting_confirmation', 'resolved'):
        scope = 'awaiting_confirmation'
        tickets = awaiting_confirmation_tickets
    elif scope == 'closed':
        tickets = closed_tickets
    elif scope == 'my_resolved':
        tickets = my_resolved_tickets
    elif scope in ('all', 'all_allocated'):
        scope = 'all'
        tickets = my_all_tickets
    else:
        scope = 'need_to_resolve'
        tickets = need_to_resolve_tickets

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
        'my_active_count': need_to_resolve_tickets.count(),
        'need_to_resolve_count': need_to_resolve_tickets.count(),
        'in_progress_count': my_all_tickets.filter(status=TicketStatus.IN_PROGRESS).count(),
        'awaiting_confirmation_count': awaiting_confirmation_tickets.count(),
        'closed_count': closed_tickets.count(),
        'my_resolved_count': my_resolved_tickets.count(),
        'all_allocated_count': my_all_tickets.count(),
        'sla_breached_count': my_all_tickets.filter(is_sla_breached=True).count(),
        'selected_status': status_filter,
        'status_choices': TicketStatus.choices,
    }
    return render(request, 'accounts/technician_dashboard.html', context)


@normal_user_required
def user_dashboard(request):
    from tickets.models import ServiceCatalogItem
    tickets = Ticket.objects.filter(reporter=request.user).select_related('category', 'assigned_technician')

    catalog_count = ServiceCatalogItem.objects.filter(is_active=True).count()
    open_count = tickets.filter(status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS]).count()
    awaiting_confirm_count = tickets.filter(status=TicketStatus.RESOLVED).count()
    closed_count = tickets.filter(status=TicketStatus.CLOSED).count()

    return render(request, 'accounts/user_dashboard.html', {
        'recent_tickets': tickets.order_by('-created_at')[:5],
        'total_count': tickets.count(),
        'open_count': open_count,
        'awaiting_confirm_count': awaiting_confirm_count,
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
        profile.requires_email_verification = False
        profile.save(update_fields=['is_email_verified', 'requires_email_verification', 'updated_at'])
        messages.success(request, f"Your email address '{email}' has been successfully verified. You can now sign in.")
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
        'my_reported_total': Ticket.objects.filter(reporter=user).count(),
    }

    if profile.role == UserRole.NORMAL_USER:
        user_tickets = Ticket.objects.filter(reporter=user)
        context.update({
            'total_tickets': user_tickets.count(),
            'open_tickets': user_tickets.filter(status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS]).count(),
            'resolved_tickets': user_tickets.filter(status__in=[TicketStatus.RESOLVED, TicketStatus.CLOSED]).count(),
            'recent_tickets': user_tickets.order_by('-created_at')[:4],
        })
    elif profile.role == UserRole.INSTRUCTOR:
        incharge_tickets = Ticket.objects.filter(
            Q(assigned_instructor=user) | Q(assigned_instructor__isnull=True, category__incharge_instructor=user)
        ).distinct()
        context.update({
            'total_incharge': incharge_tickets.count(),
            'awaiting_allocation': incharge_tickets.filter(assigned_technician__isnull=True).exclude(status=TicketStatus.CLOSED).count(),
            'resolved_incharge': incharge_tickets.filter(status__in=[TicketStatus.RESOLVED, TicketStatus.CLOSED]).count(),
            'incharge_categories': Category.objects.filter(incharge_instructor=user),
            'recent_tickets': incharge_tickets.order_by('-created_at')[:4],
        })
    elif profile.role == UserRole.TECHNICIAN:
        tech_tickets = Ticket.objects.filter(assigned_technician=user)
        context.update({
            'total_assigned': tech_tickets.count(),
            'active_assigned': tech_tickets.filter(status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS]).count(),
            'resolved_assigned': tech_tickets.filter(status__in=[TicketStatus.RESOLVED, TicketStatus.CLOSED]).count(),
            'sla_breached_count': tech_tickets.filter(is_sla_breached=True).count(),
            'recent_tickets': tech_tickets.order_by('-created_at')[:4],
        })
    elif profile.role == UserRole.ADMIN or user.is_staff:
        context.update({
            'total_system_users': User.objects.count(),
            'total_categories': Category.objects.count(),
            'total_system_tickets': Ticket.objects.count(),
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
