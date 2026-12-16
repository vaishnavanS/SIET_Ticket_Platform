from django.test import TestCase, Client
from django.contrib.auth.models import User
from django.urls import reverse
from django.core import mail
from accounts.models import UserRole, TechnicianGroup

class AdminUserFilterTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin = User.objects.create_superuser(
            username='admin_boss',
            email='admin@siet.edu.in',
            password='Password123!'
        )
        self.admin.profile.role = UserRole.ADMIN
        self.admin.profile.save()

        self.tech1 = User.objects.create_user(
            username='tech_network',
            email='tech.net@siet.edu.in',
            password='Password123!'
        )
        self.tech1.profile.role = UserRole.TECHNICIAN
        self.tech1.profile.save()

        self.tech2 = User.objects.create_user(
            username='tech_hardware',
            email='tech.hw@siet.edu.in',
            password='Password123!'
        )
        self.tech2.profile.role = UserRole.TECHNICIAN
        self.tech2.profile.save()

        self.student = User.objects.create_user(
            username='student_rahul',
            email='rahul@siet.edu.in',
            password='Password123!'
        )
        self.student.profile.role = UserRole.NORMAL_USER
        self.student.profile.save()

        self.suspended_user = User.objects.create_user(
            username='suspended_bad',
            email='bad@siet.edu.in',
            password='Password123!'
        )
        self.suspended_user.profile.role = UserRole.NORMAL_USER
        self.suspended_user.profile.is_suspended = True
        self.suspended_user.profile.save()

        self.group = TechnicianGroup.objects.create(name='Network Team')
        self.group.technicians.add(self.tech1)

    def test_admin_users_view_permission(self):
        res = self.client.get(reverse('accounts:admin_users'))
        self.assertEqual(res.status_code, 302)

        self.client.login(username='student_rahul', password='Password123!')
        res2 = self.client.get(reverse('accounts:admin_users'))
        self.assertEqual(res2.status_code, 302)

        self.client.login(username='admin_boss', password='Password123!')
        res3 = self.client.get(reverse('accounts:admin_users'))
        self.assertEqual(res3.status_code, 200)

    def test_filter_by_technician_role(self):
        self.client.login(username='admin_boss', password='Password123!')
        res = self.client.get(reverse('accounts:admin_users') + '?role=technician')
        self.assertEqual(res.status_code, 200)
        usernames = [u.username for u in res.context['users']]
        self.assertIn('tech_network', usernames)
        self.assertIn('tech_hardware', usernames)
        self.assertNotIn('student_rahul', usernames)
        self.assertNotIn('admin_boss', usernames)

    def test_filter_by_normal_user_role(self):
        self.client.login(username='admin_boss', password='Password123!')
        res = self.client.get(reverse('accounts:admin_users') + '?role=normal_user')
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'student_rahul')
        self.assertNotContains(res, 'tech_network')
        self.assertNotContains(res, 'tech_hardware')

    def test_filter_by_status_suspended(self):
        self.client.login(username='admin_boss', password='Password123!')
        res = self.client.get(reverse('accounts:admin_users') + '?status=suspended')
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'suspended_bad')
        self.assertNotContains(res, 'student_rahul')
        self.assertNotContains(res, 'tech_network')

    def test_search_query_by_username_or_email(self):
        self.client.login(username='admin_boss', password='Password123!')
        res = self.client.get(reverse('accounts:admin_users') + '?q=rahul')
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'student_rahul')
        self.assertNotContains(res, 'tech_network')

        res_email = self.client.get(reverse('accounts:admin_users') + '?q=tech.hw')
        self.assertEqual(res_email.status_code, 200)
        self.assertContains(res_email, 'tech_hardware')
        self.assertNotContains(res_email, 'tech_network')


