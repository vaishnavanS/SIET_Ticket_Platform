from django.db import models, transaction, IntegrityError, connection
from django.db.models import Q, Max
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError, PermissionDenied
from django.utils import timezone
from datetime import timedelta
import os
from .uploads import (
    ticket_attachment_upload_to,
    comment_attachment_upload_to,
    is_fresh_upload,
    validate_image_upload,
)

class TicketStatus(models.TextChoices):
    """Status choices for tickets"""
    OPEN = 'open', 'Open'
    IN_PROGRESS = 'in_progress', 'In Progress'
    RESOLVED = 'resolved', 'Resolved'
    CLOSED = 'closed', 'Closed'


class TicketUrgency(models.TextChoices):
    """Urgency level choices"""
    LOW = 'low', 'Low'
    MEDIUM = 'medium', 'Medium'
    HIGH = 'high', 'High'
    CRITICAL = 'critical', 'Critical'


class Category(models.Model):
    """Issue categories (admin-editable)"""
    name = models.CharField(max_length=100, unique=True)
    description = models.TextField(blank=True)
    incharge_instructor = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='incharge_categories',
        limit_choices_to={'profile__role': 'instructor'},
        help_text="Instructor / Incharge account that receives issues in this category and allocates technicians",
    )
    assigned_group = models.ForeignKey('accounts.TechnicianGroup', on_delete=models.SET_NULL, 
                                       null=True, blank=True, related_name='categories')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    def __str__(self):
        return self.name
    
    class Meta:
        verbose_name_plural = "Categories"
class CampusLocation(models.Model):
    """Admin-managed campus locations / buildings / blocks"""
    name = models.CharField(max_length=100, unique=True, help_text="e.g. Admin Block, Tech Park, Academic Block, Boys Hostel")
    code = models.CharField(max_length=30, blank=True, default='', help_text="Short identifier e.g. TECH_PARK, ADMIN_BLOCK")
    description = models.TextField(blank=True, default='', help_text="Description of this campus zone")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = "Campus Locations"
        ordering = ['name']

    def __str__(self):
        return self.name


class CampusSubLocation(models.Model):
    """Admin-managed classrooms, labs, and rooms nested under a CampusLocation (e.g., 1A-3C under Tech Park)."""

    class SubType(models.TextChoices):
        CLASSROOM = 'classroom', 'Classroom'
        LAB = 'lab', 'Lab'
        HALL = 'hall', 'Seminar / Hall'
        OFFICE = 'office', 'Office'
        HOSTEL = 'hostel', 'Hostel Wing / Room'
        OTHER = 'other', 'Other'

    campus_location = models.ForeignKey(CampusLocation, on_delete=models.PROTECT, related_name='sub_locations')
    name = models.CharField(max_length=120, help_text="e.g. 1A, 1B, 2C, VLSI Lab, Seminar Hall")
    sub_type = models.CharField(max_length=20, choices=SubType.choices, default=SubType.CLASSROOM)
    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['order', 'name']
        unique_together = ('campus_location', 'name')
        verbose_name = 'Campus Sub-Location'
        verbose_name_plural = 'Campus Sub-Locations'

    def __str__(self):
        return f"{self.campus_location.name} - {self.name}"

    @classmethod
    def ensure_default_locations_and_rooms(cls):
        """Ensure default campus blocks exist and Tech Park has all venue booking classrooms (1A-3C)."""
        tech_park, _ = CampusLocation.objects.get_or_create(
            name='Tech Park',
            defaults={
                'code': 'TECH_PARK',
                'description': 'Main Tech Park building with classrooms 1A-3C and engineering labs.',
                'is_active': True,
            },
        )
        if not tech_park.sub_locations.exists():
            venue_rooms = ['1A', '1B', '1C', '1D', '2A', '2B', '2C', '2D', '3A', '3B', '3C']
            for idx, room in enumerate(venue_rooms, start=1):
                cls.objects.get_or_create(
                    campus_location=tech_park,
                    name=room,
                    defaults={'sub_type': cls.SubType.CLASSROOM, 'order': idx, 'is_active': True},
                )
            default_labs = ['VLSI Lab', 'CS Lab 1', 'CS Lab 2', 'AI & Data Science Lab', 'Seminar Hall']
            for idx, lab in enumerate(default_labs, start=20):
                cls.objects.get_or_create(
                    campus_location=tech_park,
                    name=lab,
                    defaults={'sub_type': cls.SubType.LAB, 'order': idx, 'is_active': True},
                )

        if CampusLocation.objects.count() == 1:
            defaults_blocks = [
                ('Academic Block', 'ACADEMIC_BLOCK', 'Classrooms and faculty rooms', [('Room 101', 'classroom'), ('Room 102', 'classroom'), ('Auditorium', 'hall')]),
                ('Admin Block', 'ADMIN_BLOCK', 'Administrative offices and reception', [('Principal Office', 'office'), ('Exam Cell', 'office'), ('Server Room', 'other')]),
                ('Boys Hostel', 'BOYS_HOSTEL', 'Student residential hostel blocks', [('Block A', 'hostel'), ('Block B', 'hostel'), ('Common Hall', 'hall')]),
                ('Girls Hostel', 'GIRLS_HOSTEL', 'Student residential hostel blocks', [('Block A', 'hostel'), ('Block B', 'hostel'), ('Common Hall', 'hall')]),
            ]
            for b_name, b_code, b_desc, subs in defaults_blocks:
                blk, created = CampusLocation.objects.get_or_create(
                    name=b_name,
                    defaults={'code': b_code, 'description': b_desc, 'is_active': True},
                )
                if created:
                    for idx, (s_name, s_type) in enumerate(subs, start=1):
                        cls.objects.get_or_create(
                            campus_location=blk,
                            name=s_name,
                            defaults={'sub_type': s_type, 'order': idx, 'is_active': True},
                        )


