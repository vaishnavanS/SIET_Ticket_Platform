from django.contrib import admin
from django.db.models import Count
from django.utils import timezone
from .models import (
    Category,
    CampusLocation,
    CampusSubLocation,
    IssuePreset,
    IssueFormField,
    ServiceCatalogItem,
    CoreFieldSetting,
    Ticket,
    TicketComment,
    TicketHistory,
    TicketNotification,
    SolutionArticle,
)


@admin.register(CampusLocation)
class CampusLocationAdmin(admin.ModelAdmin):
    list_display = ('name', 'code', 'is_active', 'created_at')
    list_filter = ('is_active',)
    search_fields = ('name', 'code')


@admin.register(CampusSubLocation)
class CampusSubLocationAdmin(admin.ModelAdmin):
    list_display = ('name', 'campus_location', 'sub_type', 'order', 'is_active')
    list_filter = ('campus_location', 'sub_type', 'is_active')
    list_select_related = ('campus_location',)
    search_fields = ('name', 'campus_location__name')


@admin.register(IssuePreset)
class IssuePresetAdmin(admin.ModelAdmin):
    list_display = ('title', 'category', 'default_urgency', 'order', 'is_active')
    list_filter = ('category', 'default_urgency', 'is_active')
    list_select_related = ('category',)
    search_fields = ('title', 'default_description')


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ('name', 'incharge_instructor', 'get_ticket_count', 'created_at')
    list_filter = ('incharge_instructor', 'created_at')
    list_select_related = ('incharge_instructor',)
    search_fields = ('name', 'description')
    readonly_fields = ('created_at', 'updated_at')
    fieldsets = (
        ('Category Info', {'fields': ('name', 'description', 'incharge_instructor')}),
        ('Timestamps', {'fields': ('created_at', 'updated_at'), 'classes': ('collapse',)}),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_ticket_count=Count('tickets'))

    def get_ticket_count(self, obj):
        return getattr(obj, '_ticket_count', 0)
    get_ticket_count.short_description = 'Tickets'


@admin.register(Ticket)
class TicketAdmin(admin.ModelAdmin):
    list_display = ('ticket_number', 'title', 'urgency', 'status', 'assigned_technician', 'is_sla_breached', 'created_at')
    list_filter = ('status', 'urgency', 'category', 'is_sla_breached', 'created_at')
    list_select_related = ('category', 'assigned_instructor', 'assigned_technician', 'reporter')
    search_fields = ('=ticket_number', 'title', 'description', 'location')
    readonly_fields = ('ticket_number', 'created_at', 'assigned_at', 'resolved_at', 'closed_at', 'updated_at')
    raw_id_fields = ('reporter', 'assigned_instructor', 'assigned_technician')

    fieldsets = (
        ('Ticket Info', {'fields': ('ticket_number', 'title', 'description', 'location')}),
        ('Classification', {'fields': ('category', 'urgency', 'is_urgency_locked')}),
        ('Assignment', {'fields': ('reporter', 'assigned_instructor', 'assigned_technician')}),
        ('Status & Tracking', {'fields': ('status', 'created_at', 'assigned_at', 'resolved_at', 'closed_at', 'updated_at')}),
        ('SLA & Compliance', {'fields': ('sla_response_time', 'sla_resolution_time', 'is_sla_breached', 'sla_breach_type')}),
        ('Attachments', {'fields': ('attachment',)}),
    )

    def get_readonly_fields(self, request, obj=None):
        if obj:
            return self.readonly_fields + ('title', 'description', 'location', 'category', 'reporter')
        return self.readonly_fields

    def has_delete_permission(self, request, obj=None):
        return False

    actions = ['mark_in_progress', 'mark_resolved', 'mark_closed']

    def mark_in_progress(self, request, queryset):
        now = timezone.now()
        updated = queryset.update(status='in_progress', updated_at=now)
        self.message_user(request, f'{updated} ticket(s) marked as In Progress')
    mark_in_progress.short_description = 'Mark selected as In Progress'

    def mark_resolved(self, request, queryset):
        now = timezone.now()
        updated = queryset.update(status='resolved', resolved_at=now, updated_at=now)
        self.message_user(request, f'{updated} ticket(s) marked as Resolved')
    mark_resolved.short_description = 'Mark selected as Resolved'

    def mark_closed(self, request, queryset):
        now = timezone.now()
        updated = queryset.update(status='closed', closed_at=now, updated_at=now)
        self.message_user(request, f'{updated} ticket(s) marked as Closed')
    mark_closed.short_description = 'Mark selected as Closed'


@admin.register(TicketComment)
class TicketCommentAdmin(admin.ModelAdmin):
    list_display = ('ticket', 'author', 'created_at')
    list_filter = ('created_at',)
    list_select_related = ('ticket', 'author')
    raw_id_fields = ('ticket', 'author')
    search_fields = ('ticket__title', 'author__username', 'content')
    readonly_fields = ('created_at', 'updated_at')


@admin.register(TicketHistory)
class TicketHistoryAdmin(admin.ModelAdmin):
    list_display = ('ticket', 'field_name', 'changed_by', 'changed_at')
    list_filter = ('field_name', 'changed_at')
    list_select_related = ('ticket', 'changed_by')
    raw_id_fields = ('ticket', 'changed_by')
    search_fields = ('ticket__title', 'field_name', 'changed_by__username')
    readonly_fields = ('ticket', 'changed_by', 'field_name', 'old_value', 'new_value', 'changed_at')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(IssueFormField)
class IssueFormFieldAdmin(admin.ModelAdmin):
    list_display = ('label', 'field_key', 'field_type', 'category', 'required', 'is_active', 'order')
    list_filter = ('field_type', 'required', 'is_active', 'category')
    list_select_related = ('category',)


@admin.register(ServiceCatalogItem)
class ServiceCatalogItemAdmin(admin.ModelAdmin):
    list_display = ('title', 'category', 'show_on_homepage', 'is_active', 'order')
    list_filter = ('is_active', 'show_on_homepage', 'category')


@admin.register(CoreFieldSetting)
class CoreFieldSettingAdmin(admin.ModelAdmin):
    list_display = ('field_key', 'label', 'required', 'updated_at')


@admin.register(SolutionArticle)
class SolutionArticleAdmin(admin.ModelAdmin):
    list_display = ('title', 'target_category', 'helpful_count', 'is_active', 'order')
    list_filter = ('target_category', 'is_active')
    search_fields = ('title', 'summary')


@admin.register(TicketNotification)
class TicketNotificationAdmin(admin.ModelAdmin):
    list_display = ('recipient', 'ticket', 'notification_type', 'is_read', 'created_at')
    list_filter = ('notification_type', 'is_read', 'created_at')
    list_select_related = ('recipient', 'ticket')
    raw_id_fields = ('recipient', 'ticket')
