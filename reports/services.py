from datetime import datetime, time, timedelta

from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.template.loader import render_to_string
from django.utils import timezone

from accounts.models import SiteEmailSetting
from accounts.utils import get_site_base_url, process_email_queue, queue_email
from tickets.models import Ticket, TicketStatus
from .models import ReportDispatchLog, ReportRecipient


def _day_bounds(target_date):
    tz = timezone.get_current_timezone()
    start_dt = timezone.make_aware(datetime.combine(target_date, time.min), tz)
    end_dt = start_dt + timedelta(days=1)
    return start_dt, end_dt


def _build_plain_text_summary(analytics, site_name, portal_url):
    """Generate a clean, PII-free plain-text summary paired with the HTML executive report."""
    lines = [
        f"{site_name} - {analytics['period_title']}",
        f"Report Date: {analytics['report_date'].strftime('%A, %d %b %Y')}",
        f"Generated:   {analytics['generated_at'].strftime('%d %b %Y, %I:%M %p')}",
        "=" * 60,
        f"Total Tickets Raised:          {analytics['total_raised']}",
        f"Tickets Resolved:              {analytics['tickets_resolved']} ({analytics['tickets_closed_confirmed']} confirmed closed)",
        f"Tickets Need To Be Solved:     {analytics['tickets_need_to_be_solved']}",
        f"Awaiting User Confirmation:    {analytics['awaiting_user_confirmation']}",
        f"Unsolved Beyond 48 Hours:      {analytics['overdue_48h_count']}",
        "=" * 60,
    ]
    if analytics['overdue_48h_tickets']:
        lines.append("")
        lines.append("Unsolved Beyond 48 Hours (Escalation List):")
        for item in analytics['overdue_48h_tickets']:
            lines.append(
                f"  - #{item['ticket_number']} | {item['title']} | {item['category']} "
                f"({item['location']}) | {item['status']} | {item['hours_open']} hrs"
            )
        if analytics['overdue_48h_count'] > len(analytics['overdue_48h_tickets']):
            lines.append(
                f"  ... showing {len(analytics['overdue_48h_tickets'])} oldest of "
                f"{analytics['overdue_48h_count']} overdue tickets."
            )
    if analytics['category_breakdown']:
        lines.append("")
        lines.append(f"Issues Raised by Category ({analytics['report_date'].strftime('%d %b %Y')}):")
        for row in analytics['category_breakdown']:
            lines.append(f"  - {row['category__name'] or 'General'}: {row['total']}")
    lines.append("")
    lines.append(f"Admin Dashboard: {portal_url}")
    return "\n".join(lines)


def build_daily_analytics(period='morning', reference_date=None, shared_live=None):
    """
    Compute executive helpdesk analytics for scheduled daily emails using consolidated aggregates.
    - morning: covers the previous day (yesterday)
    - evening: covers the current day (today)
    Accepts optional `shared_live` dict so UI previews rendering both periods avoid duplicate backlog queries.
    """
    now = timezone.now()
    today = reference_date or timezone.localdate()
    period = (period or 'morning').strip().lower()
    if period not in ('morning', 'evening'):
        period = 'morning'

    report_date = (today - timedelta(days=1)) if period == 'morning' else today
    start_dt, end_dt = _day_bounds(report_date)
    cutoff_48h = now - timedelta(hours=48)

    agg_kwargs = {
        'total_raised': Count('id', filter=Q(created_at__gte=start_dt, created_at__lt=end_dt)),
        'resolved_in_period': Count(
            'id',
            filter=Q(
                status__in=[TicketStatus.RESOLVED, TicketStatus.CLOSED],
                resolved_at__gte=start_dt,
                resolved_at__lt=end_dt,
            ),
        ),
        'closed_in_period': Count(
            'id',
            filter=Q(status=TicketStatus.CLOSED) & (
                Q(closed_at__gte=start_dt, closed_at__lt=end_dt)
                | Q(closed_at__isnull=True, updated_at__gte=start_dt, updated_at__lt=end_dt)
            ),
        ),
    }

    if shared_live is None:
        agg_kwargs.update({
            'tickets_need_to_be_solved': Count('id', filter=Q(status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS])),
            'awaiting_user_confirmation': Count('id', filter=Q(status=TicketStatus.RESOLVED)),
            'overdue_48h_count': Count(
                'id',
                filter=Q(status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS], created_at__lte=cutoff_48h),
            ),
        })

    kpi = Ticket.objects.aggregate(**agg_kwargs)

    if shared_live is not None:
        tickets_need_to_be_solved = shared_live['tickets_need_to_be_solved']
        awaiting_user_confirmation = shared_live['awaiting_user_confirmation']
        overdue_48h_count = shared_live['overdue_48h_count']
        overdue_48h_list = shared_live['overdue_48h_tickets']
    else:
        tickets_need_to_be_solved = kpi['tickets_need_to_be_solved'] or 0
        awaiting_user_confirmation = kpi['awaiting_user_confirmation'] or 0
        overdue_48h_count = kpi['overdue_48h_count'] or 0

        overdue_48h_qs = (
            Ticket.objects.filter(
                status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS],
                created_at__lte=cutoff_48h,
            )
            .select_related('category')
            .only(
                'id',
                'ticket_number',
                'title',
                'location',
                'urgency',
                'status',
                'created_at',
                'assigned_technician_id',
                'category__name',
            )
            .order_by('created_at')[:25]
        )
        overdue_48h_list = []
        for t in overdue_48h_qs:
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

    category_breakdown = list(
        Ticket.objects.filter(created_at__gte=start_dt, created_at__lt=end_dt)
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
        'total_raised': kpi['total_raised'] or 0,
        'tickets_resolved': kpi['resolved_in_period'] or 0,
        'tickets_closed_confirmed': kpi['closed_in_period'] or 0,
        'tickets_need_to_be_solved': tickets_need_to_be_solved,
        'awaiting_user_confirmation': awaiting_user_confirmation,
        'overdue_48h_count': overdue_48h_count,
        'overdue_48h_tickets': overdue_48h_list,
        'category_breakdown': category_breakdown,
    }