class IssuePreset(models.Model):
    """Admin-managed clickable issue options under each Category for zero-typing ticket creation."""
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name='issue_presets')
    title = models.CharField(max_length=160, help_text="Short clickable issue label, e.g. Wi-Fi Not Connecting")
    default_description = models.TextField(blank=True, default='', help_text="Auto-filled description when user chooses this issue")
    default_urgency = models.CharField(max_length=20, choices=TicketUrgency.choices, default=TicketUrgency.MEDIUM)
    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['order', 'title']
        unique_together = ('category', 'title')
        verbose_name = 'Issue Option Preset'
        verbose_name_plural = 'Issue Option Presets'

    def __str__(self):
        return f"{self.category.name}: {self.title}"

    @classmethod
    def ensure_default_presets(cls):
        """Seed sensible clickable issue options per category when none exist yet."""
        if cls.objects.exists():
            return
        defaults = {
            'Network Issue': (
                'Campus Wi-Fi, LAN port, internet connectivity, and router/AP disruptions.',
                [
                    ('Wi-Fi Not Connecting', 'Unable to connect to campus Wi-Fi network at the selected location.', TicketUrgency.HIGH),
                    ('Connected But No Internet Access', 'Device connects to Wi-Fi/LAN but internet pages fail to load.', TicketUrgency.HIGH),
                    ('LAN Cable / Wall Port Not Working', 'Ethernet wall port shows no link light or fails to obtain IP.', TicketUrgency.MEDIUM),
                    ('Very Slow Network Speed', 'Internet bandwidth is severely degraded or timing out.', TicketUrgency.MEDIUM),
                    ('Wi-Fi Access Point Down', 'Access point appears offline or powered off in this room.', TicketUrgency.CRITICAL),
                ],
            ),
            'PC Issue': (
                'Lab computers, monitors, keyboards, OS boot failures, and software errors.',
                [
                    ('PC Not Powering On', 'Workstation fails to turn on or has no power indicator.', TicketUrgency.HIGH),
                    ('Monitor No Display / Flickering', 'Display stays blank, flickers, or shows No Signal.', TicketUrgency.MEDIUM),
                    ('Keyboard or Mouse Not Working', 'Input peripheral is unresponsive or damaged.', TicketUrgency.LOW),
                    ('Software Installation / License Error', 'Required lab software is missing, crashing, or unlicensed.', TicketUrgency.MEDIUM),
                    ('System Slow / Blue Screen Crash', 'Workstation freezes frequently or reboots with OS error.', TicketUrgency.MEDIUM),
                ],
            ),
            'SEB Issue': (
                'Safe Exam Browser lockups, exam portal access, camera/audio checks.',
                [
                    ('SEB Browser Locked / Stuck', 'Safe Exam Browser is frozen or cannot exit/launch properly.', TicketUrgency.CRITICAL),
                    ('Exam Portal Not Loading', 'Assessment portal fails to open inside Safe Exam Browser.', TicketUrgency.CRITICAL),
                    ('Webcam or Microphone Not Detected', 'Proctoring camera or audio device is not recognized in SEB.', TicketUrgency.HIGH),
                    ('SEB Configuration File Error', 'Exam configuration key or SEB version mismatch error.', TicketUrgency.HIGH),
                ],
            ),
            'Projector & Classroom AV': (
                'Smart boards, classroom projectors, HDMI cables, and audio systems.',
                [
                    ('Projector Not Turning On', 'Classroom projector does not power on with remote or switch.', TicketUrgency.HIGH),
                    ('HDMI / VGA No Signal', 'Laptop connects but projector shows No Signal.', TicketUrgency.MEDIUM),
                    ('Classroom Audio / Mic Not Working', 'Speakers or podium microphone has no sound output.', TicketUrgency.MEDIUM),
                    ('Smart Board Touch Not Responding', 'Interactive display touch calibration or pen input is unresponsive.', TicketUrgency.MEDIUM),
                ],
            ),
        }
        for cat_name, (cat_desc, items) in defaults.items():
            cat, _ = Category.objects.get_or_create(name=cat_name, defaults={'description': cat_desc})
            for idx, (title, desc, urg) in enumerate(items, start=1):
                cls.objects.get_or_create(
                    category=cat,
                    title=title,
                    defaults={'default_description': desc, 'default_urgency': urg, 'order': idx, 'is_active': True},
                )