class PasswordResetTests(TestCase):
    def setUp(self):
        self.client = Client()
        
        # Valid user with verified email
        self.valid_user = User.objects.create_user(
            username='user_verified',
            email='verified@siet.edu.in',
            password='OldPassword123!'
        )
        self.valid_user.profile.is_email_verified = True
        self.valid_user.profile.save()

        # User with unverified email
        self.unverified_user = User.objects.create_user(
            username='user_unverified',
            email='unverified@siet.edu.in',
            password='OldPassword123!'
        )
        self.unverified_user.profile.is_email_verified = False
        self.unverified_user.profile.save()

        # User with no email
        self.no_email_user = User.objects.create_user(
            username='user_no_email',
            email='',
            password='OldPassword123!'
        )
        self.no_email_user.profile.is_email_verified = False
        self.no_email_user.profile.save()

        # Suspended user
        self.suspended_user = User.objects.create_user(
            username='user_suspended',
            email='suspended@siet.edu.in',
            password='OldPassword123!'
        )
        self.suspended_user.profile.is_suspended = True
        self.suspended_user.profile.save()

    def test_reset_empty_input(self):
        res = self.client.post(reverse('accounts:password_reset'), {'identity': ''})
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Please enter your username or registered email address")

    def test_reset_non_existent_account(self):
        mail.outbox = []
        res = self.client.post(reverse('accounts:password_reset'), {'identity': 'unknown_person'}, follow=True)
        self.assertEqual(res.status_code, 200)
        self.assertTemplateUsed(res, 'accounts/password_reset.html')
        self.assertContains(res, "contact the Network Team to get this resolved")
        self.assertEqual(len(mail.outbox), 0)

    def test_reset_suspended_account(self):
        mail.outbox = []
        res = self.client.post(reverse('accounts:password_reset'), {'identity': 'user_suspended'}, follow=True)
        self.assertEqual(res.status_code, 200)
        self.assertTemplateUsed(res, 'accounts/password_reset.html')
        self.assertContains(res, "contact the Network Team to get this resolved")
        self.assertEqual(len(mail.outbox), 0)

    def test_reset_no_email_account(self):
        mail.outbox = []
        res = self.client.post(reverse('accounts:password_reset'), {'identity': 'user_no_email'}, follow=True)
        self.assertEqual(res.status_code, 200)
        self.assertTemplateUsed(res, 'accounts/password_reset.html')
        self.assertContains(res, "contact the Network Team to get this resolved")
        self.assertEqual(len(mail.outbox), 0)

    def test_reset_unverified_email_account(self):
        mail.outbox = []
        res = self.client.post(reverse('accounts:password_reset'), {'identity': 'user_unverified'}, follow=True)
        self.assertEqual(res.status_code, 200)
        self.assertTemplateUsed(res, 'accounts/password_reset.html')
        self.assertContains(res, "contact the Network Team to get this resolved")
        self.assertEqual(len(mail.outbox), 0)

    def test_reset_valid_username_success(self):
        mail.outbox = []
        res = self.client.post(reverse('accounts:password_reset'), {'identity': 'user_verified'}, follow=True)
        self.assertEqual(res.status_code, 200)
        self.assertTemplateUsed(res, 'accounts/password_reset_done.html')
        self.assertContains(res, "ve****ed@siet.edu.in")
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Password Reset Request', mail.outbox[0].subject)
        self.assertIn('user_verified', mail.outbox[0].body)
        self.assertEqual(mail.outbox[0].to, ['verified@siet.edu.in'])

    def test_reset_valid_email_success(self):
        mail.outbox = []
        res = self.client.post(reverse('accounts:password_reset'), {'identity': 'verified@siet.edu.in'}, follow=True)
        self.assertEqual(res.status_code, 200)
        self.assertTemplateUsed(res, 'accounts/password_reset_done.html')
        self.assertContains(res, "ve****ed@siet.edu.in")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['verified@siet.edu.in'])

    def test_password_reset_confirm_redirects_to_login(self):
        from django.utils.http import urlsafe_base64_encode
        from django.utils.encoding import force_bytes
        from django.contrib.auth.tokens import default_token_generator
        
        uid = urlsafe_base64_encode(force_bytes(self.valid_user.pk))
        token = default_token_generator.make_token(self.valid_user)
        
        confirm_url = reverse('accounts:password_reset_confirm', kwargs={'uidb64': uid, 'token': token})
        
        # GET confirm page
        get_res = self.client.get(confirm_url, follow=True)
        self.assertEqual(get_res.status_code, 200)
        self.assertContains(get_res, "Set New Password")
        
        # POST valid new password to the active URL
        post_url = get_res.request['PATH_INFO']
        post_res = self.client.post(post_url, {
            'new_password1': 'BrandNewPass123!',
            'new_password2': 'BrandNewPass123!'
        }, follow=True)
        
        # Should redirect directly to login page
        self.assertEqual(post_res.status_code, 200)
        self.assertTemplateUsed(post_res, 'accounts/login.html')
        self.assertContains(post_res, "Your password has been successfully reset")
        
        # Verify user can log in with new password
        login_success = self.client.login(username='user_verified', password='BrandNewPass123!')
        self.assertTrue(login_success)


class AdminUserActionTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin = User.objects.create_superuser(
            username='admin_test',
            email='admin@siet.edu.in',
            password='Password123!'
        )
        self.admin.profile.role = UserRole.ADMIN
        self.admin.profile.save()

        self.clean_user = User.objects.create_user(
            username='clean_user',
            email='clean@siet.edu.in',
            password='Password123!'
        )

        self.protected_user = User.objects.create_user(
            username='protected_user',
            email='protected@siet.edu.in',
            password='Password123!'
        )

        from tickets.models import Category, Ticket, TicketComment, TicketHistory
        self.category = Category.objects.create(name='Hardware Test')
        self.ticket = Ticket.objects.create(
            title='Test Ticket',
            description='Test Desc',
            category=self.category,
            location='Lab 1',
            reporter=self.protected_user
        )
        self.comment = TicketComment.objects.create(
            ticket=self.ticket,
            author=self.protected_user,
            content='User comment'
        )
        self.history = TicketHistory.objects.create(
            ticket=self.ticket,
            changed_by=self.protected_user,
            field_name='status',
            old_value='Open',
            new_value='In Progress'
        )

    def test_delete_user_without_tickets_deletes_permanently(self):
        self.client.login(username='admin_test', password='Password123!')
        url = reverse('accounts:admin_user_action', kwargs={'user_id': self.clean_user.id, 'action': 'delete'})
        res = self.client.post(url, {'delete_mode': 'archive'}, follow=True)
        self.assertEqual(res.status_code, 200)
        self.assertFalse(User.objects.filter(id=self.clean_user.id).exists())
        self.assertContains(res, "was permanently deleted")

    def test_delete_user_with_tickets_archive_mode(self):
        self.client.login(username='admin_test', password='Password123!')
        url = reverse('accounts:admin_user_action', kwargs={'user_id': self.protected_user.id, 'action': 'delete'})
        res = self.client.post(url, {'delete_mode': 'archive'}, follow=True)
        self.assertEqual(res.status_code, 200)

        # User is permanently deleted from auth_user
        self.assertFalse(User.objects.filter(id=self.protected_user.id).exists())

        # Ticket and comment are preserved under system archive 'deleted_user'
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.reporter.username, 'deleted_user')
        self.comment.refresh_from_db()
        self.assertEqual(self.comment.author.username, 'deleted_user')
        self.history.refresh_from_db()
        self.assertEqual(self.history.changed_by.username, 'deleted_user')

        self.assertContains(res, "archived under")
        self.assertContains(res, "[Deleted User]")

    def test_delete_user_with_tickets_purge_mode(self):
        from tickets.models import Ticket, TicketComment, TicketHistory
        self.client.login(username='admin_test', password='Password123!')
        url = reverse('accounts:admin_user_action', kwargs={'user_id': self.protected_user.id, 'action': 'delete'})
        res = self.client.post(url, {'delete_mode': 'purge'}, follow=True)
        self.assertEqual(res.status_code, 200)

        # User and tickets are completely wiped
        self.assertFalse(User.objects.filter(id=self.protected_user.id).exists())
        self.assertFalse(Ticket.objects.filter(id=self.ticket.id).exists())
        self.assertFalse(TicketComment.objects.filter(id=self.comment.id).exists())
        self.assertFalse(TicketHistory.objects.filter(id=self.history.id).exists())
        self.assertContains(res, "permanently purged")

    def test_delete_technician_unassigns_tickets(self):
        from tickets.models import Ticket
        tech = User.objects.create_user(
            username='tech_to_delete',
            email='tech.del@siet.edu.in',
            password='Password123!'
        )
        tech.profile.role = UserRole.TECHNICIAN
        tech.profile.save()

        assigned_ticket = Ticket.objects.create(
            title='Assigned Tech Ticket',
            description='Testing technician deletion',
            category=self.category,
            location='Lab 2',
            reporter=self.clean_user,
            assigned_technician=tech
        )

        self.client.login(username='admin_test', password='Password123!')
        url = reverse('accounts:admin_user_action', kwargs={'user_id': tech.id, 'action': 'delete'})
        res = self.client.post(url, {'delete_mode': 'archive'}, follow=True)
        self.assertEqual(res.status_code, 200)

        # Technician deleted
        self.assertFalse(User.objects.filter(id=tech.id).exists())

        # Ticket still exists and assigned_technician is set to None
        assigned_ticket.refresh_from_db()
        self.assertIsNone(assigned_ticket.assigned_technician)

    def test_admin_cannot_delete_self(self):
        self.client.login(username='admin_test', password='Password123!')
        url = reverse('accounts:admin_user_action', kwargs={'user_id': self.admin.id, 'action': 'delete'})
        res = self.client.post(url, {'delete_mode': 'purge'}, follow=True)
        self.assertEqual(res.status_code, 200)
        self.assertTrue(User.objects.filter(id=self.admin.id).exists())
        self.assertContains(res, "cannot delete or modify your own active admin account")


class EmailQueueAndCronTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            username='admin_queue_tester',
            email='admin.queue@siet.edu.in',
            password='Password123!'
        )
        self.admin.profile.role = UserRole.ADMIN
        self.admin.profile.save()

    def test_queue_email_creates_record(self):
        from accounts.models import EmailQueue
        from accounts.utils import queue_email

        initial_count = EmailQueue.objects.count()
        queued = queue_email(
            recipient_email='student@siet.edu.in',
            subject='Test Subject',
            body='Test message body',
            notification_type='general'
        )
        self.assertEqual(EmailQueue.objects.count(), initial_count + 1)
        self.assertEqual(queued.recipient_email, 'student@siet.edu.in')
        self.assertEqual(queued.subject, 'Test Subject')
        self.assertEqual(queued.body, 'Test message body')

    def test_process_email_queue_marks_as_sent(self):
        from accounts.models import EmailQueue
        from accounts.utils import process_email_queue

        email_item = EmailQueue.objects.create(
            recipient_email='faculty@siet.edu.in',
            subject='Faculty Notification',
            body='Campus LAN upgrade details',
            status=EmailQueue.Status.PENDING
        )

        stats = process_email_queue(limit=10)
        self.assertEqual(stats['processed'], 1)
        self.assertEqual(stats['sent'], 1)
        self.assertEqual(stats['failed'], 0)

        email_item.refresh_from_db()
        self.assertEqual(email_item.status, EmailQueue.Status.SENT)
        self.assertIsNotNone(email_item.sent_at)
        self.assertEqual(email_item.error_message, '')

    def test_send_queued_emails_management_command(self):
        from io import StringIO
        from django.core.management import call_command
        from accounts.models import EmailQueue

        EmailQueue.objects.create(
            recipient_email='cron_test@siet.edu.in',
            subject='Cron Notification',
            body='Automated cron dispatch',
            status=EmailQueue.Status.PENDING
        )

        out = StringIO()
        call_command('send_queued_emails', stdout=out)
        output_str = out.getvalue()
        self.assertIn("1 sent successfully", output_str)

        pending = EmailQueue.objects.filter(recipient_email='cron_test@siet.edu.in', status=EmailQueue.Status.PENDING).count()
        self.assertEqual(pending, 0)

    def test_process_email_queue_handles_errors_and_retries(self):
        from unittest.mock import patch
        from accounts.models import EmailQueue
        from accounts.utils import process_email_queue

        failed_item = EmailQueue.objects.create(
            recipient_email='bad_smtp@siet.edu.in',
            subject='Error Handling Test',
            body='Testing failure retry counter',
            status=EmailQueue.Status.PENDING,
            attempts=2,
            max_attempts=3
        )

        with patch('django.core.mail.message.EmailMessage.send', side_effect=Exception("SMTP Connection Timeout")):
            stats = process_email_queue(limit=10)
            self.assertEqual(stats['failed'], 1)

        failed_item.refresh_from_db()
        self.assertEqual(failed_item.attempts, 3)
        self.assertEqual(failed_item.status, EmailQueue.Status.FAILED)
        self.assertIn("SMTP Connection Timeout", failed_item.error_message)

    def test_admin_manual_process_queue_action(self):
        from accounts.models import EmailQueue

        EmailQueue.objects.create(
            recipient_email='admin_flush@siet.edu.in',
            subject='Manual Trigger Test',
            body='Checking admin button',
            status=EmailQueue.Status.PENDING
        )

        self.client.login(username='admin_queue_tester', password='Password123!')
        res = self.client.post(reverse('accounts:admin_email_settings'), {'action': 'process_queue'}, follow=True)
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "dispatched successfully")

        pending = EmailQueue.objects.filter(recipient_email='admin_flush@siet.edu.in', status=EmailQueue.Status.PENDING).count()
        self.assertEqual(pending, 0)

    def test_admin_save_email_settings(self):
        from accounts.models import SiteEmailSetting
        self.client.login(username='admin_queue_tester', password='Password123!')
        res = self.client.post(reverse('accounts:admin_email_settings'), {
            'action': 'save_settings',
            'site_name': 'SIET Production Helpdesk',
            'from_email': 'support@siet.edu.in',
            'smtp_backend': 'smtp',
            'smtp_host': 'smtp.gmail.com',
            'smtp_port': 587,
            'smtp_use_tls': 'on',
            'smtp_user': 'support@siet.edu.in',
            'smtp_password': 'app-password-1234',
            'site_url': 'https://helpdesk.siet.edu.in',
        }, follow=True)
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "updated successfully")

        setting = SiteEmailSetting.get_setting()
        self.assertEqual(setting.site_name, 'SIET Production Helpdesk')
        self.assertEqual(setting.from_email, 'support@siet.edu.in')
        self.assertEqual(setting.smtp_backend, 'smtp')
        self.assertEqual(setting.smtp_host, 'smtp.gmail.com')
        self.assertEqual(setting.smtp_port, 587)
        self.assertTrue(setting.smtp_use_tls)
        self.assertFalse(setting.smtp_use_ssl)
        self.assertEqual(setting.smtp_password, 'app-password-1234')
        self.assertEqual(setting.site_url, 'https://helpdesk.siet.edu.in')

    def test_admin_toggle_mode_action(self):
        from accounts.models import SiteEmailSetting
        self.client.login(username='admin_queue_tester', password='Password123!')
        
        # Toggle to smtp
        res = self.client.post(reverse('accounts:admin_email_settings'), {
            'action': 'toggle_mode',
            'mode': 'smtp',
        }, follow=True)
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Production (Live SMTP) mode")
        setting = SiteEmailSetting.get_setting()
        self.assertEqual(setting.smtp_backend, 'smtp')

        # Toggle to console
        res = self.client.post(reverse('accounts:admin_email_settings'), {
            'action': 'toggle_mode',
            'mode': 'console',
        }, follow=True)
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Development Console mode")
        setting = SiteEmailSetting.get_setting()
        self.assertEqual(setting.smtp_backend, 'console')


class RateLimitingAndPaginationTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.client = Client(REMOTE_ADDR='198.51.100.10')
        self.user = User.objects.create_user(
            username='rate_test_user',
            email='rate@srishakthi.ac.in',
            password='ValidPassword123!'
        )
        self.user.profile.role = UserRole.NORMAL_USER
        self.user.profile.save()

    def test_login_rate_limiting_lockout(self):
        login_url = reverse('accounts:login')

        # 4 consecutive invalid attempts should fail normally with remaining attempts warning
        for i in range(1, 5):
            res = self.client.post(login_url, {
                'username': 'rate_test_user',
                'password': 'WrongPassword!',
            })
            self.assertEqual(res.status_code, 200)
            self.assertContains(res, f"{5 - i} attempt(s) remaining")

        # 5th invalid attempt triggers rate limit lockout and renders styled lockout UI cleanly (HTTP 200 for mobile browsers)
        res5 = self.client.post(login_url, {
            'username': 'rate_test_user',
            'password': 'WrongPassword!',
        })
        self.assertEqual(res5.status_code, 200)
        self.assertTrue(res5.context.get('is_locked_out'))
        self.assertContains(res5, "temporarily locked for 5 minutes")

        # Even with correct password, locked out IP is blocked and not logged in
        res_locked = self.client.post(login_url, {
            'username': 'rate_test_user',
            'password': 'ValidPassword123!',
        })
        self.assertEqual(res_locked.status_code, 200)
        self.assertTrue(res_locked.context.get('is_locked_out'))
        self.assertFalse(res_locked.wsgi_request.user.is_authenticated)
        self.assertContains(res_locked, "temporarily locked for 5 minutes")

        # GET while locked out also renders styled lockout UI without crashing
        res_get = self.client.get(login_url)
        self.assertEqual(res_get.status_code, 200)
        self.assertTrue(res_get.context.get('is_locked_out'))
        self.assertContains(res_get, "temporarily locked for 5 minutes")

    def test_login_csrf_failure_renders_friendly_page(self):
        csrf_client = Client(enforce_csrf_checks=True)
        res = csrf_client.post(reverse('accounts:login'), {
            'username': 'rate_test_user',
            'password': 'WrongPassword!',
        })
        self.assertEqual(res.status_code, 200)
        self.assertTemplateUsed(res, 'accounts/login.html')
        self.assertContains(res, "session expired or was already submitted")

    def test_successful_login_resets_rate_limiter(self):
        from django.core.cache import cache
        login_url = reverse('accounts:login')
        
        # 2 failed attempts
        self.client.post(login_url, {'username': 'rate_test_user', 'password': 'WrongPassword!'})
        self.client.post(login_url, {'username': 'rate_test_user', 'password': 'WrongPassword!'})
        self.assertEqual(cache.get('login_attempts_198.51.100.10'), 2)

        # Successful login clears the failed attempts
        res = self.client.post(login_url, {
            'username': 'rate_test_user',
            'password': 'ValidPassword123!',
        })
        self.assertEqual(res.status_code, 302)
        self.assertIsNone(cache.get('login_attempts_198.51.100.10'))

    def test_admin_users_pagination(self):
        admin = User.objects.create_superuser('admin_page_test', 'adminpage@siet.edu.in', 'Password123!')
        admin.profile.role = UserRole.ADMIN
        admin.profile.save()

        # Create 25 additional users to test 20-per-page pagination
        for i in range(25):
            User.objects.create_user(f"student_batch_{i}", f"student_{i}@siet.edu.in", "Password123!")

        self.client.login(username='admin_page_test', password='Password123!')
        res_page1 = self.client.get(reverse('accounts:admin_users'))
        self.assertEqual(res_page1.status_code, 200)
        self.assertTrue('page_obj' in res_page1.context)
        self.assertEqual(len(res_page1.context['page_obj']), 20)
        self.assertTrue(res_page1.context['page_obj'].has_next())

        # Page 2
        res_page2 = self.client.get(reverse('accounts:admin_users') + '?page=2')
        self.assertEqual(res_page2.status_code, 200)
        self.assertTrue(res_page2.context['page_obj'].has_previous())

    def test_production_logging_configuration(self):
        from django.conf import settings
        self.assertIn('version', settings.LOGGING)
        self.assertIn('handlers', settings.LOGGING)
        self.assertIn('file_app', settings.LOGGING['handlers'])
        self.assertIn('file_security', settings.LOGGING['handlers'])


class DomainRegistrationAndRoleIsolationTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.client = Client()
        self.admin = User.objects.create_superuser('super_admin', 'super@siet.ac.in', 'Password123!')
        self.admin.profile.role = UserRole.ADMIN
        self.admin.profile.save()

    def test_self_registration_allows_only_college_domains(self):
        from accounts.models import AccountType
        # External domain rejected
        res_bad = self.client.post(reverse('accounts:register'), {
            'username': 'outsider1',
            'first_name': 'Out',
            'last_name': 'Sider',
            'email': 'outsider@gmail.com',
            'password': 'Password123!',
            'password_confirmation': 'Password123!',
        })
        self.assertEqual(res_bad.status_code, 200)
        self.assertFalse(User.objects.filter(username='outsider1').exists())

        # Student domain accepted -> NORMAL_USER + STUDENT
        res_stu = self.client.post(reverse('accounts:register'), {
            'username': 'stu_2026',
            'first_name': 'Kavya',
            'last_name': 'S',
            'email': 'kavya@srishakthi.ac.in',
            'department': 'CSE',
            'password': 'Password123!',
            'password_confirmation': 'Password123!',
        })
        self.assertEqual(res_stu.status_code, 302)
        stu = User.objects.get(username='stu_2026')
        self.assertEqual(stu.profile.role, UserRole.NORMAL_USER)
        self.assertEqual(stu.profile.account_type, AccountType.STUDENT)
        self.assertTrue(stu.profile.requires_email_verification)

        # Staff domain accepted -> NORMAL_USER + TEACHER (staff venue access)
        res_staff = self.client.post(reverse('accounts:register'), {
            'username': 'staff_2026',
            'first_name': 'Priya',
            'last_name': 'M',
            'email': 'priya@siet.ac.in',
            'department': 'ECE',
            'password': 'Password123!',
            'password_confirmation': 'Password123!',
        })
        self.assertEqual(res_staff.status_code, 302)
        staff = User.objects.get(username='staff_2026')
        self.assertEqual(staff.profile.role, UserRole.NORMAL_USER)
        self.assertEqual(staff.profile.account_type, AccountType.TEACHER)

    def test_disallowed_email_domain_blocked_at_login(self):
        ext = User.objects.create_user(username='ext_user', email='ext@gmail.com', password='Password123!')
        ext.profile.role = UserRole.NORMAL_USER
        ext.profile.save()
        res = self.client.post(reverse('accounts:login'), {'username': 'ext_user', 'password': 'Password123!'})
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.wsgi_request.user.is_authenticated)
        self.assertContains(res, '@srishakthi.ac.in')

    def test_admin_role_change_enforces_strict_role_isolation_and_universal_ticket_raising(self):
        member = User.objects.create_user(username='role_switch_user', email='member@siet.ac.in', password='Password123!')
        member.profile.role = UserRole.NORMAL_USER
        member.profile.save()

        # Admin edits account & promotes to Instructor
        self.client.login(username='super_admin', password='Password123!')
        res = self.client.post(reverse('accounts:admin_user_action', kwargs={'user_id': member.pk, 'action': 'edit_user'}), {
            'first_name': 'Ramesh',
            'last_name': 'V',
            'email': 'member@siet.ac.in',
            'department': 'IT',
            'phone_number': '9876543210',
            'role': UserRole.INSTRUCTOR,
            'account_type': 'teacher',
        })
        self.assertEqual(res.status_code, 302)
        member.refresh_from_db()
        self.assertEqual(member.profile.role, UserRole.INSTRUCTOR)
        self.assertEqual(member.first_name, 'Ramesh')

        # Now logged in as Instructor: can access instructor dashboard & raise tickets, CANNOT access technician/user/admin dashboards
        self.client.login(username='role_switch_user', password='Password123!')
        self.assertEqual(self.client.get(reverse('accounts:instructor_dashboard')).status_code, 200)
        self.assertEqual(self.client.get(reverse('tickets:create')).status_code, 200)
        self.assertEqual(self.client.get(reverse('accounts:technician_dashboard')).status_code, 302)
        self.assertEqual(self.client.get(reverse('accounts:user_dashboard')).status_code, 302)
        self.assertEqual(self.client.get(reverse('accounts:admin_dashboard')).status_code, 302)

