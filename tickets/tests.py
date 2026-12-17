from django.test import TestCase, Client, override_settings
from django.contrib.auth.models import User
from django.urls import reverse
from accounts.models import UserProfile, UserRole, TechnicianGroup
from tickets.models import Category, Ticket, TicketStatus, TicketUrgency, TicketComment, TicketHistory, SolutionArticle, TargetCategory, CampusLocation


class TechnicianDashboardAndTicketTests(TestCase):
    def setUp(self):
        self.client = Client()

        # Create Admin
        self.admin = User.objects.create_superuser(
            username='admin_user',
            email='admin@siet.edu.in',
            password='Password123!'
        )
        self.admin.profile.role = UserRole.ADMIN
        self.admin.profile.save()

        # Create Technician
        self.tech = User.objects.create_user(
            username='tech_user',
            email='tech@siet.edu.in',
            password='Password123!'
        )
        self.tech.profile.role = UserRole.TECHNICIAN
        self.tech.profile.save()

        # Create Reporter (Normal User)
        self.reporter = User.objects.create_user(
            username='normal_user',
            email='user@siet.edu.in',
            password='Password123!'
        )
        self.reporter.profile.role = UserRole.NORMAL_USER
        self.reporter.profile.save()


        # Category
        self.category = Category.objects.create(
            name='Network Issue',
            description='Wifi and lab network problems'
        )

        # Ticket
        self.ticket = Ticket.objects.create(
            title='Wifi not connecting in Lab 3',
            description='Laptops unable to acquire IP address.',
            urgency=TicketUrgency.HIGH,
            category=self.category,
            location='CS Lab 3',
            reporter=self.reporter,
            assigned_technician=self.tech,
            status=TicketStatus.OPEN,
            custom_answers={'Facing Issue In': 'Network Issue'}
        )

    def test_technician_dashboard_requires_login(self):
        response = self.client.get(reverse('accounts:technician_dashboard'))
        self.assertEqual(response.status_code, 302)

    def test_technician_dashboard_renders_assigned_ticket(self):
        self.client.login(username='tech_user', password='Password123!')
        response = self.client.get(reverse('accounts:technician_dashboard'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Wifi not connecting in Lab 3')
        self.assertContains(response, '#1')

    def test_technician_dashboard_status_filtering(self):
        self.client.login(username='tech_user', password='Password123!')
        response = self.client.get(reverse('accounts:technician_dashboard') + '?status=resolved')
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'Wifi not connecting in Lab 3')

    def test_technician_quick_status_update(self):
        self.client.login(username='tech_user', password='Password123!')
        update_url = reverse('tickets:update_status', kwargs={'pk': self.ticket.pk})
        
        response = self.client.post(update_url, {
            'status': TicketStatus.IN_PROGRESS,
            'comment': 'Investigating router configuration'
        })
        self.assertEqual(response.status_code, 302)

        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, TicketStatus.IN_PROGRESS)
        
        # Verify Audit History
        history = TicketHistory.objects.filter(ticket=self.ticket).first()
        self.assertIsNotNone(history)
        self.assertEqual(history.field_name, 'status')
        self.assertEqual(history.old_value, 'Open')
        self.assertEqual(history.new_value, 'In Progress')

        # Verify Comment Logged
        comment = TicketComment.objects.filter(ticket=self.ticket).first()
        self.assertIsNotNone(comment)
        self.assertEqual(comment.content, 'Investigating router configuration')

    def test_ticket_detail_view_permissions(self):
        detail_url = reverse('tickets:detail', kwargs={'pk': self.ticket.pk})
        
        # Reporter can view
        self.client.login(username='normal_user', password='Password123!')
        res_reporter = self.client.get(detail_url)
        self.assertEqual(res_reporter.status_code, 200)
        self.assertContains(res_reporter, 'Wifi not connecting in Lab 3')

        # Assigned technician can view
        self.client.login(username='tech_user', password='Password123!')
        res_tech = self.client.get(detail_url)
        self.assertEqual(res_tech.status_code, 200)

        # Unrelated user cannot view
        other_user = User.objects.create_user(username='other_user', password='Password123!')
        self.client.login(username='other_user', password='Password123!')
        res_other = self.client.get(detail_url)
        self.assertEqual(res_other.status_code, 302)

    def test_add_ticket_comment(self):
        self.client.login(username='normal_user', password='Password123!')
        comment_url = reverse('tickets:add_comment', kwargs={'pk': self.ticket.pk})

        response = self.client.post(comment_url, {
            'content': 'Problem resolved on my end, thank you!'
        })
        self.assertEqual(response.status_code, 302)

        self.assertEqual(TicketComment.objects.filter(ticket=self.ticket).count(), 1)
        comment = TicketComment.objects.get(ticket=self.ticket)
        self.assertEqual(comment.content, 'Problem resolved on my end, thank you!')
        self.assertEqual(comment.author, self.reporter)


class FormBuilderTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin = User.objects.create_superuser(
            username='admin_builder',
            email='admin@siet.edu.in',
            password='Password123!'
        )
        self.admin.profile.role = UserRole.ADMIN
        self.admin.profile.save()

    def test_admin_access_form_builder(self):
        self.client.login(username='admin_builder', password='Password123!')
        response = self.client.get(reverse('tickets:form_builder'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Dynamic Form Studio')

    def test_category_routing_is_separate_from_form_builder(self):
        from tickets.models import Category

        instructor = User.objects.create_user(username='routing_instructor', password='Password123!')
        instructor.profile.role = UserRole.INSTRUCTOR
        instructor.profile.save()
        category = Category.objects.create(name='Routing Test Category')
        self.client.login(username='admin_builder', password='Password123!')

        response = self.client.get(reverse('tickets:form_builder'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Category Routing')
        self.assertNotContains(response, 'Problem Category Routing')

        response = self.client.get(reverse('accounts:admin_categories'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Issue Titles')

        response = self.client.post(reverse('accounts:admin_category_update', kwargs={'cat_id': category.pk}), {
            'incharge_instructor': instructor.pk,
        })
        self.assertEqual(response.status_code, 302)
        category.refresh_from_db()
        self.assertEqual(category.incharge_instructor, instructor)

    def test_instructor_allocates_technician_after_ticket_arrives(self):
        instructor = User.objects.create_user(username='ticket_instructor', password='Password123!')
        instructor.profile.role = UserRole.INSTRUCTOR
        instructor.profile.save()
        technician = User.objects.create_user(username='ticket_technician', password='Password123!')
        technician.profile.role = UserRole.TECHNICIAN
        technician.profile.save()
        reporter = User.objects.create_user(username='ticket_reporter', password='Password123!')
        reporter.profile.role = UserRole.NORMAL_USER
        reporter.profile.save()
        category = Category.objects.create(
            name='Instructor Allocation Category',
            incharge_instructor=instructor,
        )
        ticket = Ticket.objects.create(
            title='New support request',
            description='Needs technical review',
            category=category,
            reporter=reporter,
            location='Main Block',
        )

        self.client.login(username='ticket_instructor', password='Password123!')
        response = self.client.get(reverse('accounts:instructor_dashboard'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'ticket_technician')

        response = self.client.post(
            reverse('accounts:allocate_technician', kwargs={'ticket_id': ticket.pk}),
            {'technician': technician.pk},
        )
        self.assertEqual(response.status_code, 302)
        ticket.refresh_from_db()
        self.assertEqual(ticket.assigned_technician, technician)
        self.assertEqual(ticket.status, TicketStatus.IN_PROGRESS)

    def test_add_and_edit_form_field_with_glpi_conditions(self):
        from tickets.models import IssueFormField
        self.client.login(username='admin_builder', password='Password123!')

        # 1. Create primary question with options
        post_data = {
            'action': 'save_field',
            'label': 'Facing Issue In',
            'field_key': 'facing_issue_in',
            'field_type': 'radio',
            'options_text': 'Network Issue\nPC Issue\nOther',
            'condition_type': 'always',
            'required': True,
            'order': 0,
            'is_active': True,
        }
        res_create = self.client.post(reverse('tickets:form_builder'), post_data)
        self.assertEqual(res_create.status_code, 302)

        field1 = IssueFormField.objects.get(field_key='facing_issue_in')
        self.assertEqual(field1.options, ['Network Issue', 'PC Issue', 'Other'])
        self.assertEqual(field1.condition_type, 'always')

        # 2. Create sub-question with 'visible_if' condition
        post_sub = {
            'action': 'save_field',
            'label': 'Which Network Problem?',
            'field_key': 'network_problem_type',
            'field_type': 'checkbox',
            'options_text': 'LAN Problem\nWiFi Problem\nSlow Network\nOther',
            'condition_type': 'visible_if',
            'condition_field_key': 'facing_issue_in',
            'condition_operator': 'equals',
            'condition_value': 'Network Issue',
            'required': True,
            'order': 1,
            'is_active': True,
        }
        res_sub = self.client.post(reverse('tickets:form_builder'), post_sub)
        self.assertEqual(res_sub.status_code, 302)

        field2 = IssueFormField.objects.get(field_key='network_problem_type')
        self.assertEqual(field2.condition_type, 'visible_if')
        self.assertEqual(field2.condition_field_key, 'facing_issue_in')
        self.assertEqual(field2.condition_value, 'Network Issue')

        # 3. Edit field
        edit_url = reverse('tickets:field_edit', kwargs={'pk': field2.pk})
        edit_data = {
            'label': 'Select Network Problem',
            'field_key': 'network_problem_type',
            'field_type': 'select',
            'options_text': 'LAN Problem\nWiFi Problem\nSlow Network\nOther',
            'condition_type': 'visible_if',
            'condition_field_key': 'facing_issue_in',
            'condition_operator': 'contains',
            'condition_value': 'Network',
            'required': True,
            'order': 1,
            'is_active': True,
        }
        res_edit = self.client.post(edit_url, edit_data)
        self.assertEqual(res_edit.status_code, 302)

        field2.refresh_from_db()
        self.assertEqual(field2.label, 'Select Network Problem')
        self.assertEqual(field2.condition_operator, 'contains')

        # 4. Delete field
        delete_url = reverse('tickets:field_delete', kwargs={'pk': field2.pk})
        res_delete = self.client.post(delete_url)
        self.assertEqual(res_delete.status_code, 302)
        self.assertFalse(IssueFormField.objects.filter(pk=field2.pk).exists())

    def test_technician_group_routing_update(self):
        """Admin maps issue categories directly to an Incharge Instructor."""
        self.client.login(username='admin_builder', password='Password123!')

        cat = Category.objects.create(name='Exam SEB Issue')
        incharge = User.objects.create_user(username='seb_incharge', email='seb@siet.ac.in', password='Password123!')
        incharge.profile.role = UserRole.INSTRUCTOR
        incharge.profile.save()

        res = self.client.post(reverse('accounts:admin_category_update', kwargs={'cat_id': cat.pk}), {
            'incharge_instructor': incharge.pk,
        })
        self.assertEqual(res.status_code, 302)

        cat.refresh_from_db()
        self.assertEqual(cat.incharge_instructor, incharge)

    def test_category_specific_field_and_service_catalog(self):
        from tickets.models import Category, IssueFormField, ServiceCatalogItem
        self.client.login(username='admin_builder', password='Password123!')

        cat = Category.objects.create(name='Wifi & Network', description='Campus network issues')

        # Create category specific field
        field = IssueFormField.objects.create(
            label='Router Location',
            field_key='router_location',
            field_type='text',
            category=cat,
            is_active=True
        )
        self.assertEqual(field.category, cat)

        # Service catalog manager access & create
        res_cat = self.client.get(reverse('tickets:catalog_manager'))
        self.assertEqual(res_cat.status_code, 200)

        res_post_cat = self.client.post(reverse('tickets:catalog_manager'), {
            'title': 'Wifi Troubleshooting',
            'description': 'Help with lab wifi',
            'icon': '🌐',
            'category': cat.pk,
            'show_on_homepage': True,
            'is_active': True,
            'order': 1
        })
        self.assertEqual(res_post_cat.status_code, 302)
        self.assertTrue(ServiceCatalogItem.objects.filter(title='Wifi Troubleshooting').exists())

    def test_seed_glpi_workflow_command(self):
        from django.core.management import call_command
        from tickets.models import IssueFormField, Category, ServiceCatalogItem
        from accounts.models import TechnicianGroup

        call_command('seed_glpi_workflow')
        self.assertTrue(TechnicianGroup.objects.filter(name='Network Support Group').exists())
        self.assertTrue(Category.objects.filter(name='Network Issue').exists())
        self.assertTrue(IssueFormField.objects.filter(field_key='facing_issue_in').exists())
        self.assertTrue(IssueFormField.objects.filter(field_key='network_problem_type').exists())
        self.assertTrue(ServiceCatalogItem.objects.filter(title='Campus WiFi & LAN Access').exists())

    def test_core_fields_configuration_and_inline_locations(self):
        from tickets.models import CoreFieldSetting, CampusLocation
        from tickets.forms import TicketCreateForm
        self.client.login(username='admin_builder', password='Password123!')

        # 1. Edit Core Field (e.g. title & urgency)
        res = self.client.post(reverse('tickets:form_builder'), {
            'action': 'edit_core_field',
            'field_key': 'title',
            'label': 'Problem Headline',
            'placeholder': 'Describe issue in 5 words...',
            'enable_deflection': '1',
            'max_length': '120',
        })
        self.assertEqual(res.status_code, 302)
        title_setting = CoreFieldSetting.objects.get(field_key='title')
        self.assertEqual(title_setting.label, 'Problem Headline')
        self.assertEqual(title_setting.placeholder, 'Describe issue in 5 words...')

        # Edit Urgency
        res_urg = self.client.post(reverse('tickets:form_builder'), {
            'action': 'edit_core_field',
            'field_key': 'urgency',
            'label': 'Severity Level',
            'default_urgency': 'high',
            'sla_low_hours': '48',
            'sla_medium_hours': '12',
            'sla_high_hours': '6',
            'sla_urgent_hours': '2',
        })
        self.assertEqual(res_urg.status_code, 302)
        urg_setting = CoreFieldSetting.objects.get(field_key='urgency')
        self.assertEqual(urg_setting.label, 'Severity Level')
        self.assertEqual(urg_setting.extra_config['default_urgency'], 'high')
        self.assertEqual(urg_setting.extra_config['sla_urgent_hours'], 2)

        # 2. Inline Campus Location Management (Add, Rename, Delete)
        res_add_loc = self.client.post(reverse('tickets:form_builder'), {
            'action': 'add_campus_location',
            'name': 'Innovation Labs Wing',
        })
        self.assertEqual(res_add_loc.status_code, 302)
        loc = CampusLocation.objects.get(name='Innovation Labs Wing')
        self.assertTrue(loc.is_active)

        # Rename
        res_rename_loc = self.client.post(reverse('tickets:form_builder'), {
            'action': 'edit_campus_location',
            'location_id': loc.id,
            'name': 'AI & Innovation Wing',
        })
        self.assertEqual(res_rename_loc.status_code, 302)
        loc.refresh_from_db()
        self.assertEqual(loc.name, 'AI & Innovation Wing')

        # Delete
        res_del_loc = self.client.post(reverse('tickets:form_builder'), {
            'action': 'delete_campus_location',
            'location_id': loc.id,
        })
        self.assertEqual(res_del_loc.status_code, 302)
        self.assertFalse(CampusLocation.objects.filter(pk=loc.id).exists())

        # 3. Verify TicketCreateForm reflects the updated CoreFieldSettings
        form = TicketCreateForm()
        self.assertEqual(form.fields['title'].label, 'Problem Headline')
        self.assertEqual(form.fields['title'].widget.attrs['placeholder'], 'Describe issue in 5 words...')
        self.assertEqual(form.fields['urgency'].label, 'Severity Level')
        self.assertEqual(form.fields['urgency'].initial, 'high')

        # 4. Verify Form Studio page renders modals, current settings, and balanced script tags
        res_studio = self.client.get(reverse('tickets:form_builder'))
        self.assertEqual(res_studio.status_code, 200)
        self.assertContains(res_studio, 'id="modal-core-location"')
        self.assertContains(res_studio, 'id="modal-core-urgency"')
        self.assertContains(res_studio, 'id="modal-core-title"')
        self.assertContains(res_studio, 'id="modal-core-description"')
        self.assertContains(res_studio, 'id="modal-core-attachment"')
        self.assertContains(res_studio, 'id="preview-modal"')
        self.assertContains(res_studio, 'openCoreModal')
        self.assertContains(res_studio, 'currentCoreSettings')
        self.assertContains(res_studio, 'currentCampusLocations')
        studio_html = res_studio.content.decode('utf-8')
        self.assertEqual(studio_html.count('<script'), studio_html.count('</script>'))

    def test_ticket_creation_with_dynamic_custom_answers_and_routing(self):
        from django.core.management import call_command
        from accounts.models import UserProfile
        call_command('seed_glpi_workflow')

        # Create normal user
        user = User.objects.create_user(username='student1', password='Password123!')
        user.profile.role = UserRole.NORMAL_USER
        user.profile.save()

        # Create incharge instructor for Network Issue
        incharge = User.objects.create_user(username='net_incharge1', email='netinc@siet.ac.in', password='Password123!')
        incharge.profile.role = UserRole.INSTRUCTOR
        incharge.profile.save()

        self.client.login(username='student1', password='Password123!')
        net_cat = Category.objects.get(name='Network Issue')
        net_cat.incharge_instructor = incharge
        net_cat.save()

        # Submit ticket
        post_data = {
            'title': 'No internet on table 4',
            'description': 'DHCP fails to assign an IP address to laptop.',
            'category': net_cat.id,
            'urgency': TicketUrgency.HIGH,
            'location': 'Lab 2 - Table 4',
            'facing_issue_in': ['Network Issue'],
            'network_problem_type': ['LAN Problem', 'Other'],
            'network_problem_description': 'Error 105 DNS probe failed',
            'other_issue_details': 'Port light on wall plate is off',
        }
        response = self.client.post(reverse('tickets:create'), post_data)
        self.assertEqual(response.status_code, 302)

        created_ticket = Ticket.objects.filter(reporter=user).first()
        self.assertIsNotNone(created_ticket)
        self.assertEqual(created_ticket.category, net_cat)
        self.assertEqual(created_ticket.assigned_instructor, incharge)
        self.assertIsNone(created_ticket.assigned_technician)


        # Verify custom answers stored properly
        answers = created_ticket.custom_answers
        self.assertIn('Facing Issue In', answers)
        self.assertIn('Which Network Problem ?', answers)
        self.assertIn('Type Your Network Problem', answers)
        self.assertIn('Other Issue Details', answers)
        self.assertEqual(answers['Other Issue Details'], 'Port light on wall plate is off')

    def test_file_attachment_upload_and_admin_visibility(self):
        import io
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile
        user = User.objects.create_user(username='file_student', password='Password123!')
        self.client.login(username='file_student', password='Password123!')

        buf = io.BytesIO()
        Image.new('RGB', (8, 8), color=(30, 120, 40)).save(buf, format='JPEG')
        valid_img = SimpleUploadedFile("screenshot.jpg", buf.getvalue(), content_type="image/jpeg")
        post_data = {
            'title': 'Projector flickering with photo proof',
            'facing_issue_in': ['Network Issue'],
            'problem_description': 'Screen turns magenta intermittently.',
            'urgency': TicketUrgency.MEDIUM,
            'location': 'Seminar Hall A',
            'attachment': valid_img,
        }

        res = self.client.post(reverse('tickets:create'), post_data)
        self.assertEqual(res.status_code, 302)

        ticket = Ticket.objects.filter(reporter=user).first()
        self.assertIsNotNone(ticket)
        self.assertTrue(bool(ticket.attachment))

        # Check Admin Tickets Page table renders attachment link
        self.client.login(username='admin_builder', password='Password123!')
        admin_res = self.client.get(reverse('accounts:admin_tickets'))
        self.assertEqual(admin_res.status_code, 200)
        self.assertContains(admin_res, 'Attached File')

        # Check Ticket Detail page renders preview and download button
        detail_res = self.client.get(reverse('tickets:detail', kwargs={'pk': ticket.pk}))
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, 'Attached Screenshot / Document')
        self.assertContains(detail_res, 'Download File')

        # Check File Size Limit Enforcement (upload 6MB file against 5MB default limit)
        self.client.login(username='file_student', password='Password123!')
        oversized_img = SimpleUploadedFile("big_photo.jpg", b"x" * (6 * 1024 * 1024), content_type="image/jpeg")
        post_oversized = {
            'title': 'Oversized photo test',
            'facing_issue_in': ['Network Issue'],
            'problem_description': 'File is too large',
            'urgency': TicketUrgency.LOW,
            'location': 'Lab 1',
            'attachment': oversized_img,
        }
        res_oversized = self.client.post(reverse('tickets:create'), post_oversized)
        self.assertEqual(res_oversized.status_code, 200)
        self.assertContains(res_oversized, 'exceeds maximum allowed limit of 5 MB')


    def test_service_catalog_toggle(self):
        from tickets.models import ServiceCatalogItem
        self.client.login(username='admin_builder', password='Password123!')

        item = ServiceCatalogItem.objects.create(title='Test Service', show_on_homepage=True)

        toggle_url = reverse('tickets:catalog_toggle', kwargs={'pk': item.pk})
        res = self.client.post(toggle_url, {'action': 'toggle_homepage'})
        self.assertEqual(res.status_code, 302)

        item.refresh_from_db()
        self.assertFalse(item.show_on_homepage)

    def test_lan_configuration_and_command(self):
        from django.conf import settings
        from tickets.management.commands.runserver_lan import get_all_lan_ips

        # Verify ALLOWED_HOSTS allows all or dynamic hosts
        self.assertIn('*', settings.ALLOWED_HOSTS)

        # Verify CSRF_TRUSTED_ORIGINS contains localhost and standard origins
        self.assertIn('http://localhost:8000', settings.CSRF_TRUSTED_ORIGINS)
        self.assertIn('http://127.0.0.1:8000', settings.CSRF_TRUSTED_ORIGINS)

        # Verify get_all_lan_ips runs without error
        lan_ips = get_all_lan_ips()
        self.assertIsInstance(lan_ips, list)

    def test_ticket_deletion_is_blocked(self):
        from django.core.exceptions import PermissionDenied
        # Create a ticket
        cat = Category.objects.create(name='Audio Video')
        user = User.objects.create_user(username='av_user', password='Password123!')
        ticket = Ticket.objects.create(
            title='Projector HDMI no signal',
            description='Room 101 projector not displaying laptop.',
            category=cat,
            reporter=user,
            location='Room 101'
        )
        # Attempting deletion must raise PermissionDenied
        with self.assertRaises(PermissionDenied):
            ticket.delete()

    def test_my_tickets_portal_view_and_filtering(self):
        user = User.objects.create_user(username='portal_user', password='Password123!')
        cat = Category.objects.create(name='Hardware')
        t1 = Ticket.objects.create(
            title='Broken Keyboard',
            description='Spacebar stuck',
            category=cat,
            reporter=user,
            location='Lab 1',
            status=TicketStatus.OPEN
        )
        t2 = Ticket.objects.create(
            title='Monitor Flickering',
            description='Screen goes black intermittently',
            category=cat,
            reporter=user,
            location='Lab 1',
            status=TicketStatus.RESOLVED
        )

        self.client.login(username='portal_user', password='Password123!')
        res = self.client.get(reverse('tickets:my_tickets'))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'Broken Keyboard')
        self.assertContains(res, 'Monitor Flickering')
        self.assertContains(res, 'ticket-process-stepper')
        self.assertContains(res, 'Submitted')


        # Filter by status=open
        res_open = self.client.get(reverse('tickets:my_tickets') + '?status=open')
        self.assertEqual(res_open.status_code, 200)
        self.assertContains(res_open, 'Broken Keyboard')
        self.assertNotContains(res_open, 'Monitor Flickering')

    def test_admin_can_edit_ticket_location_and_details(self):
        self.client.login(username='admin_builder', password='Password123!')
        cat = Category.objects.create(name='Software')
        user = User.objects.create_user(username='sw_user', password='Password123!')
        ticket = Ticket.objects.create(
            title='Compiler error',
            description='GCC missing',
            category=cat,
            reporter=user,
            location='Lab 4'
        )
        # Admin can access edit form
        res = self.client.get(reverse('tickets:edit', kwargs={'pk': ticket.pk}))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'Edit Issue #')
        self.assertContains(res, 'Campus Location / Room / Lab')

        # Admin posts updated location and details
        post_data = {
            'title': 'Compiler error in Lab 2',
            'description': 'GCC compiler missing on Ubuntu machines',
            'category': cat.pk,
            'urgency': 'high',
            'location': 'Hostel Block B - Room 304',
            'status': 'in_progress',
        }
        res_post = self.client.post(reverse('tickets:edit', kwargs={'pk': ticket.pk}), post_data)
        self.assertEqual(res_post.status_code, 302)
        self.assertIn(reverse('tickets:detail', kwargs={'pk': ticket.pk}), res_post.url)

        # Verify ticket was updated in database
        ticket.refresh_from_db()
        self.assertEqual(ticket.location, 'Hostel Block B - Room 304')
        self.assertEqual(ticket.urgency, 'high')

        # Verify audit history was recorded for location change
        history_item = TicketHistory.objects.filter(ticket=ticket, field_name='Location').first()
        self.assertIsNotNone(history_item)
        self.assertEqual(history_item.old_value, 'Lab 4')
        self.assertEqual(history_item.new_value, 'Hostel Block B - Room 304')

    def test_normal_user_cannot_access_ticket_edit(self):
        user = User.objects.create_user(username='unauthorized_editor', password='Password123!')
        user.profile.role = UserRole.NORMAL_USER
        user.profile.save()
        cat = Category.objects.create(name='General')
        ticket = Ticket.objects.create(title='Net', reporter=user, category=cat, location='Lab 1')

        self.client.login(username='unauthorized_editor', password='Password123!')
        res = self.client.get(reverse('tickets:edit', kwargs={'pk': ticket.pk}))
        self.assertEqual(res.status_code, 302)
        self.assertIn(reverse('tickets:detail', kwargs={'pk': ticket.pk}), res.url)

    def test_user_home_portal_options(self):
        user = User.objects.create_user(username='homepage_user', password='Password123!')
        user.profile.role = UserRole.NORMAL_USER
        user.profile.save()

        self.client.login(username='homepage_user', password='Password123!')
        res = self.client.get(reverse('accounts:user_dashboard'))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'Report an Issue')
        self.assertContains(res, 'Service Catalog')
        self.assertContains(res, 'My Tickets & History')
        self.assertContains(res, 'portal-cards-grid')

    def test_user_service_catalog_view(self):
        user = User.objects.create_user(username='cat_user', password='Password123!')
        user.profile.role = UserRole.NORMAL_USER
        user.profile.save()

        self.client.login(username='cat_user', password='Password123!')
        res = self.client.get(reverse('tickets:user_catalog'))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'IT Service Catalog')


from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.exceptions import ValidationError
from tickets.forms import TicketCreateForm

class SecurityAndConcurrencyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='sec_user', password='Password123!')
        self.category = Category.objects.create(name='Hardware')
        self.ticket = Ticket.objects.create(
            title='Test Ticket',
            description='Testing security',
            category=self.category,
            reporter=self.user,
            location='Lab 1'
        )

    def test_comment_attachment_rejects_dangerous_extensions(self):
        """Comment attachment should reject executables and scripts"""
        bad_file = SimpleUploadedFile("malware.exe", b"binary content", content_type="application/octet-stream")
        comment = TicketComment(
            ticket=self.ticket,
            author=self.user,
            content="Check this tool",
            attachment=bad_file
        )
        with self.assertRaises(ValidationError):
            comment.clean()

    def test_comment_attachment_accepts_valid_extensions(self):
        """Comment attachment should allow genuine verified raster images"""
        import io
        from PIL import Image
        buf = io.BytesIO()
        Image.new('RGB', (4, 4), color=(10, 90, 20)).save(buf, format='PNG')
        good_img = SimpleUploadedFile("screenshot.png", buf.getvalue(), content_type="image/png")
        comment = TicketComment(
            ticket=self.ticket,
            author=self.user,
            content="Screenshot of error",
            attachment=good_img
        )
        comment.clean()  # Should not raise
        comment.save()
        self.assertIsNotNone(comment.pk)

    def test_ticket_form_rejects_non_image_extension_with_form_error(self):
        """Ticket creation form should reject non-image attachments gracefully without 500 error"""
        pdf_file = SimpleUploadedFile("doc.pdf", b"%PDF-1.4 dummy", content_type="application/pdf")
        form = TicketCreateForm(
            data={
                'title': 'Broken Printer',
                'description': 'Needs toner',
                'urgency': TicketUrgency.MEDIUM,
                'location': 'Staff room'
            },
            files={'attachment': pdf_file}
        )
        self.assertFalse(form.is_valid())
        self.assertIn('attachment', form.errors)
        self.assertIn('File type \'.pdf\' is not allowed', form.errors['attachment'][0])

    def test_ticket_number_generation_sequential_and_unique(self):
        """Sequential ticket number generation should produce unique incrementing numbers"""
        t1 = Ticket.objects.create(title='T1', category=self.category, reporter=self.user, location='L1')
        t2 = Ticket.objects.create(title='T2', category=self.category, reporter=self.user, location='L2')
        t3 = Ticket.objects.create(title='T3', category=self.category, reporter=self.user, location='L3')
        self.assertTrue(t1.ticket_number < t2.ticket_number < t3.ticket_number)
        self.assertEqual(len({t1.ticket_number, t2.ticket_number, t3.ticket_number}), 3)


class SolutionHubTests(TestCase):
    def setUp(self):
        self.client = Client()

        # Admin user
        self.admin = User.objects.create_superuser(
            username='admin_solutions',
            email='admin_sol@siet.edu.in',
            password='Password123!'
        )
        self.admin.profile.role = UserRole.ADMIN
        self.admin.profile.save()

        # Normal user
        self.user = User.objects.create_user(
            username='student_user',
            email='student@siet.edu.in',
            password='Password123!'
        )
        self.user.profile.role = UserRole.NORMAL_USER
        self.user.profile.save()

        # Technician user
        self.tech = User.objects.create_user(
            username='tech_solutions',
            email='tech_sol@siet.edu.in',
            password='Password123!'
        )
        self.tech.profile.role = UserRole.TECHNICIAN
        self.tech.profile.save()

        # Seed test solutions
        self.wifi_sol = SolutionArticle.objects.create(
            title="Wi-Fi Reconnecting or Weak Signal",
            target_category=TargetCategory.WIFI_LAN,
            summary="Fix device repeatedly disconnecting from SIET_Campus_WiFi.",
            symptoms="Frequent disconnection\nRandomized MAC address issue\nObtaining IP address loop",
            solution_steps="1. Open Wi-Fi settings.\n2. Tap SIET_Campus_WiFi.\n3. Change MAC to Phone/Device MAC.",
            verification_checklist="Can you open siet.ac.in?\nDo you see a valid 10.10.x.x IP address?",
            helpful_count=5,
            is_active=True,
            order=1
        )

        self.seb_sol = SolutionArticle.objects.create(
            title="Safe Exam Browser (SEB) Red Screen Lockout",
            target_category=TargetCategory.SEB,
            summary="Resolve prohibited background process warnings during exams.",
            symptoms="Red screen with process warning\nAnyDesk or Discord detected",
            solution_steps="1. Press Ctrl+Alt+Del or Exit SEB.\n2. Open Task Manager.\n3. End Discord and AnyDesk.",
            verification_checklist="Task manager shows zero forbidden background tools\nSEB starts normally",
            helpful_count=2,
            is_active=True,
            order=2
        )

        self.inactive_sol = SolutionArticle.objects.create(
            title="Draft Solution Not Ready",
            target_category=TargetCategory.GENERAL,
            summary="Work in progress guide.",
            solution_steps="Under construction",
            is_active=False,
            order=99
        )

    def test_solution_article_helpers(self):
        """Model parsing methods should correctly split lines and return lists"""
        symptoms = self.wifi_sol.get_symptoms_list()
        self.assertEqual(len(symptoms), 3)
        self.assertIn("Randomized MAC address issue", symptoms)

        steps = self.wifi_sol.get_solution_steps_list()
        self.assertEqual(len(steps), 3)
        self.assertTrue(steps[0].startswith("1."))

        checklist = self.wifi_sol.get_checklist_list()
        self.assertEqual(len(checklist), 2)

        self.assertEqual(self.wifi_sol.category_badge_class(), "badge-wifi")
        self.assertEqual(self.seb_sol.category_badge_class(), "badge-seb")

    def test_solutions_list_view_displays_active_solutions(self):
        """Solutions list should show active guides and hide inactive ones for regular users"""
        self.client.login(username='student_user', password='Password123!')
        response = self.client.get(reverse('tickets:solutions'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Wi-Fi Reconnecting or Weak Signal")
        self.assertContains(response, "Safe Exam Browser (SEB) Red Screen Lockout")
        self.assertNotContains(response, "Draft Solution Not Ready")

    def test_solutions_list_category_filter(self):
        """Filtering by category=WIFI_LAN should only show Wi-Fi / LAN solutions"""
        self.client.login(username='student_user', password='Password123!')
        response = self.client.get(reverse('tickets:solutions') + '?category=WIFI_LAN')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Wi-Fi Reconnecting or Weak Signal")
        self.assertNotContains(response, "Safe Exam Browser (SEB) Red Screen Lockout")

        # Now test SEB filter
        response_seb = self.client.get(reverse('tickets:solutions') + '?category=SEB')
        self.assertEqual(response_seb.status_code, 200)
        self.assertContains(response_seb, "Safe Exam Browser (SEB) Red Screen Lockout")
        self.assertNotContains(response_seb, "Wi-Fi Reconnecting or Weak Signal")

    def test_solutions_list_search_query(self):
        """Search query should match title, summary, or symptoms"""
        self.client.login(username='student_user', password='Password123!')
        response = self.client.get(reverse('tickets:solutions') + '?q=Randomized')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Wi-Fi Reconnecting or Weak Signal")
        self.assertNotContains(response, "Safe Exam Browser (SEB) Red Screen Lockout")

    def test_solution_feedback_ajax(self):
        """POST to solution feedback should increment helpful_count and return JSON"""
        self.client.login(username='student_user', password='Password123!')
        url = reverse('tickets:solution_feedback', kwargs={'pk': self.wifi_sol.pk})
        response = self.client.post(url, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data.get('success'))
        self.assertEqual(data.get('helpful_count'), 6)

        self.wifi_sol.refresh_from_db()
        self.assertEqual(self.wifi_sol.helpful_count, 6)

    def test_admin_solutions_access_control(self):
        """Regular user cannot access admin solutions manager"""
        self.client.login(username='student_user', password='Password123!')
        response = self.client.get(reverse('tickets:admin_solutions'))
        # Should redirect to user dashboard
        self.assertEqual(response.status_code, 302)

        # Admin user can access
        self.client.login(username='admin_solutions', password='Password123!')
        response_admin = self.client.get(reverse('tickets:admin_solutions'))
        self.assertEqual(response_admin.status_code, 200)
        self.assertContains(response_admin, "Solutions & Quick-Fixes Manager")

    def test_admin_solutions_crud(self):
        """Admin can create, toggle active state, and delete solution articles"""
        self.client.login(username='admin_solutions', password='Password123!')

        # 1. Create new article
        create_response = self.client.post(reverse('tickets:admin_solutions'), {
            'action': 'create',
            'title': 'Wired LAN Cable Loose Connection',
            'target_category': TargetCategory.WIFI_LAN,
            'summary': 'Fix RJ45 jack clip loose.',
            'symptoms': 'Network cable unplugged notification\nFlashing orange LED',
            'solution_steps': '1. Check RJ45 clip.\n2. Push firmly until click sound.',
            'verification_checklist': 'Link light turns solid green\nInternet connected',
            'order': 3,
            'is_active': 'on'
        })
        self.assertEqual(create_response.status_code, 302)
        new_article = SolutionArticle.objects.filter(title='Wired LAN Cable Loose Connection').first()
        self.assertIsNotNone(new_article)
        self.assertTrue(new_article.is_active)

        # 2. Toggle active state
        toggle_response = self.client.post(reverse('tickets:admin_solutions'), {
            'action': 'toggle_active',
            'solution_id': new_article.pk
        })
        self.assertEqual(toggle_response.status_code, 302)
        new_article.refresh_from_db()
        self.assertFalse(new_article.is_active)

        # 3. Edit article
        edit_url = reverse('tickets:admin_solution_edit', kwargs={'pk': new_article.pk})
        edit_response = self.client.post(edit_url, {
            'title': 'Wired LAN Cable Updated Guide',
            'target_category': TargetCategory.WIFI_LAN,
            'summary': 'Updated RJ45 guide.',
            'symptoms': 'New symptoms',
            'solution_steps': '1. Step one\n2. Step two',
            'verification_checklist': 'Check one',
            'order': 4,
            'is_active': 'on'
        })
        self.assertEqual(edit_response.status_code, 302)
        new_article.refresh_from_db()
        self.assertEqual(new_article.title, 'Wired LAN Cable Updated Guide')
        self.assertTrue(new_article.is_active)

        # 4. Delete article
        del_response = self.client.post(reverse('tickets:admin_solutions'), {
            'action': 'delete',
            'solution_id': new_article.pk
        })
        self.assertEqual(del_response.status_code, 302)
        self.assertFalse(SolutionArticle.objects.filter(pk=new_article.pk).exists())

    def test_technician_can_access_solutions_manager(self):
        """Technician account can access Solutions Manager dashboard"""
        self.client.login(username='tech_solutions', password='Password123!')
        response = self.client.get(reverse('tickets:admin_solutions'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Solutions & Quick-Fixes Manager")
        self.assertContains(response, "Publish New Solution Guide")

    def test_technician_can_create_and_edit_solution(self):
        """Technician account can publish a new solution and edit existing solutions"""
        self.client.login(username='tech_solutions', password='Password123!')

        # Create solution as technician
        create_resp = self.client.post(reverse('tickets:admin_solutions'), {
            'action': 'create',
            'title': 'Technician Fixed Wi-Fi Roaming Guide',
            'target_category': TargetCategory.WIFI_LAN,
            'summary': 'AP roaming configuration instructions.',
            'symptoms': 'Device sticks to far away AP',
            'solution_steps': '1. Turn Wi-Fi off and on.\n2. Reconnect to nearest AP.',
            'verification_checklist': 'Connected to AP with > -65 dBm signal',
            'order': 5,
            'is_active': 'on'
        })
        self.assertEqual(create_resp.status_code, 302)
        article = SolutionArticle.objects.filter(title='Technician Fixed Wi-Fi Roaming Guide').first()
        self.assertIsNotNone(article)

        # Edit solution as technician
        edit_url = reverse('tickets:admin_solution_edit', kwargs={'pk': article.pk})
        edit_resp = self.client.post(edit_url, {
            'title': 'Technician Fixed Wi-Fi Roaming Guide (Updated)',
            'target_category': TargetCategory.WIFI_LAN,
            'summary': 'Updated roaming guide.',
            'symptoms': 'Device sticks to far away AP',
            'solution_steps': '1. Turn Wi-Fi off and on.\n2. Reconnect to nearest AP.\n3. Forget other SSIDs.',
            'verification_checklist': 'Signal is strong',
            'order': 5,
            'is_active': 'on'
        })
        self.assertEqual(edit_resp.status_code, 302)
        article.refresh_from_db()
        self.assertEqual(article.title, 'Technician Fixed Wi-Fi Roaming Guide (Updated)')

    def test_solutions_list_management_buttons_visibility(self):
        """Technicians and admins see the '+ Create & Manage Solutions' button and 'Edit' button; normal users do not"""
        # 1. Normal user does NOT see management buttons
        self.client.login(username='student_user', password='Password123!')
        user_resp = self.client.get(reverse('tickets:solutions'))
        self.assertEqual(user_resp.status_code, 200)
        self.assertNotContains(user_resp, "+ Create & Manage Solutions")
        self.assertNotContains(user_resp, reverse('tickets:admin_solutions'))

        # 2. Technician sees management button and edit action
        self.client.login(username='tech_solutions', password='Password123!')
        tech_resp = self.client.get(reverse('tickets:solutions'))
        self.assertEqual(tech_resp.status_code, 200)
        self.assertContains(tech_resp, "+ Create & Manage Solutions")
        self.assertContains(tech_resp, reverse('tickets:admin_solution_edit', kwargs={'pk': self.wifi_sol.pk}))

        # 3. Admin sees management button and edit action
        self.client.login(username='admin_solutions', password='Password123!')
        admin_resp = self.client.get(reverse('tickets:solutions'))
        self.assertEqual(admin_resp.status_code, 200)
        self.assertContains(admin_resp, "+ Create & Manage Solutions")
        self.assertContains(admin_resp, reverse('tickets:admin_solution_edit', kwargs={'pk': self.wifi_sol.pk}))

    def test_location_condition_technician_group_routing(self):
        """Tickets matching a location condition route to the dedicated location technician"""
        from accounts.models import TechnicianGroup

        # 1. Create Hostel Tech & Group
        hostel_tech = User.objects.create_user(username='hostel_tech_specialist', password='Password123!')
        hostel_tech.profile.role = UserRole.TECHNICIAN
        hostel_tech.profile.save()
        hostel_grp = TechnicianGroup.objects.create(
            name='Hostel Support Team Alpha',
            location_condition='Hostel, Boys Hostel',
            max_tickets_per_tech=5
        )
        hostel_grp.technicians.add(hostel_tech)

        # 2. Create Tech Park Tech & Group
        techpark_tech = User.objects.create_user(username='techpark_tech_specialist', password='Password123!')
        techpark_tech.profile.role = UserRole.TECHNICIAN
        techpark_tech.profile.save()
        techpark_grp = TechnicianGroup.objects.create(
            name='Tech Park Team Beta',
            location_condition='Tech Park, CS Lab',
            max_tickets_per_tech=5
        )
        techpark_grp.technicians.add(techpark_tech)

        cat = Category.objects.create(name='General Hardware')
        student = User.objects.create_user(username='campus_resident', password='Password123!')

        # 3. Ticket with Hostel location hands over to Incharge Instructor (not auto-assigned to technician)
        incharge = User.objects.create_user(username='hw_incharge', email='hwincharge@siet.ac.in', password='Password123!')
        incharge.profile.role = UserRole.INSTRUCTOR
        incharge.profile.save()
        cat.incharge_instructor = incharge
        cat.save()

        ticket_hostel = Ticket.objects.create(
            title='Fan and LAN socket broken',
            description='Room socket not powering up',
            category=cat,
            reporter=student,
            location='Hostel Block C - Room 204'
        )
        assigned_incharge = ticket_hostel.assign_to_instructor()
        ticket_hostel.refresh_from_db()
        self.assertEqual(assigned_incharge, incharge)
        self.assertEqual(ticket_hostel.assigned_instructor, incharge)
        self.assertIsNone(ticket_hostel.assigned_technician)

        # 4. Incharge manually allocates the technician
        ticket_hostel.allocate_technician(hostel_tech, assigned_by=incharge)
        ticket_hostel.refresh_from_db()
        self.assertEqual(ticket_hostel.assigned_technician, hostel_tech)
        self.assertEqual(ticket_hostel.status, TicketStatus.IN_PROGRESS)


class CampusLocationAndRoutingTests(TestCase):
    def setUp(self):
        self.client = Client()

        # Admin user
        self.admin = User.objects.create_superuser(username='admin_loc', email='admin@siet.edu.in', password='Password123!')
        self.admin.profile.role = UserRole.ADMIN
        self.admin.profile.save()

        # Technicians
        self.tech_park_tech = User.objects.create_user(username='techpark_lead', password='Password123!')
        self.tech_park_tech.profile.role = UserRole.TECHNICIAN
        self.tech_park_tech.profile.save()

        self.hostel_tech = User.objects.create_user(username='hostel_lead', password='Password123!')
        self.hostel_tech.profile.role = UserRole.TECHNICIAN
        self.hostel_tech.profile.save()

        # Normal User
        self.student = User.objects.create_user(username='vlsi_student', password='Password123!')
        self.student.profile.role = UserRole.NORMAL_USER
        self.student.profile.save()

        # Campus Locations
        self.loc_tech_park = CampusLocation.objects.create(name='Tech Park', code='TECH_PARK', is_active=True)
        self.loc_hostel = CampusLocation.objects.create(name='Boys Hostel', code='BOYS_HOSTEL', is_active=True)
        self.loc_admin_block = CampusLocation.objects.create(name='Admin Block', code='ADMIN_BLOCK', is_active=True)

        # Groups with structured campus locations
        self.tp_group = TechnicianGroup.objects.create(name='Tech Park Hardware Group', max_tickets_per_tech=10)
        self.tp_group.campus_locations.add(self.loc_tech_park)
        self.tp_group.technicians.add(self.tech_park_tech)

        self.hostel_group = TechnicianGroup.objects.create(name='Hostel Facilities Group', max_tickets_per_tech=10)
        self.hostel_group.campus_locations.add(self.loc_hostel)
        self.hostel_group.technicians.add(self.hostel_tech)

        self.category = Category.objects.create(name='Lab Hardware')

    def test_admin_locations_manager_access(self):
        # Normal user cannot access locations manager
        self.client.login(username='vlsi_student', password='Password123!')
        res_user = self.client.get(reverse('tickets:admin_locations'))
        self.assertEqual(res_user.status_code, 302)

        # Admin can access
        self.client.login(username='admin_loc', password='Password123!')
        res_admin = self.client.get(reverse('tickets:admin_locations'))
        self.assertEqual(res_admin.status_code, 200)
        self.assertContains(res_admin, 'Campus Locations & Blocks')
        self.assertContains(res_admin, 'Tech Park')
        self.assertContains(res_admin, 'Boys Hostel')

    def test_admin_can_create_and_edit_campus_location(self):
        self.client.login(username='admin_loc', password='Password123!')
        
        # Create new location
        create_res = self.client.post(reverse('tickets:admin_locations'), {
            'action': 'create',
            'name': 'Mechanical Workshop Block',
            'code': 'MECH_BLOCK',
            'description': 'CNC and welding labs',
            'is_active': 'on'
        })
        self.assertEqual(create_res.status_code, 302)
        new_loc = CampusLocation.objects.filter(code='MECH_BLOCK').first()
        self.assertIsNotNone(new_loc)
        self.assertEqual(new_loc.name, 'Mechanical Workshop Block')

        # Edit location
        edit_res = self.client.post(reverse('tickets:admin_locations'), {
            'action': 'edit',
            'location_id': new_loc.id,
            'name': 'Robotics & Mechanical Block',
            'code': 'ROBOTICS_MECH',
            'description': 'Upgraded robotics hub',
            'is_active': 'on'
        })
        self.assertEqual(edit_res.status_code, 302)
        new_loc.refresh_from_db()
        self.assertEqual(new_loc.name, 'Robotics & Mechanical Block')

        # Toggle active
        toggle_res = self.client.post(reverse('tickets:admin_locations'), {
            'action': 'toggle_active',
            'location_id': new_loc.id
        })
        self.assertEqual(toggle_res.status_code, 302)
        new_loc.refresh_from_db()
        self.assertFalse(new_loc.is_active)

    def test_ticket_creation_with_campus_location_and_details_routing(self):
        self.client.login(username='vlsi_student', password='Password123!')
        
        # User reports issue at Tech Park + VLSI Lab
        post_data = {
            'title': 'Oscilloscope probe not reading',
            'description': 'Probe channel 2 is faulty',
            'category': self.category.pk,
            'urgency': 'high',
            'campus_location': self.loc_tech_park.pk,
            'location_details': 'VLSI Lab - Workbench 3',
            'facing_issue_in': ['Network Issue'],
            'problem_description': 'Probe channel 2 is faulty',
        }
        res = self.client.post(reverse('tickets:create'), post_data)
        self.assertEqual(res.status_code, 302)

        ticket = Ticket.objects.filter(reporter=self.student, title='Oscilloscope probe not reading').first()
        self.assertIsNotNone(ticket)
        self.assertEqual(ticket.campus_location, self.loc_tech_park)
        self.assertEqual(ticket.location_details, 'VLSI Lab - Workbench 3')
        self.assertEqual(ticket.location, 'Tech Park - VLSI Lab - Workbench 3')

        # Verify ticket composed location cleanly and awaits instructor allocation
        self.assertIsNone(ticket.assigned_technician)

    def test_ticket_creation_in_hostel_routes_to_hostel_group(self):
        incharge = User.objects.create_user(username='hostel_incharge', email='hostelinc@siet.ac.in', password='Password123!')
        incharge.profile.role = UserRole.INSTRUCTOR
        incharge.profile.save()
        self.category.incharge_instructor = incharge
        self.category.save()

        ticket = Ticket.objects.create(
            title='Hostel LAN dead',
            description='Port dead in room',
            category=self.category,
            reporter=self.student,
            campus_location=self.loc_hostel,
            location_details='Room 205',
        )
        ticket.assign_to_instructor()
        ticket.refresh_from_db()

        self.assertEqual(ticket.location, 'Boys Hostel - Room 205')
        self.assertEqual(ticket.assigned_instructor, incharge)
        self.assertIsNone(ticket.assigned_technician)

    def test_admin_edit_ticket_updates_campus_location(self):
        self.client.login(username='admin_loc', password='Password123!')
        ticket = Ticket.objects.create(
            title='Dean office printer jammed',
            description='Paper jam',
            category=self.category,
            reporter=self.student,
            location='Old Location',
        )

        res = self.client.post(reverse('tickets:edit', kwargs={'pk': ticket.pk}), {
            'title': 'Dean office printer jammed',
            'description': 'Paper jam',
            'category': self.category.pk,
            'urgency': 'critical',
            'campus_location': self.loc_admin_block.pk,
            'location_details': '1st Floor - Dean Chamber',
            'status': 'open',
        })
        self.assertEqual(res.status_code, 302)
        ticket.refresh_from_db()

        self.assertEqual(ticket.campus_location, self.loc_admin_block)
        self.assertEqual(ticket.location_details, '1st Floor - Dean Chamber')
        self.assertEqual(ticket.location, 'Admin Block - 1st Floor - Dean Chamber')

    def test_reporter_can_view_resolved_ticket_and_confirm_resolution(self):
        # 1. Ticket in RESOLVED state
        ticket = Ticket.objects.create(
            title='Lab 2 Switch Issue',
            description='Port disconnected',
            category=self.category,
            reporter=self.student,
            assigned_technician=self.tech_park_tech,
            status=TicketStatus.RESOLVED,
            location='Tech Park - Lab 2'
        )

        # 2. Reporter views resolved ticket (must not raise NoReverseMatch)
        self.client.login(username='vlsi_student', password='Password123!')
        detail_res = self.client.get(reverse('tickets:detail', kwargs={'pk': ticket.pk}))
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, reverse('tickets:confirm_resolution', kwargs={'pk': ticket.pk}))

        # 3. Reporter confirms resolution and closes ticket
        confirm_res = self.client.post(
            reverse('tickets:confirm_resolution', kwargs={'pk': ticket.pk}),
            {'action': 'confirm_close', 'closing_notes': 'Verified working in lab!'}
        )
        self.assertEqual(confirm_res.status_code, 302)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, TicketStatus.CLOSED)

        # Verify comment & history
        last_comment = TicketComment.objects.filter(ticket=ticket).last()
        self.assertIn('Verified working in lab!', last_comment.content)

    def test_reporter_can_reopen_resolved_ticket(self):
        ticket = Ticket.objects.create(
            title='Projector Flicker',
            description='HDMI port flickering',
            category=self.category,
            reporter=self.student,
            assigned_technician=self.tech_park_tech,
            status=TicketStatus.RESOLVED,
            location='Tech Park - Lab 2'
        )
        self.client.login(username='vlsi_student', password='Password123!')

        reopen_res = self.client.post(
            reverse('tickets:confirm_resolution', kwargs={'pk': ticket.pk}),
            {'action': 'reopen', 'reopen_reason': 'Still flickering on 1080p mode'}
        )
        self.assertEqual(reopen_res.status_code, 302)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, TicketStatus.IN_PROGRESS)

        last_comment = TicketComment.objects.filter(ticket=ticket).last()
        self.assertIn('Still flickering on 1080p mode', last_comment.content)


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class FourRoleWorkflowPrivacyAndReopenTests(TestCase):
    def setUp(self):
        from django.core import mail
        mail.outbox = []
        self.client = Client()

        self.admin = User.objects.create_superuser('admin_full', 'admin@siet.ac.in', 'Password123!', first_name='Chief', last_name='Admin')
        self.admin.profile.role = UserRole.ADMIN
        self.admin.profile.save()

        self.incharge = User.objects.create_user('net_incharge_lead', 'incharge.net@siet.ac.in', 'Password123!', first_name='Suresh', last_name='Incharge')
        self.incharge.profile.role = UserRole.INSTRUCTOR
        self.incharge.profile.save()

        self.tech = User.objects.create_user('net_field_tech', 'tech.net@siet.ac.in', 'Password123!', first_name='Karthik', last_name='Technician')
        self.tech.profile.role = UserRole.TECHNICIAN
        self.tech.profile.save()

        self.student = User.objects.create_user('secret_student_99', 'secret.stu@srishakthi.ac.in', 'Password123!', first_name='Divya', last_name='Secret')
        self.student.profile.role = UserRole.NORMAL_USER
        self.student.profile.save()

        self.category = Category.objects.create(name='Campus Network Issue', incharge_instructor=self.incharge)

    def test_end_to_end_handover_anonymity_reopen_and_reporter_only_closure(self):
        from django.core import mail
        from tickets.models import TicketNotification

        # 1. Student submits ticket -> handed over to Category Incharge by anonymized email
        self.client.login(username='secret_student_99', password='Password123!')
        res = self.client.post(reverse('tickets:create'), {
            'title': 'Wi-Fi dropping in Seminar Hall',
            'description': 'Signal disconnects every 2 minutes',
            'category': self.category.pk,
            'urgency': 'high',
            'location': 'Block A - Seminar Hall',
            'facing_issue_in': ['Network Issue'],
            'problem_description': 'Signal disconnects every 2 minutes',
        })
        self.assertEqual(res.status_code, 302)
        ticket = Ticket.objects.get(title='Wi-Fi dropping in Seminar Hall')
        self.assertEqual(ticket.assigned_instructor, self.incharge)
        self.assertIsNone(ticket.assigned_technician)

        # Verify Incharge email was sent & DOES NOT leak reporter identity
        incharge_emails = [m for m in mail.outbox if 'incharge.net@siet.ac.in' in m.to]
        self.assertEqual(len(incharge_emails), 1)
        self.assertNotIn('secret_student_99', incharge_emails[0].body)
        self.assertNotIn('secret.stu@srishakthi.ac.in', incharge_emails[0].body)
        self.assertNotIn('Divya', incharge_emails[0].body)

        # 2. Incharge views ticket -> reporter identity strictly hidden, then allocates technician
        self.client.login(username='net_incharge_lead', password='Password123!')
        inst_detail = self.client.get(reverse('tickets:detail', kwargs={'pk': ticket.pk}))
        self.assertEqual(inst_detail.status_code, 200)
        self.assertContains(inst_detail, 'Anonymous Reporter')
        self.assertNotContains(inst_detail, 'secret_student_99')
        self.assertNotContains(inst_detail, 'secret.stu@srishakthi.ac.in')

        alloc_res = self.client.post(reverse('tickets:allocate_technician', kwargs={'pk': ticket.pk}), {
            'technician': self.tech.pk,
        })
        self.assertEqual(alloc_res.status_code, 302)
        ticket.refresh_from_db()
        self.assertEqual(ticket.assigned_technician, self.tech)
        self.assertEqual(ticket.status, TicketStatus.IN_PROGRESS)

        # Verify Technician email does NOT leak reporter identity
        tech_emails = [m for m in mail.outbox if 'tech.net@siet.ac.in' in m.to]
        self.assertEqual(len(tech_emails), 1)
        self.assertNotIn('secret_student_99', tech_emails[0].body)
        self.assertNotIn('Divya', tech_emails[0].body)

        # 3. Technician views ticket -> reporter hidden; Technician CANNOT close ticket directly
        self.client.login(username='net_field_tech', password='Password123!')
        tech_detail = self.client.get(reverse('tickets:detail', kwargs={'pk': ticket.pk}))
        self.assertEqual(tech_detail.status_code, 200)
        self.assertContains(tech_detail, 'Anonymous Reporter')
        self.assertNotContains(tech_detail, 'secret_student_99')
        self.assertNotContains(tech_detail, 'secret.stu@srishakthi.ac.in')

        close_attempt = self.client.post(reverse('tickets:update_status', kwargs={'pk': ticket.pk}), {
            'status': TicketStatus.CLOSED,
            'comment': 'Trying to close directly',
        })
        self.assertEqual(close_attempt.status_code, 302)
        ticket.refresh_from_db()
        self.assertNotEqual(ticket.status, TicketStatus.CLOSED)

        # Technician marks Resolved for client confirmation
        mail.outbox = []
        resolve_res = self.client.post(reverse('tickets:update_status', kwargs={'pk': ticket.pk}), {
            'status': TicketStatus.RESOLVED,
            'comment': 'Replaced access point cable',
        })
        self.assertEqual(resolve_res.status_code, 302)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, TicketStatus.RESOLVED)

        # Resolution email to reporter must NOT leak technician or incharge name/email
        rep_emails = [m for m in mail.outbox if 'secret.stu@srishakthi.ac.in' in m.to]
        self.assertEqual(len(rep_emails), 1)
        self.assertNotIn('net_field_tech', rep_emails[0].body)
        self.assertNotIn('Karthik', rep_emails[0].body)
        self.assertNotIn('Suresh', rep_emails[0].body)

        # 4. Reporter views ticket & my_tickets -> Incharge & Technician shown as Unknown
        self.client.login(username='secret_student_99', password='Password123!')
        stu_detail = self.client.get(reverse('tickets:detail', kwargs={'pk': ticket.pk}))
        self.assertEqual(stu_detail.status_code, 200)
        self.assertNotContains(stu_detail, 'net_field_tech')
        self.assertNotContains(stu_detail, 'Karthik')
        self.assertNotContains(stu_detail, 'net_incharge_lead')
        self.assertNotContains(stu_detail, 'Suresh')

        # 5. Reporter reopens -> notifies BOTH Incharge AND Technician via email and in-app
        mail.outbox = []
        reopen_res = self.client.post(reverse('tickets:confirm_resolution', kwargs={'pk': ticket.pk}), {
            'action': 'reopen',
            'reopen_reason': 'Wi-Fi still drops during video lecture',
        })
        self.assertEqual(reopen_res.status_code, 302)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, TicketStatus.IN_PROGRESS)

        reopen_to = {addr for m in mail.outbox for addr in m.to}
        self.assertIn('incharge.net@siet.ac.in', reopen_to)
        self.assertIn('tech.net@siet.ac.in', reopen_to)
        for m in mail.outbox:
            self.assertNotIn('secret_student_99', m.body)
            self.assertNotIn('Divya', m.body)

        self.assertTrue(TicketNotification.objects.filter(recipient=self.incharge, ticket=ticket, notification_type='reopened').exists())
        self.assertTrue(TicketNotification.objects.filter(recipient=self.tech, ticket=ticket, notification_type='reopened').exists())

        # 6. Admin sees FULL identities of reporter, incharge, and technician
        self.client.login(username='admin_full', password='Password123!')
        adm_detail = self.client.get(reverse('tickets:detail', kwargs={'pk': ticket.pk}))
        self.assertEqual(adm_detail.status_code, 200)
        self.assertContains(adm_detail, 'Divya Secret')
        self.assertContains(adm_detail, 'Suresh Incharge')
        self.assertContains(adm_detail, 'Karthik Technician')

        # 7. Technician re-resolves after reopen, then Reporter confirms & closes ticket
        self.client.login(username='net_field_tech', password='Password123!')
        re_resolve = self.client.post(reverse('tickets:update_status', kwargs={'pk': ticket.pk}), {
            'status': TicketStatus.RESOLVED,
            'comment': 'Swapped PoE switch port; verified stable for 30 minutes',
        })
        self.assertEqual(re_resolve.status_code, 302)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, TicketStatus.RESOLVED)

        self.client.login(username='secret_student_99', password='Password123!')
        close_res = self.client.post(reverse('tickets:confirm_resolution', kwargs={'pk': ticket.pk}), {
            'action': 'confirm_close',
        })
        self.assertEqual(close_res.status_code, 302)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, TicketStatus.CLOSED)

    def test_zero_typing_issue_creation_with_tech_park_venue_classroom_and_admin_crud(self):
        from tickets.models import CampusSubLocation, IssuePreset

        # 1. Default seeding populates Tech Park with all Venue Booking classrooms (1A-3C)
        CampusSubLocation.ensure_default_locations_and_rooms()
        IssuePreset.ensure_default_presets()

        tech_park = CampusLocation.objects.get(name='Tech Park')
        tp_rooms = list(tech_park.sub_locations.values_list('name', flat=True))
        for code in ['1A', '1B', '1C', '1D', '2A', '2B', '2C', '2D', '3A', '3B', '3C']:
            self.assertIn(code, tp_rooms)

        room_2b = tech_park.sub_locations.get(name='2B')
        net_cat = Category.objects.get(name='Network Issue')
        net_cat.incharge_instructor = self.incharge
        net_cat.save()
        wifi_preset = IssuePreset.objects.filter(category=net_cat, is_active=True).first()
        self.assertIsNotNone(wifi_preset)

        # 2. Student submits ticket with ZERO typing (only clicks category, preset, Tech Park -> 2B, urgency)
        self.client.login(username='secret_student_99', password='Password123!')
        res = self.client.post(reverse('tickets:create'), {
            'category': net_cat.pk,
            'issue_preset': wifi_preset.pk,
            'campus_location': tech_park.pk,
            'sub_location': room_2b.pk,
            'urgency': 'high',
        })
        self.assertEqual(res.status_code, 302)

        t = Ticket.objects.filter(reporter=self.student, title=wifi_preset.title).first()
        self.assertIsNotNone(t)
        self.assertEqual(t.location, 'Tech Park - 2B')
        self.assertEqual(t.description, wifi_preset.default_description)
        self.assertEqual(t.assigned_instructor, self.incharge)

        # 3. Admin can add, edit, and remove sub-locations under Tech Park AND clickable issue options
        self.client.login(username='admin_full', password='Password123!')
        add_sub = self.client.post(reverse('tickets:admin_locations'), {
            'action': 'add_sub_location',
            'location_id': tech_park.pk,
            'sub_name': '3D',
            'sub_type': 'classroom',
        })
        self.assertEqual(add_sub.status_code, 302)
        sub_3d = CampusSubLocation.objects.get(campus_location=tech_park, name='3D')

        del_sub = self.client.post(reverse('tickets:admin_locations'), {
            'action': 'delete_sub_location',
            'sub_location_id': sub_3d.pk,
        })
        self.assertEqual(del_sub.status_code, 302)
        self.assertFalse(CampusSubLocation.objects.filter(pk=sub_3d.pk).exists())

        add_preset = self.client.post(reverse('accounts:admin_issue_presets'), {
            'action': 'add',
            'category_id': net_cat.pk,
            'title': 'DNS Login Portal Not Opening',
            'default_description': 'Captive portal login page does not load on campus Wi-Fi.',
            'default_urgency': 'high',
        })
        self.assertEqual(add_preset.status_code, 302)
        new_p = IssuePreset.objects.get(category=net_cat, title='DNS Login Portal Not Opening')

        del_preset = self.client.post(reverse('accounts:admin_issue_presets'), {
            'action': 'delete',
            'preset_id': new_p.pk,
        })
        self.assertEqual(del_preset.status_code, 302)
        self.assertFalse(IssuePreset.objects.filter(pk=new_p.pk).exists())

    def test_automatic_backend_priority_escalates_only_when_multiple_people_affected(self):
        from tickets.models import CampusSubLocation, IssuePreset
        from tickets.services import recalculate_category_priority

        CampusSubLocation.ensure_default_locations_and_rooms()
        IssuePreset.ensure_default_presets()

        tech_park = CampusLocation.objects.get(name='Tech Park')
        room_1a = CampusSubLocation.objects.get(campus_location=tech_park, name='1A')
        other_cat = Category.objects.create(name='Furniture & Seating', description='Desk / chair issues')

        # Create 4 distinct normal users
        users = [self.student]
        for idx in range(2, 5):
            u = User.objects.create_user(
                username=f'stu_impact_{idx}',
                email=f'stu_impact_{idx}@srishakthi.ac.in',
                password='Password123!',
            )
            u.profile.role = UserRole.NORMAL_USER
            u.profile.is_email_verified = True
            u.profile.save()
            users.append(u)

        # Issue page must NOT show manual urgency picker buttons to users
        self.client.login(username=self.student.username, password='Password123!')
        get_res = self.client.get(reverse('tickets:create'))
        self.assertEqual(get_res.status_code, 200)
        self.assertNotContains(get_res, 'selectUrgency(')
        self.assertContains(get_res, 'Smart Impact Priority')

        # 1) Single user tries to spoof urgency='critical' -> backend forces LOW
        self.client.post(reverse('tickets:create'), {
            'category': self.category.pk,
            'campus_location': tech_park.pk,
            'sub_location': room_1a.pk,
            'title': 'WiFi down in 1A',
            'urgency': 'critical',
        })
        t1 = Ticket.objects.filter(category=self.category, reporter=users[0]).latest('id')
        self.assertEqual(t1.urgency, TicketUrgency.LOW)

        # 2) Same user submits a duplicate ticket -> still 1 distinct person -> stays LOW (anti-spam)
        self.client.post(reverse('tickets:create'), {
            'category': self.category.pk,
            'campus_location': tech_park.pk,
            'sub_location': room_1a.pk,
            'title': 'WiFi still down in 1A',
            'urgency': 'high',
        })
        t1.refresh_from_db()
        self.assertEqual(t1.urgency, TicketUrgency.LOW)

        # 3) 2nd distinct user reports in same category -> escalates active tickets to MEDIUM
        self.client.login(username=users[1].username, password='Password123!')
        self.client.post(reverse('tickets:create'), {
            'category': self.category.pk,
            'campus_location': tech_park.pk,
            'sub_location': room_1a.pk,
            'title': 'Cannot connect to campus WiFi',
        })
        t1.refresh_from_db()
        t2 = Ticket.objects.filter(category=self.category, reporter=users[1]).latest('id')
        self.assertEqual(t1.urgency, TicketUrgency.MEDIUM)
        self.assertEqual(t2.urgency, TicketUrgency.MEDIUM)

        # Another category with only 1 user affected remains LOW
        self.client.post(reverse('tickets:create'), {
            'category': other_cat.pk,
            'campus_location': tech_park.pk,
            'sub_location': room_1a.pk,
            'title': 'Broken bench',
        })
        t_other = Ticket.objects.filter(category=other_cat).latest('id')
        self.assertEqual(t_other.urgency, TicketUrgency.LOW)

        # 4) 3rd & 4th distinct users report in Network -> escalates ALL active Network tickets to HIGH
        for u in users[2:]:
            self.client.login(username=u.username, password='Password123!')
            self.client.post(reverse('tickets:create'), {
                'category': self.category.pk,
                'campus_location': tech_park.pk,
                'sub_location': room_1a.pk,
                'title': 'Campus WiFi outage',
            })
        t1.refresh_from_db()
        t2.refresh_from_db()
        t4 = Ticket.objects.filter(category=self.category, reporter=users[3]).latest('id')
        self.assertEqual(t1.urgency, TicketUrgency.HIGH)
        self.assertEqual(t2.urgency, TicketUrgency.HIGH)
        self.assertEqual(t4.urgency, TicketUrgency.HIGH)
        self.assertTrue(TicketHistory.objects.filter(ticket=t1, field_name='Priority (Auto)').exists())

        # Unrelated category with 1 user is STILL LOW
        t_other.refresh_from_db()
        self.assertEqual(t_other.urgency, TicketUrgency.LOW)

        # 5) Once 3 users' tickets are closed, the 1 remaining active ticket de-escalates back to LOW
        Ticket.objects.filter(category=self.category, reporter__in=users[1:]).update(status=TicketStatus.CLOSED)
        recalculate_category_priority(self.category)
        t1.refresh_from_db()
        self.assertEqual(t1.urgency, TicketUrgency.LOW)


