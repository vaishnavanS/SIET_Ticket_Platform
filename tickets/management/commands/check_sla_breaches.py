from django.core.management.base import BaseCommand
from django.db.models import ExpressionWrapper, F, DateTimeField
from django.utils import timezone
from tickets.models import Ticket, TicketStatus


class Command(BaseCommand):
    help = 'Atomically sweep active Open/In-Progress tickets and mark SLA response/resolution breaches.'

    def handle(self, *args, **options):
        now = timezone.now()
        active = Ticket.objects.filter(
            status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS],
            is_sla_breached=False,
        )

        # 1. Resolution SLA breaches
        res_breached = active.annotate(
            res_due=ExpressionWrapper(F('created_at') + F('sla_resolution_time'), output_field=DateTimeField())
        ).filter(res_due__lt=now).update(is_sla_breached=True, sla_breach_type='resolution')

        # 2. Response SLA breaches (still unassigned)
        resp_breached = active.filter(assigned_at__isnull=True).annotate(
            resp_due=ExpressionWrapper(F('created_at') + F('sla_response_time'), output_field=DateTimeField())
        ).filter(resp_due__lt=now).update(is_sla_breached=True, sla_breach_type='response')

        self.stdout.write(
            self.style.SUCCESS(
                f"SLA sweep complete: {res_breached} resolution breach(es), {resp_breached} response breach(es) marked."
            )
        )
