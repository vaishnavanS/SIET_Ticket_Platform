from datetime import timedelta
from accounts.utils import get_site_email_connection, get_site_base_url, queue_email
from django.db.models import Count
from django.utils import timezone
import logging

logger = logging.getLogger(__name__)


SLA_RESOLUTION_HOURS_BY_URGENCY = {
    'low': 48,
    'medium': 24,
    'high': 12,
    'critical': 4,
}


def evaluate_category_priority(category):
    """
    Automatically determine ticket priority for a category by comparing active
    unresolved reports in that category against all active campus reports.

    Uses distinct affected reporters so a single user cannot inflate priority:
      - <= 1 distinct active reporter  -> low
      - 2-3 distinct active reporters  -> medium
        (elevated to high when 3+ distinct reporters AND this category has the
         highest active volume with >= 50% of campus active tickets when total >= 5)
      - 4-7 distinct active reporters  -> high
      - >= 8 distinct active reporters -> critical
    """
    from .models import Ticket, TicketStatus, TicketUrgency

    if not category:
        return TicketUrgency.LOW, {
            'affected_people': 0,
            'category_active_tickets': 0,
            'total_active_tickets': 0,
            'share_pct': 0,
            'reason': 'No category assigned',
        }

    active_qs = Ticket.objects.filter(status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS])
    cat_qs = active_qs.filter(category=category)

    affected_people = cat_qs.values('reporter_id').distinct().count()
    cat_active_tickets = cat_qs.count()
    total_active_tickets = active_qs.count()
    share_pct = round((cat_active_tickets / total_active_tickets) * 100) if total_active_tickets else 0

    top_row = (
        active_qs.values('category_id')
        .annotate(cnt=Count('id'))
        .order_by('-cnt')
        .first()
    )
    is_top_category = bool(top_row and top_row['category_id'] == category.id)

    if affected_people >= 8:
        computed = TicketUrgency.CRITICAL
        reason = f"{affected_people} distinct users affected in {category.name} (major campus outage)"
    elif affected_people >= 4:
        computed = TicketUrgency.HIGH
        reason = f"{affected_people} distinct users affected in {category.name} (widespread issue)"
    elif affected_people >= 3 and is_top_category and total_active_tickets >= 5 and share_pct >= 50:
        computed = TicketUrgency.HIGH
        reason = f"{affected_people} distinct users affected ({share_pct}% of active campus issues)"
    elif affected_people >= 2:
        computed = TicketUrgency.MEDIUM
        reason = f"{affected_people} distinct users affected in {category.name}"
    else:
        computed = TicketUrgency.LOW
        reason = f"Single user report in {category.name}"

    return computed, {
        'affected_people': affected_people,
        'category_active_tickets': cat_active_tickets,
        'total_active_tickets': total_active_tickets,
        'share_pct': share_pct,
        'reason': reason,
    }


def recalculate_category_priority(category, trigger_ticket=None, actor=None):
    """
    Recalculate and synchronize auto-priority across all active (Open / In Progress)
    tickets in `category`, updating SLA resolution windows and logging priority changes.
    Returns `(computed_urgency, meta)`.
    """
    from .models import Ticket, TicketStatus, TicketHistory, TicketUrgency

    computed, meta = evaluate_category_priority(category)
    if not category:
        return computed, meta

    sla_duration = timedelta(hours=SLA_RESOLUTION_HOURS_BY_URGENCY.get(computed, 24))
    label_map = dict(TicketUrgency.choices)
    new_label = label_map.get(computed, str(computed).title())

    active_tickets = list(
        Ticket.objects.filter(
            category=category,
            status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS],
        )
    )
    now = timezone.now()
    for t in active_tickets:
        old_urgency = t.urgency
        old_sla = t.sla_resolution_time
        if old_urgency != computed or old_sla != sla_duration:
            t.urgency = computed
            t.sla_resolution_time = sla_duration
            Ticket.objects.filter(pk=t.pk).update(
                urgency=computed,
                sla_resolution_time=sla_duration,
                updated_at=now,
            )
            if trigger_ticket is None or t.pk != trigger_ticket.pk:
                if old_urgency != computed:
                    old_label = label_map.get(old_urgency, str(old_urgency).title())
                    history_actor = t.assigned_instructor or t.reporter or actor
                    if history_actor is not None:
                        TicketHistory.objects.create(
                            ticket=t,
                            changed_by=history_actor,
                            field_name='Priority (Auto)',
                            old_value=old_label,
                            new_value=f"{new_label} ({meta['reason']})",
                        )

    if trigger_ticket is not None:
        trigger_ticket.urgency = computed
        trigger_ticket.sla_resolution_time = sla_duration

    return computed, meta