class IssueFormField(models.Model):
    class FieldType(models.TextChoices):
        TEXT = 'text', 'Short text'
        TEXTAREA = 'textarea', 'Long text'
        RADIO = 'radio', 'Radio buttons'
        CHECKBOX = 'checkbox', 'Checkboxes'
        SELECT = 'select', 'Dropdown'
        FILE = 'file', 'File upload'


    class ConditionType(models.TextChoices):
        ALWAYS = 'always', 'Always visible'
        VISIBLE_IF = 'visible_if', 'Visible if...'
        HIDDEN_IF = 'hidden_if', 'Hidden if...'

    class ConditionOperator(models.TextChoices):
        EQUALS = 'equals', 'Equals / Matches'
        CONTAINS = 'contains', 'Contains'
        IN = 'in', 'Is one of'
        NOT_EQUALS = 'not_equals', 'Does not equal'

    label = models.CharField(max_length=150)
    field_key = models.SlugField(max_length=80, unique=True)
    field_type = models.CharField(max_length=20, choices=FieldType.choices, default=FieldType.TEXT)
    help_text = models.CharField(max_length=255, blank=True, help_text="Short guidance or description under question")
    category = models.ForeignKey(Category, on_delete=models.PROTECT, null=True, blank=True,
                                related_name='custom_fields', help_text="Category for category-specific questions. Leave empty to apply globally.")
    options = models.JSONField(default=list, blank=True, help_text='One option per line for radio, checkbox, or dropdown fields')
    required = models.BooleanField(default=False)
    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    max_file_size_mb = models.PositiveIntegerField(default=5, help_text="Maximum allowed file size in Megabytes (MB)")


    # GLPI-grade conditional logic fields
    condition_type = models.CharField(max_length=20, choices=ConditionType.choices, default=ConditionType.ALWAYS, blank=True)
    condition_field_key = models.CharField(max_length=80, blank=True, help_text="Parent question field key to check")
    condition_operator = models.CharField(max_length=20, choices=ConditionOperator.choices, default=ConditionOperator.EQUALS, blank=True)
    condition_value = models.CharField(max_length=200, blank=True, help_text="Value that triggers this question (e.g. Network Issue, Other)")

    class Meta:
        ordering = ['order', 'id']

    def __str__(self):
        cat_str = f" [{self.category.name}]" if self.category else " [Global]"
        return f"{self.label}{cat_str}"


class ServiceCatalogItem(models.Model):
    """Catalog items/services displayed to normal users"""
    title = models.CharField(max_length=150)
    description = models.TextField(blank=True, default='')
    icon = models.CharField(max_length=50, default='network', blank=True, help_text='Icon identifier (e.g. network, hardware, security, support, etc.)')
    category = models.ForeignKey(Category, on_delete=models.SET_NULL, null=True, blank=True,
                                help_text='Optional category linked to this service')
    show_on_homepage = models.BooleanField(default=True, help_text='Display this item on user dashboard homepage')
    is_active = models.BooleanField(default=True)
    order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['order', 'id']

    def __str__(self):
        return self.title

    @property
    def get_icon_svg(self):
        """Returns crisp, professional inline SVG icon based on key or legacy emoji fallback"""
        key = (self.icon or '').strip().lower()
        emoji_map = {
            '🌐': 'network',
            '💻': 'hardware',
            '🔒': 'security',
            '🛠️': 'support',
            '🛠': 'support',
            '📌': 'network',
            '📎': 'support',
        }
        key = emoji_map.get(key, key)

        icons = {
            'network': (
                '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
                '<circle cx="12" cy="12" r="10"></circle>'
                '<line x1="2" y1="12" x2="22" y2="12"></line>'
                '<path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"></path>'
                '</svg>'
            ),
            'wifi': (
                '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
                '<path d="M5 12.55a11 11 0 0 1 14.08 0"></path>'
                '<path d="M1.42 9a16 16 0 0 1 21.16 0"></path>'
                '<path d="M8.53 16.11a6 6 0 0 1 6.95 0"></path>'
                '<line x1="12" y1="20" x2="12.01" y2="20"></line>'
                '</svg>'
            ),
            'hardware': (
                '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
                '<rect x="2" y="3" width="20" height="14" rx="2" ry="2"></rect>'
                '<line x1="8" y1="21" x2="16" y2="21"></line>'
                '<line x1="12" y1="17" x2="12" y2="21"></line>'
                '</svg>'
            ),
            'laptop': (
                '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
                '<rect x="3" y="4" width="18" height="12" rx="2"></rect>'
                '<path d="M2 20h20"></path>'
                '</svg>'
            ),
            'security': (
                '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
                '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"></path>'
                '</svg>'
            ),
            'lock': (
                '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
                '<rect x="3" y="11" width="18" height="11" rx="2" ry="2"></rect>'
                '<path d="M7 11V7a5 5 0 0 1 10 0v4"></path>'
                '</svg>'
            ),
            'support': (
                '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
                '<circle cx="12" cy="12" r="10"></circle>'
                '<circle cx="12" cy="12" r="4"></circle>'
                '<line x1="4.93" y1="4.93" x2="9.17" y2="9.17"></line>'
                '<line x1="14.83" y1="14.83" x2="19.07" y2="19.07"></line>'
                '<line x1="14.83" y1="9.17" x2="19.07" y2="4.93"></line>'
                '<line x1="4.93" y1="19.07" x2="9.17" y2="14.83"></line>'
                '</svg>'
            ),
            'server': (
                '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
                '<rect x="2" y="2" width="20" height="8" rx="2" ry="2"></rect>'
                '<rect x="2" y="14" width="20" height="8" rx="2" ry="2"></rect>'
                '<line x1="6" y1="6" x2="6.01" y2="6"></line>'
                '<line x1="6" y1="18" x2="6.01" y2="18"></line>'
                '</svg>'
            ),
            'email': (
                '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
                '<path d="M4 4h16c1.1 0 2 .9 2 2v12c0 1.1-.9 2-2 2H4c-1.1 0-2-.9-2-2V6c0-1.1.9-2 2-2z"></path>'
                '<polyline points="22,6 12,13 2,6"></polyline>'
                '</svg>'
            ),
            'printer': (
                '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
                '<polyline points="6 9 6 2 18 2 18 9"></polyline>'
                '<path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"></path>'
                '<rect x="6" y="14" width="12" height="8"></rect>'
                '</svg>'
            ),
            'code': (
                '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
                '<polyline points="16 18 22 12 16 6"></polyline>'
                '<polyline points="8 6 2 12 8 18"></polyline>'
                '</svg>'
            ),
            'lab': (
                '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
                '<path d="M10 2v7.31L4.1 20.3a2 2 0 0 0 1.7 2.7h12.4a2 2 0 0 0 1.7-2.7L14 9.31V2"></path>'
                '<line x1="8.5" y1="2" x2="15.5" y2="2"></line>'
                '</svg>'
            ),
        }
        return icons.get(key, icons['support'])



