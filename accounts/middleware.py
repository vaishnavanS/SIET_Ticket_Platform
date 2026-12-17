import logging
from django.contrib import messages
from django.contrib.auth import logout
from django.shortcuts import redirect

logger = logging.getLogger('accounts')


class ActiveAccountMiddleware:
    """
    Enforces account activation and suspension status on every authenticated
    request across all apps (accounts, tickets, bookings, reports), and
    pre-populates user.profile in a single lookup to avoid repeated queries.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, 'user', None)
        if user and user.is_authenticated:
            # Avoid looping on logout/login endpoints
            path = request.path or ''
            if not path.startswith('/accounts/logout') and not path.startswith('/accounts/login'):
                profile = None
                try:
                    profile = user.profile
                except Exception:
                    profile = None

                is_valid = (
                    user.is_active
                    and profile is not None
                    and profile.is_active
                    and not profile.is_suspended
                )
                if not is_valid:
                    logger.warning(
                        "Terminating active session for inactive/suspended user '%s' on %s",
                        user.username,
                        path,
                    )
                    logout(request)
                    messages.error(
                        request,
                        'Your account is inactive or suspended. Please contact an administrator.',
                        fail_silently=True,
                    )
                    return redirect('accounts:login')

        return self.get_response(request)
