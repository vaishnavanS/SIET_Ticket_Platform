from django import forms
from django.utils import timezone
from .models import Venue, VenueBooking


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
        if dt and dt < timezone.localdate():
            raise forms.ValidationError('Cannot book a venue for a past date.')
        return dt

    def clean_purpose(self):
        purpose = (self.cleaned_data.get('purpose') or '').strip()
        if len(purpose) < 3:
            raise forms.ValidationError('Please describe the purpose (at least 3 characters).')
        return purpose
