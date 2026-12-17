from datetime import date as date_cls
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods

from accounts.context_processors import can_use_venues, is_active_admin
from .forms import VenueBookingForm
from .models import Venue, VenueBooking


def staff_venue_required(view_func):
    """Restrict venue booking exclusively to verified @siet.ac.in staff accounts and active administrators."""
    @login_required(login_url='accounts:login')
    @wraps(view_func)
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


def _safe_redirect(request, candidate_url, fallback_name):
    if candidate_url and url_has_allowed_host_and_scheme(
        url=candidate_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return redirect(candidate_url)
    return redirect(fallback_name)


@staff_venue_required
@require_http_methods(['GET', 'POST'])
def venue_booking_index(request):
    if not Venue.objects.exists():
        Venue.ensure_default_venues()

    if request.method == 'POST':
        selected_date = _parse_selected_date(request.POST.get('booking_date') or request.GET.get('date'))
    else:
        selected_date = _parse_selected_date(request.GET.get('date'))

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
                    # Lock active venue row to serialize overlapping reservation checks atomically
                    venue_locked = Venue.objects.select_for_update().filter(
                        pk=form.cleaned_data['venue'].pk,
                        is_active=True,
                    ).first()
                    if not venue_locked:
                        raise ValidationError('This venue is currently unavailable for booking.')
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
                return redirect(f"{reverse('bookings:index')}?date={booking.booking_date.isoformat()}")
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
            except IntegrityError:
                messages.error(request, 'This venue slot could not be reserved due to a conflicting update. Please retry.')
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

    is_admin = is_active_admin(request.user)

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
    if not Venue.objects.exists():
        Venue.ensure_default_venues()

    today = timezone.localdate()
    is_admin = is_active_admin(request.user)
    scope = request.GET.get('scope', 'mine')

    if is_admin and scope == 'all':
        qs = VenueBooking.objects.select_related('venue', 'booked_by', 'booked_by__profile').order_by('-booking_date', 'start_time')
    else:
        scope = 'mine'
        qs = VenueBooking.objects.filter(booked_by=request.user).select_related('venue', 'booked_by', 'booked_by__profile').order_by('-booking_date', 'start_time')

    upcoming = qs.filter(booking_date__gte=today, status=VenueBooking.Status.CONFIRMED)
    past_or_cancelled = qs.filter(
        Q(booking_date__lt=today) | ~Q(status=VenueBooking.Status.CONFIRMED)
    )[:40]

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
    is_admin = is_active_admin(request.user)
    now_local = timezone.localtime()
    today = now_local.date()

    with transaction.atomic():
        booking = get_object_or_404(
            VenueBooking.objects.select_for_update(of=('self',)).select_related('venue', 'booked_by'),
            pk=pk,
        )
        if booking.booked_by_id != request.user.id and not is_admin:
            messages.error(request, 'You can only cancel your own venue bookings.')
            return redirect('bookings:my_bookings')

        if booking.status == VenueBooking.Status.CANCELLED:
            messages.info(request, f"Booking for Venue {booking.venue.code} is already cancelled.")
            return _safe_redirect(request, request.POST.get('next') or request.META.get('HTTP_REFERER'), 'bookings:my_bookings')

        has_ended = (
            booking.booking_date < today
            or (booking.booking_date == today and booking.end_time <= now_local.time())
        )
        if has_ended and not is_admin:
            messages.error(request, 'Completed or past venue bookings cannot be cancelled.')
            return redirect('bookings:my_bookings')

        booking.status = VenueBooking.Status.CANCELLED
        booking.save(update_fields=['status', 'updated_at'])

    messages.success(request, f"Booking for Venue {booking.venue.code} on {booking.booking_date.strftime('%b %d, %Y')} was cancelled.")
    return _safe_redirect(request, request.POST.get('next') or request.META.get('HTTP_REFERER'), 'bookings:my_bookings')