class CoreFieldSetting(models.Model):
    """Admin configuration for standard/core ticket fields (Global)"""
    field_key = models.CharField(max_length=50, unique=True, help_text="e.g. location, urgency, title, description, attachment")
    label = models.CharField(max_length=150)
    placeholder = models.CharField(max_length=255, blank=True, default='')
    help_text = models.CharField(max_length=255, blank=True, default='')
    required = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True)
    extra_config = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Core Field Setting"
        verbose_name_plural = "Core Field Settings"
        ordering = ['id']

    def __str__(self):
        return f"{self.field_key}: {self.label}"

    @classmethod
    def get_setting(cls, key, default_label='', default_placeholder='', default_help='', default_required=True, default_extra=None):
        try:
            obj, _ = cls.objects.get_or_create(
                field_key=key,
                defaults={
                    'label': default_label,
                    'placeholder': default_placeholder,
                    'help_text': default_help,
                    'required': default_required,
                    'extra_config': default_extra or {},
                }
            )
            return obj
        except Exception:
            return cls(
                field_key=key,
                label=default_label,
                placeholder=default_placeholder,
                help_text=default_help,
                required=default_required,
                extra_config=default_extra or {}
            )

    @classmethod
    def get_all_settings(cls):
        defaults = {
            'location': {
                'label': 'Location / Room / Lab',
                'placeholder': 'e.g. VLSI Lab, Lab 2 - Table 4, Room 304, Server Room',
                'help_text': 'Select campus building and room/lab so technicians locate you quickly.',
                'required': True,
                'extra_config': {'room_details_label': 'Room / Lab / Specific Details', 'room_details_required': True}
            },
            'urgency': {
                'label': 'Urgency Level',
                'placeholder': '',
                'help_text': 'User-selectable issue priority with automated SLA targets.',
                'required': True,
                'extra_config': {
                    'default_urgency': 'medium',
                    'sla_low_hours': 24,
                    'sla_medium_hours': 8,
                    'sla_high_hours': 4,
                    'sla_urgent_hours': 1
                }
            },
            'title': {
                'label': 'Issue Title',
                'placeholder': 'e.g., WiFi disconnected in CS Lab 2',
                'help_text': 'Single line text input for quick problem identification.',
                'required': True,
                'extra_config': {'enable_deflection': True, 'max_length': 150}
            },
            'description': {
                'label': 'Detailed Problem Description',
                'placeholder': 'Provide details about what happened...',
                'help_text': 'Provide detailed symptoms and error logs if available.',
                'required': True,
                'extra_config': {'rows': 4}
            },
            'attachment': {
                'label': 'File Attachment',
                'placeholder': '',
                'help_text': 'Allowed: JPG, JPEG, PNG, GIF, PDF. Maximum file size in MB.',
                'required': False,
                'extra_config': {'max_file_size_mb': 5, 'allowed_extensions': 'JPG, JPEG, PNG, GIF, PDF'}
            }
        }
        try:
            existing = cls.objects.in_bulk(field_name='field_key')
        except Exception:
            existing = {}

        result = {}
        for k, v in defaults.items():
            if k in existing:
                result[k] = existing[k]
            else:
                result[k] = cls(
                    field_key=k,
                    label=v['label'],
                    placeholder=v['placeholder'],
                    help_text=v['help_text'],
                    required=v['required'],
                    extra_config=dict(v['extra_config']),
                )
        return result



