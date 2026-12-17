from datetime import datetime, timedelta
from django import forms
from django.utils import timezone
from .models import MAX_ADVANCE_BOOKING_DAYS, MAX_SLOT_DURATION_HOURS, Venue, VenueBooking


class VenueBookingForm(forms.ModelForm):
    class Meta:
        model = VenueBooking
        fields = ('venue', 'booking_date', 'start_time', 'end_time', 'purpose')
        widgets = {
            'booking_date': forms.DateInput(attrs={'type': 'date'}),
            'start_time': forms.TimeInput(attrs={'type': 'time'}),
            'end_time': forms.TimeInput(attrs={'type': 'time'}),
            'purpose': forms.TextInput(attrs={'placeholder': 'e.g., Guest Lecture, Project Review, Placement Training'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['venue'].queryset = Venue.objects.filter(is_active=True).order_by('order', 'code')
        self.fields['venue'].empty_label = '-- Select Venue (1A - 3C) --'
        if not self.is_bound and not self.initial.get('booking_date'):
            self.initial['booking_date'] = timezone.localdate()

    def clean_booking_date(self):
        dt = self.cleaned_data.get('booking_date')
        today = timezone.localdate()
        if dt and dt < today:
            raise forms.ValidationError('Cannot book a venue for a past date.')
        if dt and dt > today + timedelta(days=MAX_ADVANCE_BOOKING_DAYS):
            raise forms.ValidationError(f'Venues can only be booked up to {MAX_ADVANCE_BOOKING_DAYS} days in advance.')
        return dt

    def clean_purpose(self):
        purpose = (self.cleaned_data.get('purpose') or '').strip()
        if len(purpose) < 3:
            raise forms.ValidationError('Please describe the purpose (at least 3 characters).')
        return purpose

    def clean(self):
        cleaned = super().clean()
        booking_date = cleaned.get('booking_date')
        start_time = cleaned.get('start_time')
        end_time = cleaned.get('end_time')

        if booking_date and start_time and end_time:
            if end_time <= start_time:
                self.add_error('end_time', 'End time must be later than start time.')
            else:
                duration = datetime.combine(booking_date, end_time) - datetime.combine(booking_date, start_time)
                if duration > timedelta(hours=MAX_SLOT_DURATION_HOURS):
                    self.add_error('end_time', f'A single venue reservation cannot exceed {MAX_SLOT_DURATION_HOURS} hours.')

            now_local = timezone.localtime()
            if booking_date == now_local.date() and start_time < now_local.time().replace(second=0, microsecond=0):
                self.add_error('start_time', 'Cannot book a time slot that has already started today.')

        return cleaned
