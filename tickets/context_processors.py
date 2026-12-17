from .models import TicketNotification, Ticket, TicketStatus


def ticket_notifications_processor(request):
    """Provides unread notifications and pending resolution confirmation counts globally with minimal columns."""
    if not request.user.is_authenticated:
        return {
            'unread_notifications_count': 0,
            'recent_notifications': [],
            'pending_resolutions_count': 0,
        }

    base_qs = TicketNotification.objects.filter(recipient=request.user)
    unread_count = base_qs.filter(is_read=False).count()
    recent_notifications = list(
        base_qs.select_related('ticket')
        .only(
            'id', 'title', 'message', 'notification_type', 'is_read', 'created_at',
            'ticket__id', 'ticket__ticket_number',
        )
        .order_by('-created_at')[:8]
    )

    pending_resolutions = Ticket.objects.filter(
        reporter=request.user,
        status=TicketStatus.RESOLVED,
    ).count()

    return {
        'unread_notifications_count': unread_count,
        'recent_notifications': recent_notifications,
        'pending_resolutions_count': pending_resolutions,
    }
