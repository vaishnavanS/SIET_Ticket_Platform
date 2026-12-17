from django.shortcuts import render, redirect, get_object_or_404
from django.views.decorators.http import require_http_methods
from django.contrib import messages
from accounts.views import admin_required
from .models import ReportRecipient, ReportDispatchLog
from .services import build_daily_analytics, dispatch_daily_report


@admin_required
@require_http_methods(['GET', 'POST'])
def report_recipients(request):
    if request.method == 'POST':
        action = request.POST.get('action', 'add')

        if action == 'add':
            name = (request.POST.get('name') or '').strip()
            designation = (request.POST.get('designation') or 'Management').strip()
            email = (request.POST.get('email') or '').strip().lower()
            receive_morning = ('receive_morning' in request.POST)
            receive_evening = ('receive_evening' in request.POST)

            if not name or not email:
                messages.error(request, 'Please provide both recipient name and email address.')
            elif ReportRecipient.objects.filter(email__iexact=email).exists():
                messages.error(request, f"Recipient '{email}' is already in the report list.")
            else:
                ReportRecipient.objects.create(
                    name=name,
                    designation=designation,
                    email=email,
                    receive_morning=receive_morning,
                    receive_evening=receive_evening,
                    is_active=True,
                )
                messages.success(request, f"Added '{name}' ({email}) to daily analytics reports.")
            return redirect('reports:recipients')

        elif action == 'toggle':
            rec = get_object_or_404(ReportRecipient, pk=request.POST.get('recipient_id'))
            rec.is_active = not rec.is_active
            rec.save(update_fields=['is_active', 'updated_at'])
            messages.success(request, f"Recipient '{rec.name}' is now {'active' if rec.is_active else 'paused'}.")
            return redirect('reports:recipients')

        elif action == 'delete':
            rec = get_object_or_404(ReportRecipient, pk=request.POST.get('recipient_id'))
            label = rec.name
            rec.delete()
            messages.success(request, f"Removed '{label}' from daily analytics reports.")
            return redirect('reports:recipients')

        elif action in ('dispatch_morning', 'dispatch_evening'):
            period = 'morning' if action == 'dispatch_morning' else 'evening'
            result = dispatch_daily_report(period=period, send_now=True)
            if result['queued'] == 0:
                messages.warning(request, f"No active recipients are enabled for the {period} report.")
            else:
                messages.success(
                    request,
                    f"{period.title()} analytics report queued for {result['queued']} recipient(s) ({result['sent']} sent)."
                )
            return redirect('reports:recipients')

    morning_preview = build_daily_analytics(period='morning')
    evening_preview = build_daily_analytics(period='evening')
    recipients = ReportRecipient.objects.all()
    logs = ReportDispatchLog.objects.all()[:12]

    return render(request, 'reports/recipients.html', {
        'recipients': recipients,
        'logs': logs,
        'morning_preview': morning_preview,
        'evening_preview': evening_preview,
    })
