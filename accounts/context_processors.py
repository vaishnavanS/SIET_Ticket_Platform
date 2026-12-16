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


def can_use_venues(user):
    """Venue booking is only for staff (siet.ac.in) accounts and administrators."""
    profile = getattr(user, 'profile', None)
    email = (getattr(user, 'email', '') or '').strip().lower()
    if getattr(user, 'is_staff', False):
        return True
    if email.endswith('@siet.ac.in'):
        return True
    if not profile:
        return False
    return profile.role == UserRole.ADMIN or profile.account_type == AccountType.TEACHER


def nav_context(request):
    """Build the role-aware navigation shown in the topbar and the mobile drawer."""
    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated:
        return {}
    profile = getattr(user, 'profile', None)
    role = profile.role if profile else UserRole.NORMAL_USER
    match = getattr(request, 'resolver_match', None)
    vn = match.view_name if match else ''

    report = _item('Report an Issue', 'tickets:create', 'plus', vn)
    mine = _item('My Tickets', 'tickets:my_tickets', 'ticket', vn)
    solutions = _item('Solutions', 'tickets:solutions_list', 'book', vn, ('tickets:solutions',))
    venues = _item('Venue Booking', 'bookings:index', 'building', vn, ('bookings:my_bookings',)) if can_use_venues(user) else None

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
        'can_book_venue': can_use_venues(user),
    }
