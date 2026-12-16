from django.db import models


class ReportRecipient(models.Model):
    """Executive / Chairman recipients for scheduled morning and evening analytics emails."""
    name = models.CharField(max_length=120)
    designation = models.CharField(max_length=120, blank=True, default='Chairman')
    email = models.EmailField(unique=True)
    receive_morning = models.BooleanField(default=True, help_text='Previous day analytics summary (Morning dispatch)')
    receive_evening = models.BooleanField(default=True, help_text='Current day analytics summary (Evening dispatch)')
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name', 'email']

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
    summary_data = models.JSONField(default=dict, blank=True)
    dispatched_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-dispatched_at']

    def __str__(self):
        return f"{self.get_period_display()} - {self.report_date} ({self.recipients_count} recipients)"