def get_admin_max_upload_size_bytes():
    """Returns max upload size in bytes configured by admin in CoreFieldSetting, IssueFormField or settings"""
    try:
        setting = CoreFieldSetting.objects.filter(field_key='attachment').first()
        if setting and setting.extra_config and 'max_file_size_mb' in setting.extra_config:
            return int(setting.extra_config['max_file_size_mb']) * 1024 * 1024
        field = IssueFormField.objects.filter(field_key__in=['attachment', 'problem_attachment', 'file_upload'], is_active=True).first()
        if field and field.max_file_size_mb:
            return field.max_file_size_mb * 1024 * 1024
    except Exception:
        pass
    from django.conf import settings
    return getattr(settings, 'MAX_UPLOAD_SIZE', 5 * 1024 * 1024)


class TicketQuerySet(models.QuerySet):
    """Prevents accidental bulk QuerySet.delete() from wiping immutable audit tickets."""

    def delete(self):
        raise PermissionDenied(
            "Tickets cannot be bulk-deleted via QuerySet.delete(). "
            "All ticket records must be preserved for audit and compliance integrity."
        )

    def purge_for_superuser(self):
        """Explicitly authorized compliance purge callable only from superuser admin actions."""
        return super().delete()


class Ticket(models.Model):
    """Main ticket model for issue tracking"""
    objects = TicketQuerySet.as_manager()

    ticket_number = models.PositiveIntegerField(unique=True, editable=False, blank=True)
    title = models.CharField(max_length=200)
    description = models.TextField()
    urgency = models.CharField(max_length=20, choices=TicketUrgency.choices, default=TicketUrgency.MEDIUM)
    is_urgency_locked = models.BooleanField(
        default=False,
        help_text="When True (Admin manual override), auto-priority recalculations preserve this urgency."
    )
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name='tickets')
    campus_location = models.ForeignKey(CampusLocation, on_delete=models.SET_NULL, null=True, blank=True, related_name='tickets')
    location_details = models.CharField(max_length=200, blank=True, default='', help_text="Room / Lab / Specific location e.g. VLSI Lab")
    location = models.CharField(max_length=200)
    attachment = models.FileField(upload_to=ticket_attachment_upload_to, blank=True, null=True)
    custom_answers = models.JSONField(default=dict, blank=True)
    
    # Relationships
    reporter = models.ForeignKey(User, on_delete=models.PROTECT, related_name='reported_tickets')
    assigned_instructor = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                           related_name='instructor_tickets', limit_choices_to={'profile__role': 'instructor'})
    assigned_technician = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                           related_name='assigned_tickets', limit_choices_to={'profile__role': 'technician'})
    assigned_group = models.ForeignKey('accounts.TechnicianGroup', on_delete=models.SET_NULL, null=True, blank=True)
    
    # Status tracking
    status = models.CharField(max_length=20, choices=TicketStatus.choices, default=TicketStatus.OPEN)
    
    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    assigned_at = models.DateTimeField(null=True, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    # SLA Tracking
    sla_response_time = models.DurationField(default=timedelta(hours=1), 
                                            help_text="Time to assign technician")
    sla_resolution_time = models.DurationField(default=timedelta(hours=24),
                                              help_text="Time to resolve ticket")
    is_sla_breached = models.BooleanField(default=False)
    sla_breach_type = models.CharField(max_length=50, blank=True, 
                                      choices=[('response', 'Response SLA'), ('resolution', 'Resolution SLA')])
    
    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['status', '-created_at']),
            models.Index(fields=['assigned_technician', 'status']),
            models.Index(fields=['reporter', 'status']),
            models.Index(fields=['assigned_instructor', 'status', '-created_at'], name='idx_ticket_inst_status'),
            models.Index(fields=['created_at'], name='idx_ticket_created_at'),
            models.Index(fields=['status', 'resolved_at'], name='idx_ticket_status_resolved'),
            models.Index(fields=['status', 'closed_at'], name='idx_ticket_status_closed'),
            models.Index(
                fields=['category', 'reporter'],
                condition=Q(status__in=['open', 'in_progress']),
                name='idx_ticket_active_cat_rep',
            ),
            models.Index(
                fields=['created_at'],
                condition=Q(status__in=['open', 'in_progress']),
                name='idx_ticket_active_overdue',
            ),
        ]
    
    def __str__(self):
        return f"Ticket #{self.ticket_number} - {self.title}"
    
    def clean(self):
        """Validate newly uploaded attachment (extension, size, Pillow magic bytes)."""
        if self.attachment and is_fresh_upload(self.attachment):
            validate_image_upload(self.attachment, get_admin_max_upload_size_bytes(), strip_exif=False)

    def save(self, *args, **kwargs):
        # Auto-compose location string truncated safely to PostgreSQL VARCHAR(200) limit
        if self.campus_location:
            if self.location_details:
                self.location = f"{self.campus_location.name} - {self.location_details}"[:200]
            elif not self.location:
                self.location = self.campus_location.name[:200]
        elif self.location:
            self.location = self.location[:200]

        if self.title:
            self.title = self.title[:200]
        if self.location_details:
            self.location_details = self.location_details[:200]

        # Validate & strip EXIF ONLY on freshly uploaded attachments (never brick historical tickets)
        if self.attachment and is_fresh_upload(self.attachment):
            clean_file = validate_image_upload(self.attachment, get_admin_max_upload_size_bytes(), strip_exif=True)
            if clean_file is not None:
                self.attachment = clean_file

        if self.status == TicketStatus.IN_PROGRESS and not self.assigned_at:
            self.assigned_at = timezone.now()

        if self.status == TicketStatus.RESOLVED and not self.resolved_at:
            self.resolved_at = timezone.now()
            if self.created_at and (self.resolved_at > self.created_at + self.sla_resolution_time):
                self.is_sla_breached = True
                self.sla_breach_type = 'resolution'

        if self.status == TicketStatus.CLOSED and not self.closed_at:
            self.closed_at = timezone.now()

        # Generate ticket_number atomically with PostgreSQL advisory lock (eliminates PG gap-lock / EvalPlanQual collisions)
        if not self.ticket_number:
            for attempt in range(5):
                try:
                    with transaction.atomic():
                        if connection.vendor == 'postgresql':
                            with connection.cursor() as cursor:
                                cursor.execute("SELECT pg_advisory_xact_lock(7140001)")
                            max_num = Ticket.objects.aggregate(m=Max('ticket_number'))['m'] or 0
                        else:
                            max_ticket = Ticket.objects.select_for_update().order_by('-ticket_number').first()
                            max_num = max_ticket.ticket_number if (max_ticket and max_ticket.ticket_number) else 0
                        self.ticket_number = max_num + 1
                        super().save(*args, **kwargs)
                        return
                except IntegrityError:
                    if attempt == 4:
                        raise
                    self.ticket_number = None
                    continue
        else:
            super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionDenied("Tickets cannot be deleted. All ticket records must be preserved for audit and compliance integrity.")
    
    def assign_to_instructor(self):
        """
        Hand over a newly submitted ticket to the Category's Incharge Instructor
        (with optional TechnicianGroup context from location/category).
        Does NOT auto-assign a technician; the Instructor allocates a technician.
        """
        instructor = None
        if self.category and self.category.incharge_instructor:
            candidate = self.category.incharge_instructor
            profile = getattr(candidate, 'profile', None)
            if candidate.is_active and (not profile or (profile.is_active and not profile.is_suspended)):
                instructor = candidate

        if instructor:
            self.assigned_instructor = instructor
            self.save(update_fields=['assigned_instructor', 'updated_at'])
            try:
                TicketNotification.objects.create(
                    recipient=instructor,
                    ticket=self,
                    title=f"New Issue Handover: #{self.ticket_number}",
                    message=f"Ticket #{self.ticket_number} ({self.category.name}) - '{self.title}' requires technician allocation.",
                    notification_type=TicketNotification.NotificationType.HANDED_OVER
                )
            except Exception:
                pass
            try:
                from .services import send_ticket_to_instructor_email
                send_ticket_to_instructor_email(self, instructor)
            except Exception:
                pass
            return instructor

        # Fallback: notify active admins if no category instructor is configured
        try:
            admin_users = User.objects.filter(
                profile__role='admin', profile__is_active=True, profile__is_suspended=False
            ).exclude(pk=self.reporter_id)
            for adm in admin_users:
                TicketNotification.objects.create(
                    recipient=adm,
                    ticket=self,
                    title=f"Unrouted Issue #{self.ticket_number}",
                    message=f"Ticket #{self.ticket_number} ({self.category.name}) has no Incharge Instructor assigned yet.",
                    notification_type=TicketNotification.NotificationType.HANDED_OVER
                )
        except Exception:
            pass
        return None

    def allocate_technician(self, technician, assigned_by=None):
        """
        Allocate a technician to this ticket (called by Instructor Incharge or Admin).
        Transitions OPEN tickets to IN_PROGRESS and dispatches anonymized notifications/emails.
        """
        old_tech = self.assigned_technician
        self.assigned_technician = technician
        if not self.assigned_at:
            self.assigned_at = timezone.now()
        if self.status == TicketStatus.OPEN:
            self.status = TicketStatus.IN_PROGRESS
        self.save(update_fields=['assigned_technician', 'assigned_at', 'status', 'updated_at'])

        if assigned_by:
            TicketHistory.objects.create(
                ticket=self,
                changed_by=assigned_by,
                field_name='Technician Allocation',
                old_value=old_tech.username if old_tech else 'Unassigned',
                new_value=technician.username if technician else 'Unassigned',
            )

        if technician:
            try:
                TicketNotification.objects.create(
                    recipient=technician,
                    ticket=self,
                    title=f"New Ticket Allocated: #{self.ticket_number}",
                    message=f"You have been allocated to Ticket #{self.ticket_number} - '{self.title}' ({self.get_urgency_display()})",
                    notification_type=TicketNotification.NotificationType.ASSIGNED
                )
            except Exception:
                pass
            try:
                from .services import send_ticket_assigned_email
                send_ticket_assigned_email(self, technician)
            except Exception:
                pass

        if self.reporter and self.reporter != assigned_by:
            try:
                TicketNotification.objects.create(
                    recipient=self.reporter,
                    ticket=self,
                    title=f"Ticket #{self.ticket_number} Technician Allocated",
                    message=f"A support technician has been allocated to your Ticket #{self.ticket_number} ('{self.title}') and work is now in progress.",
                    notification_type=TicketNotification.NotificationType.ASSIGNED
                )
            except Exception:
                pass
        return technician

    def assign_to_technician(self):
        """Auto-assign ticket to technician using location routing, category group routing, or round-robin method"""
        # Technician groups and automatic assignment are deprecated. Allocation is performed by the category instructor.
        if self.assigned_technician:
            return self.assigned_technician  # Already assigned
        return None
        
        tech = None
        target_group = None

        # 1. Location-based group routing (e.g. Tech Park -> Tech Park tech, Hostel -> Hostel tech)
        if self.campus_location or self.location:
            from accounts.models import TechnicianGroup
            groups_with_loc = list(TechnicianGroup.objects.prefetch_related('campus_locations', 'categories', 'technicians'))
            matching_groups = []
            for g in groups_with_loc:
                if self.campus_location and g.campus_locations.filter(pk=self.campus_location.pk).exists():
                    matching_groups.append(g)
                elif self.location and g.matches_location(self.location, self.campus_location):
                    matching_groups.append(g)

            if matching_groups:
                # Prioritize group that also matches ticket's category if one exists
                if self.category:
                    cat_match = next((g for g in matching_groups if self.category in g.categories.all()), None)
                    if cat_match:
                        candidate = cat_match.get_available_technician()
                        if candidate:
                            tech = candidate
                            target_group = cat_match

                if not tech:
                    for g in matching_groups:
                        candidate = g.get_available_technician()
                        if candidate:
                            tech = candidate
                            target_group = g
                            break

                if not target_group:
                    target_group = matching_groups[0]

        # 2. Category-based group routing fallback
        if not tech and self.category and self.category.assigned_group:
            target_group = self.category.assigned_group
            tech = target_group.get_available_technician()
        
        # 3. Fallback to general round-robin if group has no available technician or no group configured
        if not tech:
            tech = self._get_available_technician_roundrobin()
        
        if tech:
            self.assigned_technician = tech
            if target_group:
                self.assigned_group = target_group
            elif not self.assigned_group and self.category and self.category.assigned_group:
                self.assigned_group = self.category.assigned_group
            self.assigned_at = timezone.now()
            self.save(update_fields=['assigned_technician', 'assigned_group', 'assigned_at', 'updated_at'])
            try:
                TicketNotification.objects.create(
                    recipient=tech,
                    ticket=self,
                    title=f"New Ticket Assigned: #{self.ticket_number}",
                    message=f"You have been allotted to Ticket #{self.ticket_number} - '{self.title}' ({self.get_urgency_display()})",
                    notification_type=TicketNotification.NotificationType.ASSIGNED
                )
            except Exception:
                pass
            try:
                from .services import send_ticket_assigned_email
                send_ticket_assigned_email(self, tech)
            except Exception:
                pass
            return tech
        elif target_group or self.assigned_group:
            if target_group and not self.assigned_group:
                self.assigned_group = target_group
            self.save(update_fields=['assigned_group', 'updated_at'])
        
        return None
    
    def _get_available_technician_roundrobin(self):
        """Get available technician using round-robin from all technicians with row locking"""
        from accounts.models import UserProfile
        
        with transaction.atomic():
            tech_profiles = UserProfile.objects.select_for_update().filter(
                role='technician', is_active=True, is_suspended=False
            ).select_related('user')
            available_techs = []
            
            for profile in tech_profiles:
                user = profile.user
                active_count = Ticket.objects.filter(
                    assigned_technician=user,
                    status__in=['open', 'in_progress']
                ).count()
                
                if active_count < profile.max_active_tickets:
                    available_techs.append((user, active_count))
            
            if available_techs:
                # Sort by active count and return the one with least tickets
                available_techs.sort(key=lambda x: x[1])
                return available_techs[0][0]
            
            return None
    
    def check_sla_breach(self):
        """
        Safely evaluate SLA breach without overwriting concurrent ticket changes.
        Uses targeted conditional UPDATE (never bare self.save()) and skips resolved/closed tickets.
        """
        if self.is_sla_breached or self.status in (TicketStatus.RESOLVED, TicketStatus.CLOSED) or not self.created_at:
            return False

        now = timezone.now()
        breach_type = ''
        if now > self.created_at + self.sla_resolution_time:
            breach_type = 'resolution'
        elif not self.assigned_at and now > self.created_at + self.sla_response_time:
            breach_type = 'response'

        if breach_type:
            updated = Ticket.objects.filter(
                pk=self.pk,
                is_sla_breached=False,
                status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS],
            ).update(is_sla_breached=True, sla_breach_type=breach_type)
            if updated:
                self.is_sla_breached = True
                self.sla_breach_type = breach_type
                return True
        return False

    @property
    def time_to_resolution(self):
        """Get time taken to resolve"""
        if self.resolved_at and self.created_at:
            return self.resolved_at - self.created_at
        return None

    @property
    def is_overdue(self):
        """Check if ticket is overdue"""
        if not self.created_at:
            return False
        if self.status not in [TicketStatus.RESOLVED, TicketStatus.CLOSED]:
            return timezone.now() > self.created_at + self.sla_resolution_time
        return False


