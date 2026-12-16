from django.db import models
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError


DEFAULT_VENUES = [
    ('1A', 'Classroom 1A', '1st Floor'),
    ('1B', 'Classroom 1B', '1st Floor'),
    ('1C', 'Classroom 1C', '1st Floor'),
    ('1D', 'Classroom 1D', '1st Floor'),
    ('2A', 'Classroom 2A', '2nd Floor'),
    ('2B', 'Classroom 2B', '2nd Floor'),
    ('2C', 'Classroom 2C', '2nd Floor'),
    ('2D', 'Classroom 2D', '2nd Floor'),
    ('3A', 'Classroom 3A', '3rd Floor'),
    ('3B', 'Classroom 3B', '3rd Floor'),
    ('3C', 'Classroom 3C', '3rd Floor'),
]


class Venue(models.Model):
    """Campus classrooms / halls available for staff booking (1A-3C)."""
    code = models.CharField(max_length=10, unique=True)
    name = models.CharField(max_length=80)
    floor = models.CharField(max_length=40, blank=True, default='')
    is_active = models.BooleanField(default=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['order', 'code']

    def __str__(self):
        return f"{self.code} ({self.name})"

    @classmethod
    def ensure_default_venues(cls):
        for idx, (code, name, floor) in enumerate(DEFAULT_VENUES, start=1):
            cls.objects.get_or_create(
                code=code,
                defaults={'name': name, 'floor': floor, 'order': idx, 'is_active': True},
            )


class VenueBooking(models.Model):
    """Classroom / hall reservation made by @siet.ac.in staff accounts."""

    class Status(models.TextChoices):
        CONFIRMED = 'confirmed', 'Booked'
        CANCELLED = 'cancelled', 'Cancelled'

    venue = models.ForeignKey(Venue, on_delete=models.PROTECT, related_name='bookings')
    booked_by = models.ForeignKey(User, on_delete=models.CASCADE, related_name='venue_bookings')
    booking_date = models.DateField()
    start_time = models.TimeField()
    end_time = models.TimeField()
    purpose = models.CharField(max_length=300)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.CONFIRMED)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['booking_date', 'start_time', 'venue__code']
        indexes = [
            models.Index(fields=['venue', 'booking_date', 'status']),
            models.Index(fields=['booking_date', 'status']),
            models.Index(fields=['booked_by', 'booking_date']),
        ]

    def __str__(self):
        return f"{self.venue.code} on {self.booking_date} ({self.start_time.strftime('%H:%M')}-{self.end_time.strftime('%H:%M')})"

    def find_conflict(self):
        if not (self.venue_id and self.booking_date and self.start_time and self.end_time):
            return None
        qs = VenueBooking.objects.select_related('booked_by', 'booked_by__profile').filter(
            venue_id=self.venue_id,
            booking_date=self.booking_date,
            status=self.Status.CONFIRMED,
            start_time__lt=self.end_time,
            end_time__gt=self.start_time,
        )
        if self.pk:
            qs = qs.exclude(pk=self.pk)
        return qs.first()

    def clean(self):
        if not (self.purpose or '').strip():
            raise ValidationError({'purpose': 'Please enter the purpose for booking this venue.'})
        if self.start_time and self.end_time and self.end_time <= self.start_time:
            raise ValidationError({'end_time': 'End time must be later than start time.'})
        if self.status == self.Status.CONFIRMED:
            conflict = self.find_conflict()
            if conflict:
                booker = conflict.booked_by.get_full_name() or conflict.booked_by.username
                slot = f"{conflict.start_time.strftime('%I:%M %p')} - {conflict.end_time.strftime('%I:%M %p')}"
                raise ValidationError(
                    f"Venue {self.venue.code} is already booked on {self.booking_date.strftime('%b %d, %Y')} "
                    f"from {slot} by {booker} ({conflict.booked_by.email or conflict.booked_by.username}) "
                    f"for: {conflict.purpose}"
                )