def _valid_png_upload(filename='proof.png'):
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new('RGB', (8, 8), color=(20, 100, 40)).save(buf, format='PNG')
    return SimpleUploadedFile(filename, buf.getvalue(), content_type='image/png')


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class SecurityAuditTicketsTests(TestCase):
    """Regression suite covering Critical & High security, privacy, XSS, and state-machine fixes in tickets."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.client = Client()

        self.admin = User.objects.create_superuser('audit_admin', 'audit.admin@siet.ac.in', 'AdminPass123!')
        self.admin.profile.role = UserRole.ADMIN
        self.admin.profile.save()

        self.instructor = User.objects.create_user('audit_inst', 'audit.inst@siet.ac.in', 'InstPass123!')
        self.instructor.profile.role = UserRole.INSTRUCTOR
        self.instructor.profile.save()

        self.tech = User.objects.create_user('audit_tech', 'audit.tech@siet.ac.in', 'TechPass123!')
        self.tech.profile.role = UserRole.TECHNICIAN
        self.tech.profile.save()

        self.reporter = User.objects.create_user('audit_rep', 'audit.rep@srishakthi.ac.in', 'RepPass123!')
        self.reporter.profile.role = UserRole.NORMAL_USER
        self.reporter.profile.save()

        self.outsider = User.objects.create_user('audit_other', 'audit.other@srishakthi.ac.in', 'OtherPass123!')
        self.outsider.profile.role = UserRole.NORMAL_USER
        self.outsider.profile.save()

        self.category = Category.objects.create(name='Audit Network', incharge_instructor=self.instructor)

    def test_fake_image_bytes_disguised_as_jpg_rejected(self):
        self.client.login(username='audit_rep', password='RepPass123!')
        spoofed = SimpleUploadedFile('spoofed.jpg', b'not a real jpeg payload', content_type='image/jpeg')
        res = self.client.post(reverse('tickets:create'), {
            'title': 'Spoofed upload test',
            'category': self.category.pk,
            'location': 'Block A',
            'attachment': spoofed,
        })
        self.assertEqual(res.status_code, 200)
        self.assertEqual(Ticket.objects.filter(reporter=self.reporter).count(), 0)

    def test_attachment_stored_with_uuid_and_protected_download_enforces_rbac(self):
        ticket = Ticket.objects.create(
            title='Private Evidence Ticket',
            description='Contains screenshot',
            category=self.category,
            reporter=self.reporter,
            assigned_instructor=self.instructor,
            assigned_technician=self.tech,
            location='Lab 1',
            attachment=_valid_png_upload('secret_rollno_22cs099.png'),
        )
        # Original filename containing PII must NOT be preserved in storage path
        self.assertNotIn('secret_rollno_22cs099', ticket.attachment.name)

        dl_url = reverse('tickets:ticket_attachment', kwargs={'pk': ticket.pk})

        # Unauthenticated blocked
        self.assertEqual(self.client.get(dl_url).status_code, 302)

        # Unrelated student gets 403 Forbidden
        self.client.login(username='audit_other', password='OtherPass123!')
        self.assertEqual(self.client.get(dl_url).status_code, 403)

        # Reporter gets 200 with strict defensive headers
        self.client.login(username='audit_rep', password='RepPass123!')
        res = self.client.get(dl_url)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res['X-Content-Type-Options'], 'nosniff')
        self.assertIn('attachment;', res['Content-Disposition'])
        self.assertNotIn('secret_rollno_22cs099', res['Content-Disposition'])
        self.assertEqual(res['Cache-Control'], 'private, no-store')
        res.close()

    @override_settings(USE_X_ACCEL_REDIRECT=True, X_ACCEL_REDIRECT_PREFIX='/protected-media')
    def test_attachment_x_accel_redirect_header_when_enabled(self):
        ticket = Ticket.objects.create(
            title='X-Accel Ticket',
            description='Check Nginx header',
            category=self.category,
            reporter=self.reporter,
            location='Lab 2',
            attachment=_valid_png_upload('accel.png'),
        )
        self.client.login(username='audit_rep', password='RepPass123!')
        res = self.client.get(reverse('tickets:ticket_attachment', kwargs={'pk': ticket.pk}))
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res['X-Accel-Redirect'].startswith('/protected-media/'))

    def test_seed_glpi_workflow_does_not_create_default_superuser(self):
        from django.core.management import call_command
        call_command('seed_glpi_workflow')
        self.assertFalse(User.objects.filter(username='admin').exists())

    def test_ticket_state_machine_blocks_invalid_transitions_and_demoted_tech(self):
        ticket = Ticket.objects.create(
            title='State Machine Ticket',
            description='Initial',
            category=self.category,
            reporter=self.reporter,
            assigned_instructor=self.instructor,
            assigned_technician=self.tech,
            status=TicketStatus.OPEN,
            location='Lab 1',
        )

        # Reporter CANNOT confirm_close an OPEN ticket
        self.client.login(username='audit_rep', password='RepPass123!')
        self.client.post(reverse('tickets:confirm_resolution', kwargs={'pk': ticket.pk}), {'action': 'confirm_close'})
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, TicketStatus.OPEN)

        # Tech marks RESOLVED -> Reporter closes -> Tech CANNOT modify CLOSED ticket
        self.client.login(username='audit_tech', password='TechPass123!')
        self.client.post(reverse('tickets:update_status', kwargs={'pk': ticket.pk}), {'status': TicketStatus.RESOLVED})
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, TicketStatus.RESOLVED)
        self.assertIsNotNone(ticket.resolved_at)

        self.client.login(username='audit_rep', password='RepPass123!')
        self.client.post(reverse('tickets:confirm_resolution', kwargs={'pk': ticket.pk}), {'action': 'confirm_close'})
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, TicketStatus.CLOSED)
        self.assertIsNotNone(ticket.closed_at)

        # Reporter CANNOT reopen an already CLOSED ticket
        self.client.post(reverse('tickets:confirm_resolution', kwargs={'pk': ticket.pk}), {
            'action': 'reopen',
            'reopen_reason': 'Trying to reopen closed',
        })
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, TicketStatus.CLOSED)

        # Technician CANNOT reopen or transition a CLOSED ticket
        self.client.login(username='audit_tech', password='TechPass123!')
        self.client.post(reverse('tickets:update_status', kwargs={'pk': ticket.pk}), {'status': TicketStatus.IN_PROGRESS})
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, TicketStatus.CLOSED)

        # Demoted technician CANNOT update an active ticket still referencing them
        open_ticket = Ticket.objects.create(
            title='Demoted Tech Ticket',
            description='Check demotion',
            category=self.category,
            reporter=self.reporter,
            assigned_technician=self.tech,
            status=TicketStatus.IN_PROGRESS,
            location='Lab 1',
        )
        self.tech.profile.role = UserRole.NORMAL_USER
        self.tech.profile.save()
        self.client.post(reverse('tickets:update_status', kwargs={'pk': open_ticket.pk}), {'status': TicketStatus.RESOLVED})
        open_ticket.refresh_from_db()
        self.assertEqual(open_ticket.status, TicketStatus.IN_PROGRESS)

    def test_ticket_edit_history_masks_staff_usernames_from_reporter(self):
        ticket = Ticket.objects.create(
            title='Privacy History Ticket',
            description='Check masking',
            category=self.category,
            reporter=self.reporter,
            location='Lab 3',
        )
        self.client.login(username='audit_admin', password='AdminPass123!')
        self.client.post(reverse('tickets:edit', kwargs={'pk': ticket.pk}), {
            'title': 'Privacy History Ticket',
            'description': 'Check masking',
            'category': self.category.pk,
            'urgency': TicketUrgency.MEDIUM,
            'location': 'Lab 3',
            'status': TicketStatus.IN_PROGRESS,
            'assigned_instructor': self.instructor.pk,
            'assigned_technician': self.tech.pk,
        })

        # Reporter viewing ticket detail must NEVER see technician or instructor usernames in audit history
        self.client.login(username='audit_rep', password='RepPass123!')
        res = self.client.get(reverse('tickets:detail', kwargs={'pk': ticket.pk}))
        self.assertEqual(res.status_code, 200)
        self.assertNotContains(res, 'audit_tech')
        self.assertNotContains(res, 'audit_inst')

    def test_admin_manual_urgency_override_locked_and_optimistic_lock(self):
        from tickets.services import recalculate_category_priority
        ticket = Ticket.objects.create(
            title='Manual Priority Ticket',
            description='Critical VIP room',
            category=self.category,
            reporter=self.reporter,
            urgency=TicketUrgency.LOW,
            location='Seminar Hall',
        )
        self.client.login(username='audit_admin', password='AdminPass123!')

        # Stale expected_updated_at must reject overwrite
        stale_res = self.client.post(reverse('tickets:edit', kwargs={'pk': ticket.pk}), {
            'expected_updated_at': '2000-01-01T00:00:00+00:00',
            'title': 'Stale Overwrite Attempt',
            'description': 'Critical VIP room',
            'category': self.category.pk,
            'urgency': TicketUrgency.CRITICAL,
            'location': 'Seminar Hall',
            'status': TicketStatus.OPEN,
        })
        self.assertEqual(stale_res.status_code, 302)
        ticket.refresh_from_db()
        self.assertEqual(ticket.title, 'Manual Priority Ticket')

        # Valid admin override locks urgency against automatic downgrade
        ok_res = self.client.post(reverse('tickets:edit', kwargs={'pk': ticket.pk}), {
            'expected_updated_at': ticket.updated_at.isoformat(),
            'title': 'Manual Priority Ticket',
            'description': 'Critical VIP room',
            'category': self.category.pk,
            'urgency': TicketUrgency.CRITICAL,
            'location': 'Seminar Hall',
            'status': TicketStatus.OPEN,
        })
        self.assertEqual(ok_res.status_code, 302)
        ticket.refresh_from_db()
        self.assertTrue(ticket.is_urgency_locked)
        self.assertEqual(ticket.urgency, TicketUrgency.CRITICAL)

        recalculate_category_priority(self.category)
        ticket.refresh_from_db()
        self.assertEqual(ticket.urgency, TicketUrgency.CRITICAL)

    def test_ticket_bulk_queryset_delete_raises_permission_denied(self):
        from django.core.exceptions import PermissionDenied
        Ticket.objects.create(title='Immutable Ticket', category=self.category, reporter=self.reporter, location='Lab 1')
        with self.assertRaises(PermissionDenied):
            Ticket.objects.all().delete()

    def test_open_redirect_blocked_on_allocate_and_notifications_clear(self):
        ticket = Ticket.objects.create(
            title='Redirect Guard Ticket',
            category=self.category,
            reporter=self.reporter,
            assigned_instructor=self.instructor,
            location='Lab 1',
        )
        self.client.login(username='audit_inst', password='InstPass123!')
        res = self.client.post(reverse('tickets:allocate_technician', kwargs={'pk': ticket.pk}), {
            'technician': self.tech.pk,
            'next': '//evil.example.com/phish',
        })
        self.assertEqual(res.status_code, 302)
        self.assertNotIn('evil.example.com', res.url)

        res_notif = self.client.post(
            reverse('tickets:notifications_clear'),
            HTTP_REFERER='https://evil.example.com/phish',
        )
        self.assertEqual(res_notif.status_code, 302)
        self.assertNotIn('evil.example.com', res_notif.url)

    def test_xss_escaping_in_ticket_create_form_builder_and_admin_solutions(self):
        Category.objects.create(name='Net </script><tag>', description='Test escaping')
        SolutionArticle.objects.create(
            title="Wi-Fi 'quoted' guide",
            summary='Summary',
            solution_steps='Step 1',
            is_active=True,
        )

        self.client.login(username='audit_admin', password='AdminPass123!')
        res_create = self.client.get(reverse('tickets:create'))
        self.assertEqual(res_create.status_code, 200)
        # json_script safely unicode-escapes '</script>' as '\u003C/script\u003E'
        self.assertNotContains(res_create, '</script><tag>')

        res_sol = self.client.get(reverse('tickets:admin_solutions'))
        self.assertEqual(res_sol.status_code, 200)
        # escapejs encodes single quote as \u0027 so inline confirm() cannot break out
        self.assertContains(res_sol, '\\u0027quoted\\u0027')

    def test_conditional_dynamic_field_hidden_values_stripped_and_idempotency(self):
        from tickets.models import IssueFormField
        IssueFormField.objects.create(
            label='Primary Choice',
            field_key='primary_choice',
            field_type='radio',
            options=['Alpha', 'Beta'],
            condition_type='always',
            is_active=True,
            order=1,
        )
        IssueFormField.objects.create(
            label='Beta Only Secret',
            field_key='beta_only',
            field_type='text',
            condition_type='visible_if',
            condition_field_key='primary_choice',
            condition_operator='equals',
            condition_value='Beta',
            is_active=True,
            order=2,
        )

        self.client.login(username='audit_rep', password='RepPass123!')
        idem_key = 'fixed-test-idempotency-uuid-001'
        payload = {
            'idempotency_key': idem_key,
            'category': self.category.pk,
            'title': 'Conditional Test',
            'location': 'Lab 1',
            'primary_choice': 'Alpha',
            'beta_only': 'Injected Hidden Answer',
        }
        res1 = self.client.post(reverse('tickets:create'), payload)
        self.assertEqual(res1.status_code, 302)
        # Second submit with identical idempotency key must NOT create a duplicate ticket
        res2 = self.client.post(reverse('tickets:create'), payload)
        self.assertEqual(res2.status_code, 302)

        tickets = Ticket.objects.filter(reporter=self.reporter, title='Conditional Test')
        self.assertEqual(tickets.count(), 1)
        self.assertNotIn('Beta Only Secret', tickets.first().custom_answers)