class TicketComment(models.Model):
    """Comments/updates on tickets"""
    ticket = models.ForeignKey(Ticket, on_delete=models.PROTECT, related_name='comments')
    author = models.ForeignKey(User, on_delete=models.PROTECT, related_name='ticket_comments')
    content = models.TextField()
    attachment = models.FileField(upload_to=comment_attachment_upload_to, blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['ticket', 'created_at'], name='idx_comment_ticket_created'),
        ]

    def __str__(self):
        return f"Comment by {self.author.username} on Ticket #{self.ticket.ticket_number}"

    def clean(self):
        """Validate newly uploaded comment attachment (extension, size, Pillow magic bytes)."""
        if self.attachment and is_fresh_upload(self.attachment):
            validate_image_upload(self.attachment, get_admin_max_upload_size_bytes(), strip_exif=False)

    def save(self, *args, **kwargs):
        if self.attachment and is_fresh_upload(self.attachment):
            clean_file = validate_image_upload(self.attachment, get_admin_max_upload_size_bytes(), strip_exif=True)
            if clean_file is not None:
                self.attachment = clean_file
        super().save(*args, **kwargs)


class TicketHistory(models.Model):
    """Immutable audit trail for ticket changes (changed_by=None for automated system actions)."""
    ticket = models.ForeignKey(Ticket, on_delete=models.PROTECT, related_name='history')
    changed_by = models.ForeignKey(User, on_delete=models.PROTECT, null=True, blank=True)
    field_name = models.CharField(max_length=50)
    old_value = models.TextField(blank=True)
    new_value = models.TextField(blank=True)
    changed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-changed_at']
        verbose_name_plural = "Ticket Histories"
        indexes = [
            models.Index(fields=['ticket', '-changed_at'], name='idx_history_ticket_changed'),
        ]

    def __str__(self):
        return f"Ticket #{self.ticket.ticket_number} - {self.field_name} changed"