def send_ticket_to_instructor_email(ticket, instructor=None):
    """
    Queue an anonymized notification email to the Category's Incharge Instructor
    when a new ticket is submitted and needs technician allocation.
    Reporter identity is strictly omitted for anonymity.
    """
    incharge = instructor or ticket.assigned_instructor or (ticket.category.incharge_instructor if ticket.category else None)
    if not incharge or not incharge.email:
        return False

    incharge_name = incharge.get_full_name() or incharge.username
    category_name = ticket.category.name if ticket.category else "General IT"
    priority_name = ticket.get_urgency_display()
    location_text = ticket.location or "Not specified"

    base_url = get_site_base_url()
    ticket_url = f"{base_url}/tickets/{ticket.pk}/"
    _, _, site_name = get_site_email_connection()

    subject = f"[{site_name}] Action Required: New {category_name} Issue #{ticket.ticket_number}"
    body = f"""Hello {incharge_name},

A new {category_name} issue has been handed over to you as Category Incharge on {site_name} and requires technician allocation:

============================================================
Ticket ID:    #{ticket.ticket_number}
Title:        {ticket.title}
Category:     {category_name}
Location:     {location_text}
Priority:     {priority_name}
Reported By:  Anonymous Reporter (Identity Protected)
Created At:   {ticket.created_at.strftime('%B %d, %Y at %I:%M %p') if ticket.created_at else 'Just now'}
============================================================

Problem Description:
{ticket.description}

Allocate a Technician & View Ticket:
{ticket_url}

Please log in to your Instructor Workspace to review the issue and allocate an appropriate technician.

Regards,
{site_name} Automated Notification System
"""

    try:
        queue_email(
            recipient_email=incharge.email,
            recipient_name=incharge_name,
            subject=subject,
            body=body,
            ticket=ticket,
            notification_type='ticket_handover',
        )
        return True
    except Exception as e:
        logger.error(f"Failed to queue instructor handover email to {incharge.email}: {e}")
        return False


def send_ticket_assigned_email(ticket, technician=None):
    """
    Queue an anonymized notification email to the technician allocated to a ticket.
    Reporter identity is strictly omitted for anonymity.
    """
    tech = technician or ticket.assigned_technician
    if not tech or not tech.email:
        return False

    tech_name = tech.get_full_name() or tech.username
    category_name = ticket.category.name if ticket.category else "General IT"
    priority_name = ticket.get_urgency_display()
    location_text = ticket.location or "Not specified"

    base_url = get_site_base_url()
    ticket_url = f"{base_url}/tickets/{ticket.pk}/"

    _, _, site_name = get_site_email_connection()

    subject = f"[{site_name}] New Ticket Allocated: #{ticket.ticket_number} - {ticket.title}"
    body = f"""Hello {tech_name},

A support ticket has been allocated to you on {site_name}:

============================================================
Ticket ID:    #{ticket.ticket_number}
Title:        {ticket.title}
Category:     {category_name}
Location:     {location_text}
Priority:     {priority_name}
Reported By:  Anonymous Reporter (Identity Protected)
Created At:   {ticket.created_at.strftime('%B %d, %Y at %I:%M %p') if ticket.created_at else 'Just now'}
============================================================

Problem Description:
{ticket.description}

Direct Link to Ticket:
{ticket_url}

Please log in to your Technician Dashboard to review and resolve this request. You can communicate anonymously with the reporter in the ticket thread.

Regards,
{site_name} Automated Notification System
"""

    try:
        queue_email(
            recipient_email=tech.email,
            recipient_name=tech_name,
            subject=subject,
            body=body,
            ticket=ticket,
            notification_type='ticket_assigned',
        )
        return True
    except Exception as e:
        logger.error(f"Failed to queue ticket assigned email to {tech.email}: {e}")
        return False


