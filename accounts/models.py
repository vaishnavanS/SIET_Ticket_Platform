from django.db import models, transaction
from django.db.models import Q
from django.contrib.auth.models import User
from django.core.validators import MinLengthValidator
from django.utils import timezone
from .crypto import EncryptedCharField

class UserRole(models.TextChoices):
    """User role choices"""
    ADMIN = 'admin', 'Admin'
    INSTRUCTOR = 'instructor', 'Instructor'
    TECHNICIAN = 'technician', 'Technician'
    NORMAL_USER = 'normal_user', 'Normal User'


class AccountType(models.TextChoices):
    """Domain-derived institutional account classification"""
    STUDENT = 'student', 'Student'
    TEACHER = 'teacher', 'Teacher'
    STAFF = 'staff', 'Staff'


class UserProfile(models.Model):
    """Extended user profile with role and metadata"""
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')
    role = models.CharField(max_length=20, choices=UserRole.choices, default=UserRole.NORMAL_USER)
    account_type = models.CharField(max_length=20, choices=AccountType.choices, default=AccountType.STUDENT)
    is_active = models.BooleanField(default=True)
    is_suspended = models.BooleanField(default=False)
    max_active_tickets = models.IntegerField(default=8, help_text="Maximum active tickets allowed for technician")
    phone_number = models.CharField(max_length=20, blank=True, default='')
    department = models.CharField(max_length=100, blank=True, default='')
    is_email_verified = models.BooleanField(default=False)
    requires_email_verification = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def is_admin_role(self):
        return self.role == UserRole.ADMIN or self.user.is_staff

    @property
    def is_instructor_role(self):
        return self.role == UserRole.INSTRUCTOR

    @property
    def is_technician_role(self):
        return self.role == UserRole.TECHNICIAN

    @property
    def is_normal_role(self):
        return self.role == UserRole.NORMAL_USER
    
    def get_initials(self):
        if self.user.first_name and self.user.last_name:
            return f"{self.user.first_name[0]}{self.user.last_name[0]}".upper()
        elif self.user.first_name:
            return self.user.first_name[:2].upper()
        return self.user.username[:2].upper()

    def __str__(self):
        return f"{self.user.username} ({self.get_role_display()})"
    
    class Meta:
        verbose_name_plural = "User Profiles"
        indexes = [
            models.Index(fields=['role', 'is_active', 'is_suspended'], name='idx_profile_role_active'),
        ]


