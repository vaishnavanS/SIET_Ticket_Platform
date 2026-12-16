from django.contrib import admin
from .models import ReportRecipient, ReportDispatchLog


@admin.register(ReportRecipient)
class ReportRecipientAdmin(admin.ModelAdmin):
    list_display = ('name', 'designation', 'email', 'receive_morning', 'receive_evening', 'is_active')
    list_filter = ('receive_morning', 'receive_evening', 'is_active')
    search_fields = ('name', 'email', 'designation')


@admin.register(ReportDispatchLog)
class ReportDispatchLogAdmin(admin.ModelAdmin):
    list_display = ('period', 'report_date', 'recipients_count', 'dispatched_at')
    list_filter = ('period', 'report_date')
