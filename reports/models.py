from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower


class ReportRecipient(models.Model):
    """Executive / Management recipients for scheduled morning and evening analytics emails."""
    name = models.CharField(max_length=120)
    designation = models.CharField(max_length=120, blank=True, default='Management')
    email = models.EmailField(unique=True)
    receive_morning = models.BooleanField(default=True, help_text='Previous day analytics summary (Morning dispatch)')
    receive_evening = models.BooleanField(default=True, help_text='Current day analytics summary (Evening dispatch)')
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name', 'email']
        constraints = [
            models.UniqueConstraint(Lower('email'), name='uniq_report_recipient_email_ci'),
        ]
        indexes = [
            models.Index(fields=['is_active', 'receive_morning', 'receive_evening'], name='idx_report_recip_sched'),
        ]

    def save(self, *args, **kwargs):
        if self.email:
            self.email = self.email.strip().lower()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name} ({self.designation}) <{self.email}>"


class ReportDispatchLog(models.Model):
    """Audit log of morning and evening executive reports dispatched."""

    class Period(models.TextChoices):
        MORNING = 'morning', 'Morning (Previous Day Report)'
        EVENING = 'evening', 'Evening (Current Day Report)'

    period = models.CharField(max_length=20, choices=Period.choices)
    report_date = models.DateField()
    recipients_count = models.PositiveIntegerField(default=0)
    is_manual = models.BooleanField(
        default=False,
        help_text='True when triggered manually from the Admin UI; False for scheduled cron runs.',
    )
    summary_data = models.JSONField(default=dict, blank=True)
    dispatched_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-dispatched_at']
        constraints = [
            models.UniqueConstraint(
                fields=['period', 'report_date'],
                condition=Q(is_manual=False),
                name='uniq_scheduled_report_period_date',
            ),
        ]
        indexes = [
            models.Index(fields=['-dispatched_at'], name='idx_report_log_dispatched'),
        ]

    def __str__(self):
        return f"{self.get_period_display()} - {self.report_date} ({self.recipients_count} recipients)"
