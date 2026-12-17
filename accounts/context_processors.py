from django.urls import reverse, NoReverseMatch

from accounts.models import UserRole, AccountType

ROLE_LABELS = {
    UserRole.ADMIN: 'Administrator',
    UserRole.INSTRUCTOR: 'Incharge',
    UserRole.TECHNICIAN: 'Technician',
    UserRole.NORMAL_USER: 'Member',
}


def _url(name):
    try:
        return reverse(name)
    except NoReverseMatch:
        return None


def _item(label, name, icon, vn, extra_active=()):
    url = _url(name)
    if not url:
        return None
    return {
        'label': label,
        'url': url,
        'icon': icon,
        'active': vn == name or vn in extra_active,
        'children': [],
    }


def _group(label, icon, children):
    children = [c for c in children if c]
    if not children:
        return None
    return {
        'label': label,
        'url': '',
        'icon': icon,
        'active': any(c['active'] for c in children),
        'children': children,
    }


def is_active_admin(user):
    """Canonical active-admin check shared uniformly across all apps."""
    if not user or not getattr(user, 'is_authenticated', False) or not getattr(user, 'is_active', False):
        return False
    profile = getattr(user, 'profile', None)
    if not profile or not profile.is_active or profile.is_suspended:
        return False
    return bool(user.is_superuser or (user.is_staff and profile.role == UserRole.ADMIN))


def can_use_venues(user):
    """
    Venue booking is strictly restricted to active, non-suspended Administrators and
    verified staff/teacher accounts (@siet.ac.in or authoritative TEACHER/STAFF account_type).
    Students cannot self-escalate by changing their profile email.
    """
    if not user or not getattr(user, 'is_authenticated', False) or not getattr(user, 'is_active', False):
        return False
    profile = getattr(user, 'profile', None)
    if not profile or not profile.is_active or profile.is_suspended:
        return False
    if is_active_admin(user):
        return True
    if profile.requires_email_verification and not profile.is_email_verified:
        return False
    if profile.account_type in (AccountType.TEACHER, AccountType.STAFF):
        return True
    email = (getattr(user, 'email', '') or '').strip().lower()
    if profile.account_type != AccountType.STUDENT and email.endswith('@siet.ac.in') and profile.is_email_verified:
        return True
    return False


def nav_context(request):
    """Build the role-aware navigation shown in the topbar and the mobile drawer."""
    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated:
        return {}
    profile = getattr(user, 'profile', None)
    role = profile.role if profile else UserRole.NORMAL_USER
    match = getattr(request, 'resolver_match', None)
    vn = match.view_name if match else ''

    can_book = can_use_venues(user)
    report = _item('Report an Issue', 'tickets:create', 'plus', vn)
    mine = _item('My Tickets', 'tickets:my_tickets', 'ticket', vn)
    solutions = _item('Solutions', 'tickets:solutions_list', 'book', vn, ('tickets:solutions',))
    venues = _item('Venue Booking', 'bookings:index', 'building', vn, ('bookings:my_bookings',)) if can_book else None

    if role == UserRole.ADMIN:
        items = [
            _item('Overview', 'accounts:admin_dashboard', 'home', vn),
            _item('Issue Reports', 'accounts:admin_tickets', 'list', vn),
            _group('Administration', 'sliders', [
                _item('Users and Roles', 'accounts:admin_users', 'users', vn, ('accounts:admin_create_user',)),
                _item('Issue Titles and Incharge', 'accounts:admin_categories', 'tag', vn),
                _item('Campus Locations', 'tickets:admin_locations', 'map-pin', vn),
                _item('Forms and Dynamic Studio', 'tickets:form_builder', 'layers', vn, ('tickets:field_edit',)),
                _item('Solutions and Quick Fixes', 'tickets:admin_solutions', 'book', vn, ('tickets:admin_solution_edit',)),
                _item('Service Catalog', 'tickets:catalog_manager', 'grid', vn),
                _item('Email and SMTP', 'accounts:admin_email_settings', 'mail', vn),
                _item('Daily Reports', 'reports:recipients', 'bar-chart', vn),
            ]),
            venues,
            report,
            mine,
        ]
    elif role == UserRole.INSTRUCTOR:
        items = [
            _item('Incharge Dashboard', 'accounts:instructor_dashboard', 'home', vn),
            report, mine, solutions, venues,
        ]
    elif role == UserRole.TECHNICIAN:
        items = [
            _item('My Work', 'accounts:technician_dashboard', 'wrench', vn),
            report, mine,
            _item('Solutions Manager', 'tickets:admin_solutions', 'book', vn, ('tickets:admin_solution_edit',)),
            venues,
        ]
    else:
        items = [
            _item('Home', 'accounts:user_dashboard', 'home', vn),
            report, mine, solutions,
            _item('Service Catalog', 'tickets:user_catalog', 'grid', vn),
            venues,
        ]

    return {
        'nav_items': [i for i in items if i],
        'nav_role': role,
        'nav_role_label': ROLE_LABELS.get(role, 'Member'),
        'can_book_venue': can_book,
    }
