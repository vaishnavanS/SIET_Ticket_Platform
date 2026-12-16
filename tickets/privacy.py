from accounts.models import UserRole


def _user_role(user):
    if not user or not getattr(user, 'is_authenticated', False):
        return None
    if user.is_staff:
        return UserRole.ADMIN
    profile = getattr(user, 'profile', None)
    return profile.role if profile else UserRole.NORMAL_USER


def get_ticket_viewer_role(ticket, user):
    """Determine viewer's effective role for privacy masking on a specific ticket."""
    role = _user_role(user)
    if role == UserRole.ADMIN:
        return 'admin'
    if ticket.reporter_id == user.id:
        return 'reporter'
    if ticket.assigned_instructor_id == user.id or role == UserRole.INSTRUCTOR:
        return 'instructor'
    if ticket.assigned_technician_id == user.id or role == UserRole.TECHNICIAN:
        return 'technician'
    return None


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
    actor_role = _user_role(actor)
    if actor and actor.id == ticket.reporter_id:
        badge_label, badge_class = 'Reporter', 'reporter'
    elif actor and (actor.id == ticket.assigned_instructor_id or actor_role == UserRole.INSTRUCTOR):
        badge_label, badge_class = 'Incharge', 'instructor'
    elif actor and (actor.id == ticket.assigned_technician_id or actor_role == UserRole.TECHNICIAN):
        badge_label, badge_class = 'Technician', 'technician'
    elif actor_role == UserRole.ADMIN:
        badge_label, badge_class = 'Admin', 'admin'
    else:
        badge_label, badge_class = 'Staff', 'admin'

    if viewer_role == 'admin':
        name = (actor.get_full_name() or actor.username) if actor else 'System'
        return name, badge_label, badge_class

    if actor and viewer and actor.id == viewer.id:
        return 'You', badge_label, badge_class

    if actor and actor.id == ticket.reporter_id:
        return 'Anonymous Reporter', 'Reporter', 'reporter'

    if badge_class == 'instructor':
        return ('Unknown (Incharge)' if viewer_role == 'reporter' else 'Category Incharge'), 'Incharge', 'instructor'

    if badge_class == 'technician':
        if viewer_role == 'reporter':
            return 'Unknown (Technician)', 'Technician', 'technician'
        name = (actor.get_full_name() or actor.username) if actor else 'Technician'
        return name, 'Technician', 'technician'

    return 'Support Admin', 'Admin', 'admin'


def get_display_history_entry(ticket, history_item, viewer):
    """Mask sensitive usernames inside TicketHistory items for non-admin viewers."""
    viewer_role = get_ticket_viewer_role(ticket, viewer)
    if history_item.field_name == 'Priority (Auto)':
        actor_name = 'System Auto-Priority'
    else:
        actor_name, _, _ = get_display_actor(ticket, history_item.changed_by, viewer)
    old_val = history_item.old_value
    new_val = history_item.new_value

    if viewer_role != 'admin' and history_item.field_name == 'Technician Allocation':
        old_val = 'Unassigned' if old_val in ('', 'Unassigned', None) else 'Previous Technician'
        new_val = 'Assigned Technician' if new_val not in ('', 'Unassigned', None) else 'Unassigned'

    return {
        'changed_at': history_item.changed_at,
        'actor_name': actor_name,
        'field_name': history_item.field_name,
        'old_value': old_val,
        'new_value': new_val,
    }
