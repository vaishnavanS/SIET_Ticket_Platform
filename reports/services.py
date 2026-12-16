from datetime import datetime, time, timedelta
from django.db.models import Count
from django.template.loader import render_to_string
from django.utils import timezone
from accounts.utils import get_site_base_url, get_site_email_connection, queue_email, process_email_queue
from tickets.models import Ticket, TicketStatus
from .models import ReportRecipient, ReportDispatchLog


def _day_bounds(target_date):
    tz = timezone.get_current_timezone()
    start_dt = timezone.make_aware(datetime.combine(target_date, time.min), tz)
    end_dt = start_dt + timedelta(days=1)
    return start_dt, end_dt


def build_daily_analytics(period='morning', reference_date=None):
    """
    Compute executive helpdesk analytics for Chairman / management emails.
    - morning: covers the previous day (yesterday)
    - evening: covers the current day (today)
    Also includes live backlog counts and tickets unsolved for more than 48 hours.
    """
    now = timezone.now()
    today = reference_date or timezone.localdate()
    period = (period or 'morning').strip().lower()
    if period not in ('morning', 'evening'):
        period = 'morning'

    report_date = (today - timedelta(days=1)) if period == 'morning' else today
    start_dt, end_dt = _day_bounds(report_date)

    period_tickets = Ticket.objects.filter(created_at__gte=start_dt, created_at__lt=end_dt)

    # Core required KPIs
    total_raised = period_tickets.count()
    resolved_in_period = Ticket.objects.filter(
        status__in=[TicketStatus.RESOLVED, TicketStatus.CLOSED],
        resolved_at__gte=start_dt,
        resolved_at__lt=end_dt,
    ).count()
    closed_in_period = Ticket.objects.filter(
        status=TicketStatus.CLOSED,
        updated_at__gte=start_dt,
        updated_at__lt=end_dt,
    ).count()

    # Live campus operational backlog
    need_to_be_solved_qs = Ticket.objects.filter(status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS])
    tickets_need_to_be_solved = need_to_be_solved_qs.count()
    awaiting_user_confirmation = Ticket.objects.filter(status=TicketStatus.RESOLVED).count()
    total_closed_all_time = Ticket.objects.filter(status=TicketStatus.CLOSED).count()

    # Tickets remaining unsolved for more than 48 hours
    cutoff_48h = now - timedelta(hours=48)
    overdue_48h_qs = (
        need_to_be_solved_qs
        .filter(created_at__lte=cutoff_48h)
        .select_related('category', 'assigned_instructor', 'assigned_technician')
        .order_by('created_at')
    )
    overdue_48h_count = overdue_48h_qs.count()
    overdue_48h_list = []
    for t in overdue_48h_qs[:25]:
        hours_open = int((now - t.created_at).total_seconds() // 3600)
        overdue_48h_list.append({
            'id': t.pk,
            'ticket_number': t.ticket_number,
            'title': t.title,
            'category': t.category.name if t.category else 'General',
            'location': t.location or '-',
            'urgency': t.get_urgency_display(),
            'status': t.get_status_display(),
            'hours_open': hours_open,
            'days_open': round(hours_open / 24.0, 1),
            'has_technician': bool(t.assigned_technician_id),
        })

    # Category summary for the report date
    category_breakdown = list(
        period_tickets
        .values('category__name')
        .annotate(total=Count('id'))
        .order_by('-total')[:10]
    )

    period_title = 'Morning Report (Previous Day Summary)' if period == 'morning' else 'Evening Report (Current Day Summary)'

    return {
        'period': period,
        'period_title': period_title,
        'report_date': report_date,
        'generated_at': timezone.localtime(now),
        'total_raised': total_raised,
        'tickets_resolved': resolved_in_period,
        'tickets_closed_confirmed': closed_in_period,
        'tickets_need_to_be_solved': tickets_need_to_be_solved,
        'awaiting_user_confirmation': awaiting_user_confirmation,
        'overdue_48h_count': overdue_48h_count,
        'overdue_48h_tickets': overdue_48h_list,
        'category_breakdown': category_breakdown,
        'total_closed_all_time': total_closed_all_time,
    }


def dispatch_daily_report(period='morning', reference_date=None, send_now=False, recipients_override=None):
    """Queue (and optionally dispatch immediately) the morning or evening executive report."""
    analytics = build_daily_analytics(period=period, reference_date=reference_date)
    if recipients_override is not None:
        recipients = list(recipients_override)
    else:
        qs = ReportRecipient.objects.filter(is_active=True)
        if analytics['period'] == 'morning':
            qs = qs.filter(receive_morning=True)
        else:
            qs = qs.filter(receive_evening=True)
        recipients = list(qs)

    if not recipients:
        return {'queued': 0, 'sent': 0, 'analytics': analytics}

    _, _, site_name = get_site_email_connection()
    base_url = get_site_base_url()
    date_label = analytics['report_date'].strftime('%d %b %Y')
    subject = f"[{site_name}] {analytics['period_title']} - {date_label}"

    email_context = {
        **analytics,
        'site_name': site_name,
        'portal_url': f"{base_url}/accounts/dashboard/admin/",
    }
    html_body = render_to_string('reports/daily_report_email.html', email_context)

    queued_count = 0
    for rec in recipients:
        queue_email(
            recipient_email=rec.email,
            recipient_name=rec.name,
            subject=subject,
            body=html_body,
            html_message=html_body,
            notification_type=f"daily_report_{analytics['period']}",
        )
        queued_count += 1

    ReportDispatchLog.objects.create(
        period=analytics['period'],
        report_date=analytics['report_date'],
        recipients_count=queued_count,
        summary_data={
            'total_raised': analytics['total_raised'],
            'tickets_resolved': analytics['tickets_resolved'],
            'tickets_need_to_be_solved': analytics['tickets_need_to_be_solved'],
            'awaiting_user_confirmation': analytics['awaiting_user_confirmation'],
            'overdue_48h_count': analytics['overdue_48h_count'],
        },
    )

    sent_count = 0
    if send_now:
        stats = process_email_queue(limit=max(50, queued_count + 10))
        sent_count = stats.get('sent', 0)

    return {'queued': queued_count, 'sent': sent_count, 'analytics': analytics}
