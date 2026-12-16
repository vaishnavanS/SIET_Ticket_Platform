from datetime import date as date_cls
from django.core.management.base import BaseCommand, CommandError
from reports.services import dispatch_daily_report


class Command(BaseCommand):
    help = 'Generate and queue/send Morning (previous day) or Evening (current day) executive ticket analytics reports.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--period',
            choices=['morning', 'evening'],
            default='morning',
            help='morning = previous day report, evening = current day report',
        )
        parser.add_argument(
            '--date',
            dest='reference_date',
            default=None,
            help='Optional reference date (YYYY-MM-DD). Defaults to today.',
        )
        parser.add_argument(
            '--send-now',
            action='store_true',
            help='Immediately process the outgoing email queue after queueing.',
        )

    def handle(self, *args, **options):
        period = options['period']
        ref_date = None
        if options['reference_date']:
            try:
                ref_date = date_cls.fromisoformat(options['reference_date'])
            except ValueError as exc:
                raise CommandError(f"Invalid --date format (expected YYYY-MM-DD): {exc}")

        result = dispatch_daily_report(period=period, reference_date=ref_date, send_now=options['send_now'])
        a = result['analytics']
        self.stdout.write(
            self.style.SUCCESS(
                f"{a['period_title']} ({a['report_date']}): queued={result['queued']}, sent={result['sent']} | "
                f"Raised={a['total_raised']}, Resolved={a['tickets_resolved']}, "
                f"NeedToSolve={a['tickets_need_to_be_solved']}, "
                f"AwaitingConfirm={a['awaiting_user_confirmation']}, Over48h={a['overdue_48h_count']}"
            )
        )
