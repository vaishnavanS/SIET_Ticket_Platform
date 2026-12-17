from accounts.models import UserRole


def _user_role(user):
    if not user or not getattr(user, 'is_authenticated', False) or not getattr(user, 'is_active', False):
        return None
    profile = getattr(user, 'profile', None)
    if not profile or not profile.is_active or profile.is_suspended:
        return None
    if user.is_superuser or (user.is_staff and profile.role == UserRole.ADMIN):
        return UserRole.ADMIN
    return profile.role


def get_ticket_viewer_role(ticket, user):
    """Determine viewer's effective role for privacy masking on a specific ticket."""
    role = _user_role(user)
    if role is None:
        return None
    if role == UserRole.ADMIN:
        return 'admin'
    if ticket.reporter_id == user.id:
        return 'reporter'
    if role == UserRole.INSTRUCTOR and (
        ticket.assigned_instructor_id == user.id
        or (ticket.assigned_instructor_id is None and ticket.category and ticket.category.incharge_instructor_id == user.id)
    ):
        return 'instructor'
    if role == UserRole.TECHNICIAN and ticket.assigned_technician_id == user.id:
        return 'technician'
    return None


def can_view_ticket(ticket, user):
    """Canonical object-level access check for tickets and their private attachments."""
    return get_ticket_viewer_role(ticket, user) is not None


def get_display_reporter(ticket, viewer):
    """
    Return (display_name, display_subtext, is_identity_visible) for ticket reporter.
    Only Admin and the reporter themselves see the reporter's real identity.
    """
    viewer_role = get_ticket_viewer_role(ticket, viewer)
    if viewer_role in ('admin', 'reporter') and ticket.reporter:
        name = ticket.reporter.get_full_name() or ticket.reporter.username
        email = ticket.reporter.email or 'No email'
        return name, email, True
    return 'Anonymous Reporter', 'Identity protected', False


def get_display_instructor(ticket, viewer):
    """
    Return (display_name, display_subtext, is_identity_visible) for assigned instructor.
    Reporter (client side) sees 'Unknown'; Admin and Instructors see identity.
    """
    if not ticket.assigned_instructor:
        return 'Unassigned', '', False
    viewer_role = get_ticket_viewer_role(ticket, viewer)
    if viewer_role in ('admin', 'instructor'):
        name = ticket.assigned_instructor.get_full_name() or ticket.assigned_instructor.username
        email = ticket.assigned_instructor.email or ''
        return name, email, True
    return 'Unknown', 'Category Incharge (Identity protected)', False


def get_display_technician(ticket, viewer):
    """
    Return (display_name, display_subtext, is_identity_visible) for assigned technician.
    Reporter (client side) sees 'Unknown'; Admin, Instructor, and Technician see identity.
    """
    if not ticket.assigned_technician:
        return 'Unassigned', '', False
    viewer_role = get_ticket_viewer_role(ticket, viewer)
    if viewer_role in ('admin', 'instructor', 'technician'):
        name = ticket.assigned_technician.get_full_name() or ticket.assigned_technician.username
        email = ticket.assigned_technician.email or ''
        return name, email, True
    return 'Unknown', 'Assigned Technician (Identity protected)', False


def get_display_actor(ticket, actor, viewer):
    """
    Return (display_name, badge_label, badge_class) for comments and history logs
    enforcing two-way anonymity between Reporter and Instructor/Technician.
    """
    viewer_role = get_ticket_viewer_role(ticket, viewer)
    if actor is None:
        return 'System', 'System', 'admin'

    actor_role = _user_role(actor)
    if actor.id == ticket.reporter_id:
        badge_label, badge_class = 'Reporter', 'reporter'
    elif actor.id == ticket.assigned_instructor_id or actor_role == UserRole.INSTRUCTOR:
        badge_label, badge_class = 'Incharge', 'instructor'
    elif actor.id == ticket.assigned_technician_id or actor_role == UserRole.TECHNICIAN:
        badge_label, badge_class = 'Technician', 'technician'
    elif actor_role == UserRole.ADMIN or getattr(actor, 'is_staff', False):
        badge_label, badge_class = 'Admin', 'admin'
    else:
        badge_label, badge_class = 'Staff', 'admin'

    if viewer_role == 'admin':
        name = actor.get_full_name() or actor.username
        return name, badge_label, badge_class

    if viewer and actor.id == viewer.id:
        return 'You', badge_label, badge_class

    if actor.id == ticket.reporter_id:
        return 'Anonymous Reporter', 'Reporter', 'reporter'

    if badge_class == 'instructor':
        return ('Unknown (Incharge)' if viewer_role == 'reporter' else 'Category Incharge'), 'Incharge', 'instructor'

    if badge_class == 'technician':
        # Fail-closed allowlist: only active admin/instructor/technician viewers see technician name
        if viewer_role in ('instructor', 'technician'):
            name = actor.get_full_name() or actor.username
            return name, 'Technician', 'technician'
        return 'Unknown (Technician)', 'Technician', 'technician'

    return 'Support Admin', 'Admin', 'admin'


IDENTITY_BEARING_HISTORY_FIELDS = {
    'Technician Allocation',
    'Technician',
    'Incharge (Instructor)',
    'Reporter',
}


def get_display_history_entry(ticket, history_item, viewer):
    """Mask sensitive usernames inside TicketHistory items for all non-admin viewers."""
    viewer_role = get_ticket_viewer_role(ticket, viewer)
    if history_item.field_name == 'Priority (Auto)' or history_item.changed_by is None:
        actor_name = 'System Auto-Priority' if history_item.field_name == 'Priority (Auto)' else 'System'
    else:
        actor_name, _, _ = get_display_actor(ticket, history_item.changed_by, viewer)

    old_val = history_item.old_value
    new_val = history_item.new_value

    if viewer_role != 'admin' and history_item.field_name in IDENTITY_BEARING_HISTORY_FIELDS:
        if history_item.field_name in ('Technician Allocation', 'Technician'):
            old_val = 'Unassigned' if old_val in ('', 'Unassigned', None) else 'Previous Technician'
            new_val = 'Assigned Technician' if new_val not in ('', 'Unassigned', None) else 'Unassigned'
        elif history_item.field_name == 'Incharge (Instructor)':
            old_val = 'Unassigned' if old_val in ('', 'Unassigned', None) else 'Previous Incharge'
            new_val = 'Category Incharge' if new_val not in ('', 'Unassigned', None) else 'Unassigned'
        elif history_item.field_name == 'Reporter':
            old_val = 'Anonymous Reporter'
            new_val = 'Anonymous Reporter'

    return {
        'actor_name': actor_name,
        'field_name': history_item.field_name,
        'old_value': old_val,
        'new_value': new_val,
        'changed_at': history_item.changed_at,
    }
