from datetime import date as date_cls
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_http_methods
from django.contrib import messages
from django.db import transaction
from django.core.exceptions import ValidationError
from django.utils import timezone
from accounts.context_processors import can_use_venues
from accounts.models import UserRole
from .models import Venue, VenueBooking
from .forms import VenueBookingForm


def staff_venue_required(view_func):
    """Restrict venue booking exclusively to @siet.ac.in staff accounts and administrators."""
    @login_required(login_url='accounts:login')
    def wrapped(request, *args, **kwargs):
        if not can_use_venues(request.user):
            messages.error(request, 'Venue booking is restricted to SIET staff accounts (@siet.ac.in).')
            return redirect('accounts:dashboard')
        return view_func(request, *args, **kwargs)
    return wrapped


def _parse_selected_date(raw):
    if raw:
        try:
            return date_cls.fromisoformat(raw.strip())
        except ValueError:
            pass
    return timezone.localdate()


@staff_venue_required
@require_http_methods(['GET', 'POST'])
def venue_booking_index(request):
    Venue.ensure_default_venues()
    selected_date = _parse_selected_date(request.GET.get('date') or request.POST.get('booking_date'))
    preselected_venue = request.GET.get('venue', '').strip().upper()

    initial = {'booking_date': selected_date}
    if preselected_venue:
        v_obj = Venue.objects.filter(code__iexact=preselected_venue, is_active=True).first()
        if v_obj:
            initial['venue'] = v_obj.pk

    if request.method == 'POST':
        form = VenueBookingForm(request.POST)
        if form.is_valid():
            try:
                with transaction.atomic():
                    # Lock venue row to prevent concurrent double-booking under campus load
                    venue_locked = Venue.objects.select_for_update().get(pk=form.cleaned_data['venue'].pk)
                    booking = form.save(commit=False)
                    booking.venue = venue_locked
                    booking.booked_by = request.user
                    booking.status = VenueBooking.Status.CONFIRMED
                    booking.full_clean()
                    booking.save()
                messages.success(
                    request,
                    f"Venue {booking.venue.code} booked for {booking.booking_date.strftime('%b %d, %Y')} "
                    f"({booking.start_time.strftime('%I:%M %p')} - {booking.end_time.strftime('%I:%M %p')})."
                )
                return redirect(f"/venues/?date={booking.booking_date.isoformat()}")
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
    else:
        form = VenueBookingForm(initial=initial)

    venues = list(Venue.objects.filter(is_active=True).order_by('order', 'code'))
    day_bookings = list(
        VenueBooking.objects.filter(
            booking_date=selected_date,
            status=VenueBooking.Status.CONFIRMED,
        ).select_related('venue', 'booked_by', 'booked_by__profile').order_by('start_time')
    )

    bookings_by_venue = {}
    for b in day_bookings:
        bookings_by_venue.setdefault(b.venue_id, []).append(b)

    venue_cards = []
    for v in venues:
        v_bookings = bookings_by_venue.get(v.id, [])
        venue_cards.append({
            'venue': v,
            'bookings': v_bookings,
            'is_booked': len(v_bookings) > 0,
        })

    is_admin = request.user.is_staff or (hasattr(request.user, 'profile') and request.user.profile.role == UserRole.ADMIN)

    return render(request, 'bookings/venue_index.html', {
        'form': form,
        'selected_date': selected_date,
        'today': timezone.localdate(),
        'venue_cards': venue_cards,
        'day_bookings': day_bookings,
        'total_venues': len(venues),
        'booked_venues_count': sum(1 for c in venue_cards if c['is_booked']),
        'available_venues_count': sum(1 for c in venue_cards if not c['is_booked']),
        'is_admin': is_admin,
    })


@staff_venue_required
def my_bookings(request):
    Venue.ensure_default_venues()
    today = timezone.localdate()
    is_admin = request.user.is_staff or (hasattr(request.user, 'profile') and request.user.profile.role == UserRole.ADMIN)
    scope = request.GET.get('scope', 'mine')

    if is_admin and scope == 'all':
        qs = VenueBooking.objects.select_related('venue', 'booked_by', 'booked_by__profile').order_by('-booking_date', 'start_time')
    else:
        scope = 'mine'
        qs = VenueBooking.objects.filter(booked_by=request.user).select_related('venue', 'booked_by', 'booked_by__profile').order_by('-booking_date', 'start_time')

    upcoming = qs.filter(booking_date__gte=today, status=VenueBooking.Status.CONFIRMED)
    past_or_cancelled = qs.exclude(pk__in=upcoming.values_list('pk', flat=True))[:40]

    return render(request, 'bookings/my_bookings.html', {
        'upcoming': upcoming,
        'past_or_cancelled': past_or_cancelled,
        'scope': scope,
        'is_admin': is_admin,
        'today': today,
    })


@staff_venue_required
@require_http_methods(['POST'])
def cancel_booking(request, pk):
    booking = get_object_or_404(VenueBooking.objects.select_related('venue', 'booked_by'), pk=pk)
    is_admin = request.user.is_staff or (hasattr(request.user, 'profile') and request.user.profile.role == UserRole.ADMIN)
    if booking.booked_by_id != request.user.id and not is_admin:
        messages.error(request, 'You can only cancel your own venue bookings.')
        return redirect('bookings:my_bookings')

    booking.status = VenueBooking.Status.CANCELLED
    booking.save(update_fields=['status', 'updated_at'])
    messages.success(request, f"Booking for Venue {booking.venue.code} on {booking.booking_date.strftime('%b %d, %Y')} was cancelled.")
    next_url = request.POST.get('next') or request.META.get('HTTP_REFERER')
    if next_url and next_url.startswith('/'):
        return redirect(next_url)
    return redirect('bookings:my_bookings')
