from django import forms
from django.contrib import admin
from .models import UserProfile, SiteEmailSetting, EmailQueue


class SiteEmailSettingAdminForm(forms.ModelForm):
    smtp_password = forms.CharField(
        required=False,
        widget=forms.PasswordInput(render_value=False, attrs={'placeholder': 'Leave blank to keep existing password'}),
        help_text="Stored encrypted at rest. Leave blank to keep existing password.",
    )

    class Meta:
        model = SiteEmailSetting
        fields = '__all__'

    def clean_smtp_password(self):
        new_pwd = self.cleaned_data.get('smtp_password')
        if not new_pwd and self.instance and self.instance.pk:
            return self.instance.smtp_password
        return new_pwd or ''


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'role', 'account_type', 'is_active', 'is_suspended', 'max_active_tickets', 'created_at')
    list_filter = ('role', 'account_type', 'is_active', 'is_suspended', 'created_at')
    list_select_related = ('user',)
    search_fields = ('user__username', 'user__email', 'user__first_name', 'user__last_name')
    readonly_fields = ('created_at', 'updated_at')
    fieldsets = (
        ('User Info', {'fields': ('user', 'role', 'account_type')}),
        ('Status', {'fields': ('is_active', 'is_suspended', 'is_email_verified', 'requires_email_verification')}),
        ('Settings', {'fields': ('max_active_tickets',)}),
        ('Timestamps', {'fields': ('created_at', 'updated_at'), 'classes': ('collapse',)}),
    )


@admin.register(SiteEmailSetting)
class SiteEmailSettingAdmin(admin.ModelAdmin):
    form = SiteEmailSettingAdminForm
    list_display = ('site_name', 'from_email', 'smtp_backend', 'smtp_host', 'smtp_port', 'smtp_use_tls', 'updated_at')
    readonly_fields = ('updated_at',)

    def has_add_permission(self, request):
        return not SiteEmailSetting.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(EmailQueue)
class EmailQueueAdmin(admin.ModelAdmin):
    list_display = ('id', 'recipient_email', 'subject', 'status', 'attempts', 'notification_type', 'created_at', 'sent_at')
    list_filter = ('status', 'notification_type', 'created_at')
    list_select_related = ('ticket',)
    search_fields = ('recipient_email', 'recipient_name', 'subject', 'error_message')
    readonly_fields = ('body', 'html_message', 'created_at', 'locked_at', 'next_retry_at', 'sent_at')
    actions = ['retry_failed_emails']

    def retry_failed_emails(self, request, queryset):
        count = queryset.filter(status=EmailQueue.Status.FAILED).update(
            status=EmailQueue.Status.PENDING,
            attempts=0,
            locked_at=None,
            next_retry_at=None,
        )
        self.message_user(request, f"Marked {count} failed email(s) for retry.")
    retry_failed_emails.short_description = "Retry selected failed emails"