def send_ticket_resolved_email(ticket, resolution_notes=None):
    """
    Queue an email notification to the ticket reporter when the technician marks it resolved.
    Technician/Instructor identity is strictly omitted for two-way anonymity.
    """
    if not ticket.reporter or not ticket.reporter.email:
        return False

    reporter_name = ticket.reporter.get_full_name() or ticket.reporter.username
    category_name = ticket.category.name if ticket.category else "General"

    notes_text = resolution_notes
    if not notes_text:
        latest_comment = ticket.comments.order_by('-created_at').first()
        notes_text = latest_comment.content if latest_comment else "Issue resolved and submitted for your verification."

    base_url = get_site_base_url()
    ticket_url = f"{base_url}/tickets/{ticket.pk}/"

    _, _, site_name = get_site_email_connection()

    subject = f"[{site_name}] Ticket #{ticket.ticket_number} Ready for Your Verification"
    body = f"""Hello {reporter_name},

Your support request #{ticket.ticket_number} ("{ticket.title}") has been marked as RESOLVED by the assigned technician and is awaiting your verification:

============================================================
Ticket ID:    #{ticket.ticket_number}
Title:        {ticket.title}
Category:     {category_name}
Resolved By:  Assigned Technician (Identity Protected)
Status:       Resolved (Pending Your Verification)
============================================================

Technician Resolution Notes:
{notes_text}

Review Ticket & Confirm Closure or Reopen:
{ticket_url}

Next Steps:
- Only you can close this ticket. If the issue is fixed, please click the link above and select "Confirm & Close Ticket".
- If the issue is NOT yet resolved, click "Issue Not Resolved / Reopen" to alert both the Incharge and Technician.

Best regards,
{site_name} Automated Notification System
"""

    try:
        queue_email(
            recipient_email=ticket.reporter.email,
            recipient_name=reporter_name,
            subject=subject,
            body=body,
            ticket=ticket,
            notification_type='ticket_resolved',
        )
        return True
    except Exception as e:
        logger.error(f"Failed to queue ticket resolved email to {ticket.reporter.email}: {e}")
        return False


def send_ticket_reopened_email(ticket, reopen_reason=None):
    """
    Queue email notifications to BOTH the Category Incharge (Instructor) and the
    Assigned Technician when the reporter reopens a ticket after resolution.
    Reporter identity is strictly omitted for anonymity.
    """
    incharge = ticket.assigned_instructor or (ticket.category.incharge_instructor if ticket.category else None)
    tech = ticket.assigned_technician
    recipients = []
    seen_emails = set()

    for user_obj, role_label in ((incharge, 'Incharge'), (tech, 'Technician')):
        if user_obj and user_obj.email:
            email_lower = user_obj.email.strip().lower()
            if email_lower and email_lower not in seen_emails:
                seen_emails.add(email_lower)
                recipients.append((user_obj, role_label))

    if not recipients:
        return False

    category_name = ticket.category.name if ticket.category else "General"
    location_text = ticket.location or "Not specified"
    reason_text = (reopen_reason or '').strip() or "Reporter indicated the issue is not yet solved."
    base_url = get_site_base_url()
    ticket_url = f"{base_url}/tickets/{ticket.pk}/"
    _, _, site_name = get_site_email_connection()

    dispatched = False
    for user_obj, role_label in recipients:
        recipient_name = user_obj.get_full_name() or user_obj.username
        subject = f"[{site_name}] Ticket #{ticket.ticket_number} Reopened by Reporter"
        body = f"""Hello {recipient_name},

A previously resolved ticket has been REOPENED by the reporter on {site_name} because the issue is still not solved:

============================================================
Ticket ID:    #{ticket.ticket_number}
Title:        {ticket.title}
Category:     {category_name}
Location:     {location_text}
Your Role:    {role_label}
Reopened By:  Anonymous Reporter (Identity Protected)
Status:       In Progress (Reopened)
============================================================

Reporter Feedback:
{reason_text}

Open Ticket & Respond:
{ticket_url}

Please review the feedback and take further action to resolve the issue.

Regards,
{site_name} Automated Notification System
"""
        try:
            queue_email(
                recipient_email=user_obj.email,
                recipient_name=recipient_name,
                subject=subject,
                body=body,
                ticket=ticket,
                notification_type='ticket_reopened',
            )
            dispatched = True
        except Exception as e:
            logger.error(f"Failed to queue reopen email to {user_obj.email}: {e}")

    return dispatched
