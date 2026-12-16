from django.contrib import admin
from .models import Venue, VenueBooking


@admin.register(Venue)
class VenueAdmin(admin.ModelAdmin):
    list_display = ('code', 'name', 'floor', 'is_active', 'order')
    list_filter = ('floor', 'is_active')
    search_fields = ('code', 'name')


@admin.register(VenueBooking)
class VenueBookingAdmin(admin.ModelAdmin):
    list_display = ('venue', 'booking_date', 'start_time', 'end_time', 'booked_by', 'purpose', 'status')
    list_filter = ('status', 'booking_date', 'venue')
    search_fields = ('venue__code', 'booked_by__username', 'booked_by__email', 'purpose')
