from datetime import timedelta
from django.test import TestCase, override_settings
from django.core import mail
from django.core.management import call_command
from django.contrib.auth.models import User
from django.utils import timezone
from accounts.models import UserRole
from tickets.models import Category, Ticket, TicketStatus
from .models import ReportRecipient, ReportDispatchLog
from .services import build_daily_analytics, dispatch_daily_report


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class DailyExecutiveReportTests(TestCase):
    def setUp(self):
        mail.outbox = []
        self.reporter = User.objects.create_user(
            username='rep_user', email='rep@srishakthi.ac.in', password='Password123!'
        )
        self.cat = Category.objects.create(name='Network Issue')
        self.recipient = ReportRecipient.objects.create(
            name='Chairman SIET',
            designation='Chairman',
            email='chairman@siet.ac.in',
            receive_morning=True,
            receive_evening=True,
            is_active=True,
        )

    def test_morning_and_evening_analytics_and_48h_overdue(self):
        now = timezone.now()
        yesterday = now - timedelta(days=1)
        old_60h = now - timedelta(hours=60)

        # 1. Ticket raised today, open
        t_today_open = Ticket.objects.create(
            title='WiFi down Block B', description='No signal', category=self.cat,
            location='Academic Block', reporter=self.reporter, status=TicketStatus.OPEN,
        )
        # 2. Ticket raised yesterday, resolved awaiting confirmation
        t_yest_resolved = Ticket.objects.create(
            title='Projector glitch', description='HDMI issue', category=self.cat,
            location='Tech Park', reporter=self.reporter, status=TicketStatus.RESOLVED,
        )
        Ticket.objects.filter(pk=t_yest_resolved.pk).update(created_at=yesterday, resolved_at=yesterday)

        # 3. Ticket open for > 48 hours
        t_old = Ticket.objects.create(
            title='Core switch failure', description='Still down', category=self.cat,
            location='Server Room', reporter=self.reporter, status=TicketStatus.IN_PROGRESS,
        )
        Ticket.objects.filter(pk=t_old.pk).update(created_at=old_60h)

        morning = build_daily_analytics(period='morning')
        self.assertEqual(morning['total_raised'], 1)
        self.assertEqual(morning['tickets_resolved'], 1)
        self.assertEqual(morning['tickets_need_to_be_solved'], 2)
        self.assertEqual(morning['awaiting_user_confirmation'], 1)
        self.assertEqual(morning['overdue_48h_count'], 1)
        self.assertEqual(morning['overdue_48h_tickets'][0]['ticket_number'], t_old.ticket_number)

        evening = build_daily_analytics(period='evening')
        self.assertEqual(evening['total_raised'], 1)
        self.assertEqual(evening['overdue_48h_count'], 1)

        # Dispatch morning email
        res = dispatch_daily_report(period='morning')
        self.assertEqual(res['queued'], 1)
        self.assertEqual(ReportDispatchLog.objects.count(), 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['chairman@siet.ac.in'])
        self.assertIn('Unsolved Beyond 48 Hours', mail.outbox[0].body)
        self.assertIn(f"#{t_old.ticket_number}", mail.outbox[0].body)

        # Management command works for evening
        call_command('send_daily_report', '--period', 'evening')
        self.assertEqual(ReportDispatchLog.objects.count(), 2)
        self.assertEqual(len(mail.outbox), 2)

        # Plain-text body AND HTML alternative both present; reporter PII absent
        self.assertEqual(len(mail.outbox[0].alternatives), 1)
        self.assertEqual(mail.outbox[0].alternatives[0][1], 'text/html')
        self.assertNotIn('rep@srishakthi.ac.in', mail.outbox[0].body)
        self.assertNotIn('rep_user', mail.outbox[0].body)

    def test_scheduled_report_dispatch_is_idempotent_unless_forced(self):
        mail.outbox = []
        first = dispatch_daily_report(period='morning')
        self.assertEqual(first['queued'], 1)
        self.assertFalse(first['skipped'])

        # Second scheduled run on the same day must be skipped (cron retry safety)
        second = dispatch_daily_report(period='morning')
        self.assertEqual(second['queued'], 0)
        self.assertTrue(second['skipped'])
        self.assertEqual(len(mail.outbox), 1)

        # Explicit --force override dispatches cleanly
        forced = dispatch_daily_report(period='morning', force=True)
        self.assertEqual(forced['queued'], 1)
        self.assertFalse(forced['skipped'])
        self.assertEqual(len(mail.outbox), 2)

    def test_admin_report_recipients_validation_and_cooldown(self):
        from django.core.cache import cache
        from django.test import Client
        from django.urls import reverse

        cache.clear()
        client = Client()
        admin = User.objects.create_superuser('rep_admin', 'rep.admin@siet.ac.in', 'AdminPass123!')
        admin.profile.role = UserRole.ADMIN
        admin.profile.save()
        client.login(username='rep_admin', password='AdminPass123!')

        # Invalid email rejected
        client.post(reverse('reports:recipients'), {
            'action': 'add',
            'name': 'Bad Email',
            'email': 'not-an-email',
            'receive_morning': 'on',
        })
        self.assertFalse(ReportRecipient.objects.filter(name='Bad Email').exists())

        # Manual dispatch queues once; immediate second click is throttled by 60s cooldown
        mail.outbox = []
        res1 = client.post(reverse('reports:recipients'), {'action': 'dispatch_morning'})
        self.assertEqual(res1.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)

        res2 = client.post(reverse('reports:recipients'), {'action': 'dispatch_morning'})
        self.assertEqual(res2.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)