class TechnicianGroup(models.Model):
    """Group of technicians for categorized issue assignment"""
    name = models.CharField(max_length=100, unique=True)
    description = models.TextField(blank=True)
    max_tickets_per_tech = models.IntegerField(default=8, help_text="Max tickets per technician in this group")
    location_condition = models.CharField(
        max_length=255, 
        blank=True, 
        default='', 
        help_text="Comma-separated campus location keywords, e.g. 'Hostel, Boys Hostel' or 'Tech Park, Lab'"
    )
    campus_locations = models.ManyToManyField('tickets.CampusLocation', related_name='technician_groups', blank=True)
    technicians = models.ManyToManyField(User, related_name='technician_groups', blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    def __str__(self):
        return self.name

    def matches_location(self, location_str, campus_loc=None):
        """Check if this group matches the specified ticket campus location or keyword"""
        if campus_loc and self.campus_locations.filter(pk=campus_loc.pk).exists():
            return True
        if location_str:
            loc_str = location_str.lower()
            for cl in self.campus_locations.all():
                if cl.name.lower() in loc_str:
                    return True
            if self.location_condition:
                keywords = [k.strip().lower() for k in self.location_condition.split(',') if k.strip()]
                for kw in keywords:
                    if kw in loc_str:
                        return True
        return False
    
    def get_available_technician(self):
        """
        Get the technician in this group with the lowest active ticket count.
        Uses transaction and row-level locking to prevent concurrent duplicate assignment.
        Returns None if all technicians are at max capacity.
        """
        from tickets.models import Ticket
        
        with transaction.atomic():
            available_techs = []
            tech_qs = self.technicians.select_for_update().filter(
                profile__is_active=True, profile__is_suspended=False
            ).select_related('profile')

            for tech in tech_qs:
                active_count = Ticket.objects.filter(
                    assigned_technician=tech,
                    status__in=['open', 'in_progress']
                ).count()
                
                max_allowed = tech.profile.max_active_tickets if hasattr(tech, 'profile') else self.max_tickets_per_tech
                
                if active_count < max_allowed:
                    available_techs.append((tech, active_count))
            
            if available_techs:
                # Sort by active count and return the one with least tickets
                available_techs.sort(key=lambda x: x[1])
                return available_techs[0][0]
            
            return None
    
    class Meta:
        ordering = ['name']


class SiteEmailSetting(models.Model):
    """System-wide email and SMTP configuration managed by Administrator"""
    site_name = models.CharField(max_length=100, default='SIET Helpdesk')
    from_email = models.EmailField(default='helpdesk@siet.edu.in', help_text="Default From email address")
    site_url = models.CharField(max_length=255, blank=True, default='', help_text="LAN or Public Base URL (e.g. http://10.10.10.141:8000). Auto-detects LAN IP if left blank.")
    smtp_backend = models.CharField(
        max_length=50,
        choices=[
            ('smtp', 'Live SMTP (Sends real emails)'),
            ('console', 'Console / Development (Outputs to server log)'),
        ],
        default='console',
        help_text="Choose Live SMTP to send real emails to inboxes, or Console for dev/testing"
    )
    smtp_host = models.CharField(max_length=255, default='smtp.gmail.com', blank=True)
    smtp_port = models.IntegerField(default=587)
    smtp_use_tls = models.BooleanField(default=True, help_text="Use TLS (typically port 587)")
    smtp_use_ssl = models.BooleanField(default=False, help_text="Use SSL (typically port 465)")
    smtp_user = models.CharField(max_length=255, blank=True, default='')
    smtp_password = EncryptedCharField(max_length=512, blank=True, default='', help_text="SMTP App Password (encrypted at rest)")
    updated_at = models.DateTimeField(auto_now=True)

    @classmethod
    def get_setting(cls):
        obj, _ = cls.objects.get_or_create(id=1)
        return obj

    def __str__(self):
        return f"{self.site_name} Email Config ({self.from_email})"

    class Meta:
        verbose_name = "Site Email Configuration"


class EmailQueue(models.Model):
    """
    Queue table for asynchronous email dispatch.
    Decouples HTTP requests from external SMTP network latency so Gunicorn workers never block.
    """
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        SENDING = 'sending', 'Sending'
        SENT = 'sent', 'Sent'
        FAILED = 'failed', 'Failed'

    recipient_email = models.EmailField(db_index=True)
    recipient_name = models.CharField(max_length=150, blank=True, default='')
    subject = models.CharField(max_length=255)
    body = models.TextField()
    html_message = models.TextField(blank=True, default='')
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True)
    attempts = models.PositiveIntegerField(default=0)
    max_attempts = models.PositiveIntegerField(default=3)
    error_message = models.TextField(blank=True, default='')
    notification_type = models.CharField(max_length=50, blank=True, default='general', db_index=True)
    ticket = models.ForeignKey(
        'tickets.Ticket',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='queued_emails',
        help_text="Optional associated ticket"
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    locked_at = models.DateTimeField(null=True, blank=True)
    next_retry_at = models.DateTimeField(null=True, blank=True, db_index=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['created_at']
        verbose_name = "Queued Email"
        verbose_name_plural = "Queued Emails"
        indexes = [
            models.Index(fields=['status', 'created_at'], name='idx_emailq_status_created'),
            models.Index(
                fields=['created_at'],
                condition=Q(status='pending'),
                name='idx_emailq_pending_created',
            ),
        ]

    def __str__(self):
        return f"[{self.status.upper()}] {self.subject} -> {self.recipient_email}"