def dispatch_daily_report(
    period='morning',
    reference_date=None,
    send_now=False,
    recipients_override=None,
    is_manual=False,
    force=False,
):
    """
    Queue (and optionally dispatch only those newly queued rows) the morning or evening executive report.
    Scheduled runs (`is_manual=False`) are strictly idempotent per `(period, report_date)` unless `force=True`.
    """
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
        return {'queued': 0, 'sent': 0, 'skipped': False, 'analytics': analytics}

    summary_payload = {
        'total_raised': analytics['total_raised'],
        'tickets_resolved': analytics['tickets_resolved'],
        'tickets_need_to_be_solved': analytics['tickets_need_to_be_solved'],
        'awaiting_user_confirmation': analytics['awaiting_user_confirmation'],
        'overdue_48h_count': analytics['overdue_48h_count'],
    }

    # Atomic idempotency claim for scheduled dispatches (prevents duplicate emails on overlapping cron runs)
    try:
        with transaction.atomic():
            if not is_manual and not force:
                if ReportDispatchLog.objects.filter(
                    period=analytics['period'],
                    report_date=analytics['report_date'],
                    is_manual=False,
                ).exists():
                    return {'queued': 0, 'sent': 0, 'skipped': True, 'analytics': analytics}

            log_is_manual = bool(is_manual or force)
            ReportDispatchLog.objects.create(
                period=analytics['period'],
                report_date=analytics['report_date'],
                recipients_count=len(recipients),
                is_manual=log_is_manual,
                summary_data=summary_payload,
            )
    except IntegrityError:
        return {'queued': 0, 'sent': 0, 'skipped': True, 'analytics': analytics}

    site_name = SiteEmailSetting.get_setting().site_name or 'SIET Helpdesk'
    base_url = get_site_base_url()
    date_label = analytics['report_date'].strftime('%d %b %Y')
    subject = f"[{site_name}] {analytics['period_title']} - {date_label}"
    portal_url = f"{base_url}/accounts/dashboard/admin/"

    email_context = {
        **analytics,
        'site_name': site_name,
        'portal_url': portal_url,
    }
    html_body = render_to_string('reports/daily_report_email.html', email_context)
    plain_body = _build_plain_text_summary(analytics, site_name, portal_url)

    queued_ids = []
    for rec in recipients:
        queued_obj = queue_email(
            recipient_email=rec.email,
            recipient_name=rec.name,
            subject=subject,
            body=plain_body,
            html_message=html_body,
            notification_type=f"daily_report_{analytics['period']}",
        )
        queued_ids.append(queued_obj.pk)

    sent_count = 0
    if send_now and queued_ids:
        # Only dispatch the emails created by this report (never drain unrelated campus mail synchronously)
        stats = process_email_queue(limit=len(queued_ids), email_ids=queued_ids)
        sent_count = stats.get('sent', 0)

    return {'queued': len(queued_ids), 'sent': sent_count, 'skipped': False, 'analytics': analytics}