class TicketNotification(models.Model):
    """In-app notifications for ticket status changes and comments"""
    class NotificationType(models.TextChoices):
        HANDED_OVER = 'handed_over', 'Handed Over to Incharge'
        RESOLVED = 'resolved', 'Issue Resolved'
        COMMENT = 'comment', 'New Comment'
        REOPENED = 'reopened', 'Ticket Reopened'
        CLOSED = 'closed', 'Ticket Closed'
        ASSIGNED = 'assigned', 'Ticket Assigned'

    recipient = models.ForeignKey(User, on_delete=models.CASCADE, related_name='ticket_notifications')
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, null=True, blank=True, related_name='notifications')
    title = models.CharField(max_length=200)
    message = models.TextField()
    notification_type = models.CharField(max_length=30, choices=NotificationType.choices, default=NotificationType.COMMENT)
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['recipient', '-created_at'], name='idx_notif_recip_created'),
            models.Index(fields=['ticket', 'recipient', 'is_read'], name='idx_notif_ticket_recip'),
            models.Index(
                fields=['recipient', '-created_at'],
                condition=Q(is_read=False),
                name='idx_notif_recip_unread',
            ),
        ]

    def __str__(self):
        return f"Notification for {self.recipient.username}: {self.title}"


class SolutionArticle(models.Model):
    """Self-help diagnostic & resolution guide for common campus issues (Wi-Fi, LAN, SEB, etc.)"""
    class TargetCategory(models.TextChoices):
        WIFI_LAN = 'wifi_lan', 'Wi-Fi & LAN Network'
        SEB = 'seb', 'Safe Exam Browser (SEB)'
        HARDWARE = 'hardware', 'PC & Hardware'
        HOSTEL = 'hostel', 'Hostel Facilities'
        GENERAL = 'general', 'General IT'

    title = models.CharField(max_length=200)
    category = models.ForeignKey(Category, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='solutions', help_text="Linked category for automated ticket pre-filling")
    target_category = models.CharField(max_length=30, choices=TargetCategory.choices, default=TargetCategory.WIFI_LAN)
    summary = models.CharField(max_length=300, help_text="Short 1-sentence summary of the symptom/problem")
    symptoms = models.TextField(blank=True, help_text="Key indicators to confirm this is the problem (one per line)")
    solution_steps = models.TextField(help_text="Step-by-step resolution instructions (one step per line)")
    verification_checklist = models.TextField(blank=True, help_text="Checklist items to verify before raising a ticket (one per line)")
    helpful_count = models.PositiveIntegerField(default=0, help_text="Times students confirmed this solved their issue (deflected tickets)")
    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['order', 'id']
        verbose_name = "Solution Article"
        verbose_name_plural = "Solution Articles"

    def __str__(self):
        return self.title

    def get_symptoms_list(self):
        return [s.strip() for s in self.symptoms.splitlines() if s.strip()]

    def get_steps_list(self):
        return [s.strip() for s in self.solution_steps.splitlines() if s.strip()]

    def get_solution_steps_list(self):
        return self.get_steps_list()

    def get_checklist(self):
        return [s.strip() for s in self.verification_checklist.splitlines() if s.strip()]

    def get_checklist_list(self):
        return self.get_checklist()

    def category_badge_class(self):
        mapping = {
            self.TargetCategory.WIFI_LAN: 'badge-wifi',
            self.TargetCategory.SEB: 'badge-seb',
            self.TargetCategory.HARDWARE: 'badge-hw',
            self.TargetCategory.HOSTEL: 'badge-hostel',
            self.TargetCategory.GENERAL: 'badge-gen',
        }
        return mapping.get(self.target_category, 'badge-gen')


TargetCategory = SolutionArticle.TargetCategory
