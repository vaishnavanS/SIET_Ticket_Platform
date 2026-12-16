from datetime import timedelta, time
from django.test import TestCase, Client
from django.urls import reverse
from django.contrib.auth.models import User
from django.utils import timezone
from accounts.models import UserRole, AccountType
from .models import Venue, VenueBooking


class VenueBookingTests(TestCase):
    def setUp(self):
        Venue.ensure_default_venues()
        self.client = Client()
        self.staff1 = User.objects.create_user(
            username='prof_arun', email='arun@siet.ac.in', password='Password123!',
            first_name='Arun', last_name='Kumar',
        )
        self.staff1.profile.role = UserRole.NORMAL_USER
        self.staff1.profile.account_type = AccountType.TEACHER
        self.staff1.profile.department = 'CSE'
        self.staff1.profile.save()

        self.staff2 = User.objects.create_user(
            username='prof_meera', email='meera@siet.ac.in', password='Password123!',
            first_name='Meera', last_name='Nair',
        )
        self.staff2.profile.role = UserRole.NORMAL_USER
        self.staff2.profile.account_type = AccountType.TEACHER
        self.staff2.profile.save()

        self.student = User.objects.create_user(
            username='stu_7140', email='7140@srishakthi.ac.in', password='Password123!',
        )
        self.student.profile.role = UserRole.NORMAL_USER
        self.student.profile.account_type = AccountType.STUDENT
        self.student.profile.save()

    def test_all_eleven_default_venues_exist(self):
        codes = list(Venue.objects.order_by('order').values_list('code', flat=True))
        self.assertEqual(codes, ['1A', '1B', '1C', '1D', '2A', '2B', '2C', '2D', '3A', '3B', '3C'])

    def test_student_cannot_access_venue_booking(self):
        self.client.login(username='stu_7140', password='Password123!')
        res = self.client.get(reverse('bookings:index'))
        self.assertEqual(res.status_code, 302)

    def test_staff_can_book_and_overlapping_booking_shows_details(self):
        tomorrow = timezone.localdate() + timedelta(days=1)
        venue_1a = Venue.objects.get(code='1A')

        self.client.login(username='prof_arun', password='Password123!')
        res = self.client.post(reverse('bookings:index'), {
            'venue': venue_1a.pk,
            'booking_date': tomorrow.isoformat(),
            'start_time': '09:00',
            'end_time': '11:00',
            'purpose': 'AI Workshop for Final Years',
        })
        self.assertEqual(res.status_code, 302)
        self.assertEqual(VenueBooking.objects.filter(venue=venue_1a, booking_date=tomorrow).count(), 1)

        # Second staff views that date and sees already booked + booker details + timing + purpose
        self.client.login(username='prof_meera', password='Password123!')
        view_res = self.client.get(reverse('bookings:index') + f'?date={tomorrow.isoformat()}')
        self.assertEqual(view_res.status_code, 200)
        self.assertContains(view_res, 'Already Booked')
        self.assertContains(view_res, 'Arun Kumar')
        self.assertContains(view_res, 'AI Workshop for Final Years')

        # Overlapping booking on same hall must be blocked
        conflict_res = self.client.post(reverse('bookings:index'), {
            'venue': venue_1a.pk,
            'booking_date': tomorrow.isoformat(),
            'start_time': '10:00',
            'end_time': '12:00',
            'purpose': 'Department Meeting',
        })
        self.assertEqual(conflict_res.status_code, 200)
        self.assertContains(conflict_res, 'already booked')
        self.assertEqual(VenueBooking.objects.filter(venue=venue_1a, booking_date=tomorrow).count(), 1)

        # Non-overlapping slot on same hall succeeds
        ok_res = self.client.post(reverse('bookings:index'), {
            'venue': venue_1a.pk,
            'booking_date': tomorrow.isoformat(),
            'start_time': '11:00',
            'end_time': '12:30',
            'purpose': 'Department Meeting',
        })
        self.assertEqual(ok_res.status_code, 302)
        self.assertEqual(VenueBooking.objects.filter(venue=venue_1a, booking_date=tomorrow).count(), 2)
