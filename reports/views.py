from django.contrib import messages
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from accounts.views import admin_required
from .models import ReportDispatchLog, ReportRecipient
from .services import build_daily_analytics, dispatch_daily_report


def _parse_int(raw):
    text = str(raw or '').strip()
    return int(text) if text.isdigit() else None


@admin_required
@require_http_methods(['GET', 'POST'])
def report_recipients(request):
    if request.method == 'POST':
        action = request.POST.get('action', 'add')

        if action == 'add':
            name = (request.POST.get('name') or '').strip()[:120]
            designation = (request.POST.get('designation') or 'Management').strip()[:120]
            email = (request.POST.get('email') or '').strip().lower()
            receive_morning = ('receive_morning' in request.POST)
            receive_evening = ('receive_evening' in request.POST)

            if not name or not email:
                messages.error(request, 'Please provide both recipient name and email address.')
            elif not (receive_morning or receive_evening):
                messages.error(request, 'Please enable at least one schedule (Morning or Evening).')
            else:
                try:
                    validate_email(email)
                except ValidationError:
                    messages.error(request, 'Please enter a valid email address.')
                    return redirect('reports:recipients')

                if ReportRecipient.objects.filter(email__iexact=email).exists():
                    messages.error(request, f"Recipient '{email}' is already in the report list.")
                else:
                    try:
                        ReportRecipient.objects.create(
                            name=name,
                            designation=designation,
                            email=email,
                            receive_morning=receive_morning,
                            receive_evening=receive_evening,
                            is_active=True,
                        )
                        messages.success(request, f"Added '{name}' ({email}) to daily analytics reports.")
                    except IntegrityError:
                        messages.error(request, f"Recipient '{email}' is already in the report list.")
            return redirect('reports:recipients')

        elif action == 'toggle':
            rec_id = _parse_int(request.POST.get('recipient_id'))
            if not rec_id:
                messages.error(request, 'Invalid recipient ID.')
                return redirect('reports:recipients')
            rec = get_object_or_404(ReportRecipient, pk=rec_id)
            rec.is_active = not rec.is_active
            rec.save(update_fields=['is_active', 'updated_at'])
            messages.success(request, f"Recipient '{rec.name}' is now {'active' if rec.is_active else 'paused'}.")
            return redirect('reports:recipients')

        elif action == 'delete':
            rec_id = _parse_int(request.POST.get('recipient_id'))
            if not rec_id:
                messages.error(request, 'Invalid recipient ID.')
                return redirect('reports:recipients')
            rec = get_object_or_404(ReportRecipient, pk=rec_id)
            label = rec.name
            rec.delete()
            messages.success(request, f"Removed '{label}' from daily analytics reports.")
            return redirect('reports:recipients')

        elif action in ('dispatch_morning', 'dispatch_evening'):
            period = 'morning' if action == 'dispatch_morning' else 'evening'
            cooldown_key = f"report_manual_dispatch:{period}"
            if not cache.add(cooldown_key, True, timeout=60):
                messages.warning(
                    request,
                    f"A {period} report was just queued moments ago. Please wait 1 minute before triggering another dispatch.",
                )
                return redirect('reports:recipients')

            # Queue asynchronously without blocking the Gunicorn web worker on external SMTP
            result = dispatch_daily_report(period=period, send_now=False, is_manual=True)
            if result['queued'] == 0:
                cache.delete(cooldown_key)
                messages.warning(request, f"No active recipients are enabled for the {period} report.")
            else:
                messages.success(
                    request,
                    f"{period.title()} analytics report queued for {result['queued']} recipient(s) for background delivery.",
                )
            return redirect('reports:recipients')

    morning_preview = build_daily_analytics(period='morning')
    shared_live = {
        'tickets_need_to_be_solved': morning_preview['tickets_need_to_be_solved'],
        'awaiting_user_confirmation': morning_preview['awaiting_user_confirmation'],
        'overdue_48h_count': morning_preview['overdue_48h_count'],
        'overdue_48h_tickets': morning_preview['overdue_48h_tickets'],
    }
    evening_preview = build_daily_analytics(period='evening', shared_live=shared_live)
    recipients = ReportRecipient.objects.all()
    logs = ReportDispatchLog.objects.all()[:12]

    return render(request, 'reports/recipients.html', {
        'recipients': recipients,
        'logs': logs,
        'morning_preview': morning_preview,
        'evening_preview': evening_preview,
    })
