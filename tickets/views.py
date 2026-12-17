import logging
import mimetypes
import os
import uuid

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, F, ProtectedError, Q
from django.http import FileResponse, Http404, HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.text import slugify
from django.views.decorators.http import require_http_methods

from accounts.context_processors import is_active_admin
from accounts.models import UserRole
from .forms import (
	AdminTicketForm,
	CampusLocationForm,
	IssueFormFieldForm,
	ServiceCatalogItemForm,
	SolutionArticleForm,
	TicketCreateForm,
)
from .models import (
	CampusLocation,
	CampusSubLocation,
	Category,
	CoreFieldSetting,
	IssueFormField,
	IssuePreset,
	ServiceCatalogItem,
	SolutionArticle,
	Ticket,
	TicketComment,
	TicketHistory,
	TicketNotification,
	TicketStatus,
	TicketUrgency,
)
from .privacy import (
	can_view_ticket,
	get_display_actor,
	get_display_history_entry,
	get_display_instructor,
	get_display_reporter,
	get_display_technician,
	get_ticket_viewer_role,
)

logger = logging.getLogger(__name__)

ALLOWED_CORE_FIELD_KEYS = frozenset({'location', 'urgency', 'title', 'description', 'attachment'})
SAFE_INLINE_IMAGE_EXTS = frozenset({'.jpg', '.jpeg', '.png', '.gif', '.webp'})


def _parse_int(raw_val):
	if raw_val is None:
		return None
	text = str(raw_val).strip()
	if text.isdigit():
		return int(text)
	return None


def _is_active_role(user, role):
	if not user or not user.is_authenticated or not user.is_active:
		return False
	profile = getattr(user, 'profile', None)
	return bool(profile and profile.is_active and not profile.is_suspended and profile.role == role)


def _safe_redirect(request, candidate_url, fallback_name, **fallback_kwargs):
	if candidate_url and url_has_allowed_host_and_scheme(
		url=candidate_url,
		allowed_hosts={request.get_host()},
		require_https=request.is_secure(),
	):
		return redirect(candidate_url)
	return redirect(fallback_name, **fallback_kwargs)


def _serve_protected_attachment(request, file_field, safe_download_name):
	"""Stream a private attachment with strict security headers and optional Nginx X-Accel-Redirect."""
	if not file_field or not file_field.name:
		raise Http404("Attachment not found.")

	rel_name = file_field.name.replace('\\', '/').lstrip('/')
	if '..' in rel_name.split('/'):
		raise Http404("Invalid attachment path.")

	ext = os.path.splitext(rel_name)[1].lower()
	safe_ext = ext if ext in SAFE_INLINE_IMAGE_EXTS else '.bin'
	final_name = f"{safe_download_name}{safe_ext}"
	content_type = mimetypes.guess_type(final_name)[0] or 'application/octet-stream'

	# Only verified raster images may be rendered inline (for <img> tags); everything else is forced download
	inline_requested = request.GET.get('inline') == '1' and safe_ext in SAFE_INLINE_IMAGE_EXTS
	disposition = 'inline' if inline_requested else 'attachment'

	if getattr(settings, 'USE_X_ACCEL_REDIRECT', False):
		prefix = getattr(settings, 'X_ACCEL_REDIRECT_PREFIX', '/protected-media').rstrip('/')
		response = HttpResponse(content_type=content_type)
		response['X-Accel-Redirect'] = f"{prefix}/{rel_name}"
	else:
		try:
			storage_file = file_field.open('rb')
		except (FileNotFoundError, OSError):
			raise Http404("Attachment file is unavailable.")
		response = FileResponse(storage_file, content_type=content_type)

	response['Content-Disposition'] = f'{disposition}; filename="{final_name}"'
	response['X-Content-Type-Options'] = 'nosniff'
	response['Cache-Control'] = 'private, no-store'
	response['Content-Security-Policy'] = "default-src 'none'"
	return response


@login_required(login_url='accounts:login')
@require_http_methods(['GET', 'POST'])
def ticket_create(request):
	# Lightweight one-time bootstrap ONLY if tables are completely empty (zero writes on steady-state requests;
	# never invokes seed_glpi_workflow from an HTTP request).
	if not CampusLocation.objects.exists():
		CampusSubLocation.ensure_default_locations_and_rooms()
	if not IssuePreset.objects.exists():
		IssuePreset.ensure_default_presets()

	issue_fields = list(
		IssueFormField.objects.filter(is_active=True).select_related('category').order_by('order', 'id')
	)

	# Initial category pre-selection if passed via query string ?category=<id>
	initial_data = {}
	preselect_cat_id = _parse_int(request.GET.get('category'))
	preselected_category_id = ''
	if preselect_cat_id:
		cat_obj = Category.objects.filter(pk=preselect_cat_id).first()
		if cat_obj:
			initial_data['category'] = cat_obj
			preselected_category_id = str(cat_obj.pk)
			for ifield in issue_fields:
				if ifield.field_key == 'facing_issue_in' or 'facing' in ifield.field_key.lower():
					for opt in ifield.options:
						if opt.lower() in cat_obj.name.lower() or cat_obj.name.lower() in opt.lower():
							initial_data[ifield.field_key] = [opt] if ifield.field_type == IssueFormField.FieldType.CHECKBOX else opt
							break

	form = TicketCreateForm(request.POST or None, request.FILES or None, initial=initial_data, issue_fields=issue_fields)
	if request.method == 'POST' and form.is_valid():
		# Duplicate-submit idempotency guard (blocks double-clicks / shaky mobile retries)
		idem_key = (request.POST.get('idempotency_key') or '').strip()[:64]
		if idem_key:
			cache_key = f"ticket_submit:{request.user.id}:{idem_key}"
			if not cache.add(cache_key, True, timeout=30):
				messages.info(request, "Your ticket submission was already received.")
				return redirect('tickets:my_tickets')

		ticket = form.save(commit=False)
		ticket.reporter = request.user

		# Resolve optional clickable IssuePreset (zero-typing choice) & enforce category consistency
		preset = None
		preset_id = _parse_int(request.POST.get('issue_preset'))
		if preset_id:
			candidate_preset = IssuePreset.objects.select_related('category').filter(pk=preset_id, is_active=True).first()
			if candidate_preset:
				if not ticket.category_id or candidate_preset.category_id == ticket.category_id:
					preset = candidate_preset

		# Resolve optional clickable CampusSubLocation (e.g. Tech Park -> 1A..3C / Lab)
		sub_loc = None
		sub_loc_id = _parse_int(request.POST.get('sub_location'))
		if sub_loc_id:
			sub_loc = CampusSubLocation.objects.select_related('campus_location').filter(pk=sub_loc_id, is_active=True).first()
			if sub_loc:
				ticket.campus_location = sub_loc.campus_location
				extra_room_note = (ticket.location_details or '').strip()
				if extra_room_note and extra_room_note.lower() != sub_loc.name.lower():
					ticket.location_details = f"{sub_loc.name} - {extra_room_note}"[:200]
				else:
					ticket.location_details = sub_loc.name[:200]
				ticket.location = f"{sub_loc.campus_location.name} - {ticket.location_details}"[:200]

		# Collect ONLY visible dynamic custom answers validated by TicketCreateForm.clean()
		custom_answers = {}
		selected_cat_name = None
		visible_fields = getattr(form, 'visible_issue_fields', issue_fields)

		for field_item in visible_fields:
			val = form.cleaned_data.get(field_item.field_key)
			if not val:
				continue
			if field_item.field_type == IssueFormField.FieldType.FILE:
				# Only accept validated dynamic FILE fields, never raw unvalidated request.FILES
				if not ticket.attachment:
					ticket.attachment = val
				continue
			if isinstance(val, list):
				val = ", ".join(val)
			custom_answers[field_item.label] = str(val)
			if field_item.field_key == 'facing_issue_in' or 'facing' in field_item.field_key.lower():
				selected_cat_name = val

		other_details = request.POST.get('other_issue_details', '').strip()[:1000]
		if other_details:
			custom_answers['Other Issue Details'] = other_details

		if preset and not ticket.category_id:
			ticket.category = preset.category

		# Assign category ONLY from existing admin-defined Categories (prevents category table pollution)
		if not ticket.category_id:
			matched_cat = None
			if selected_cat_name:
				primary_choice = selected_cat_name.split(',')[0].strip()
				matched_cat = Category.objects.filter(name__iexact=primary_choice).first()
			if not matched_cat:
				matched_cat, _ = Category.objects.get_or_create(name='Other', defaults={'description': 'General IT issues'})
			ticket.category = matched_cat

		if ticket.category_id and 'Facing Issue In' not in custom_answers:
			custom_answers['Facing Issue In'] = ticket.category.name

		if preset:
			custom_answers['Selected Issue'] = preset.title

		# Populate title cleanly from clicked preset or category if user didn't type one
		if not (ticket.title or '').strip():
			if preset:
				ticket.title = preset.title
			elif other_details:
				ticket.title = f"{ticket.category.name}: {other_details[:100]}"
			else:
				ticket.title = f"{ticket.category.name} Request"

		# Populate description cleanly from optional note, preset default, or title
		prob_desc = (
			form.cleaned_data.get('problem_description') or
			form.cleaned_data.get('description') or
			custom_answers.get('Problem Description') or
			other_details
		)
		if preset and preset.default_description:
			if prob_desc and prob_desc.strip() != preset.default_description.strip():
				ticket.description = f"{preset.default_description}\n\nAdditional Note: {str(prob_desc).strip()}"
			else:
				ticket.description = preset.default_description
		elif prob_desc:
			ticket.description = str(prob_desc).strip()
		elif not (ticket.description or '').strip():
			ticket.description = ticket.title

		if not (ticket.location or '').strip():
			if ticket.campus_location:
				ticket.location = f"{ticket.campus_location.name} - {ticket.location_details}" if ticket.location_details else ticket.campus_location.name
			elif ticket.location_details:
				ticket.location = ticket.location_details
			else:
				ticket.location = 'Campus General'

		ticket.custom_answers = custom_answers
		# Priority is always calculated automatically in the backend based on active
		# category impact & distinct affected users (never client-chosen).
		ticket.urgency = TicketUrgency.LOW
		ticket.save()

		from .services import recalculate_category_priority
		recalculate_category_priority(ticket.category, trigger_ticket=ticket, actor=request.user)
		ticket.refresh_from_db()

		# Route new tickets to the category incharge; technician allocation is manual.
		ticket.assign_to_instructor()

		messages.success(
			request,
			f"Ticket #{ticket.ticket_number} submitted privately to the Issue Incharge "
			f"(Auto Priority: {ticket.get_urgency_display()})."
		)
		return redirect('tickets:my_tickets')

	# Build GLPI zero-typing chooser payloads (serialized safely via Django |json_script in template)
	categories_qs = list(Category.objects.prefetch_related('issue_presets').order_by('name'))
	categories_payload = []
	for cat in categories_qs:
		presets = [
			{
				'id': p.id,
				'title': p.title,
				'description': p.default_description,
				'urgency': p.default_urgency,
			}
			for p in cat.issue_presets.all() if p.is_active
		]
		categories_payload.append({
			'id': cat.id,
			'name': cat.name,
			'description': cat.description or 'Select to view available issue options',
			'presets': presets,
		})

	locations_qs = list(CampusLocation.objects.filter(is_active=True).prefetch_related('sub_locations').order_by('name'))
	locations_payload = []
	for loc in locations_qs:
		subs = [
			{
				'id': s.id,
				'name': s.name,
				'sub_type': s.sub_type,
				'sub_type_label': s.get_sub_type_display(),
			}
			for s in loc.sub_locations.all() if s.is_active
		]
		locations_payload.append({
			'id': loc.id,
			'name': loc.name,
			'code': loc.code,
			'description': loc.description,
			'sub_locations': subs,
		})

	fields_schema = [
		{
			'key': f.field_key,
			'label': f.label,
			'type': f.field_type,
			'category_id': f.category_id if f.category_id else 'global',
			'condition_type': f.condition_type,
			'condition_field_key': f.condition_field_key,
			'condition_operator': f.condition_operator,
			'condition_value': f.condition_value,
			'options': f.options,
			'required': f.required,
			'help_text': f.help_text,
			'max_file_size_mb': f.max_file_size_mb,
		}
		for f in issue_fields
	]

	max_attachment_size_mb = 5
	for f in issue_fields:
		if f.field_key == 'attachment' or f.field_type == IssueFormField.FieldType.FILE:
			max_attachment_size_mb = f.max_file_size_mb
			break

	return render(request, 'tickets/ticket_create.html', {
		'form': form,
		'campus_locations': locations_qs,
		'categories': categories_qs,
		'preselected_category_id': preselected_category_id,
		'categories_payload': categories_payload,
		'locations_payload': locations_payload,
		'fields_schema': fields_schema,
		'urgency_choices': TicketUrgency.choices,
		'issue_fields': issue_fields,
		'max_attachment_size_mb': max_attachment_size_mb,
		'idempotency_key': str(uuid.uuid4()),
	})


@login_required(login_url='accounts:login')
@require_http_methods(['GET', 'POST'])
def issue_form_builder(request):
	if not is_active_admin(request.user):
		return redirect('accounts:dashboard')

	action = request.POST.get('action')

	# Action: Update Core Ticket Field Configuration
	if request.method == 'POST' and action == 'edit_core_field':
		field_key = (request.POST.get('field_key') or '').strip()
		if field_key not in ALLOWED_CORE_FIELD_KEYS:
			messages.error(request, "Invalid core field key.")
			return redirect('tickets:form_builder')

		label = request.POST.get('label', '').strip()[:150]
		placeholder = request.POST.get('placeholder', '').strip()[:255]
		help_text = request.POST.get('help_text', '').strip()[:300]
		required = (request.POST.get('required') in ('1', 'on', 'true'))

		core_setting = CoreFieldSetting.get_setting(field_key)
		if label:
			core_setting.label = label
		core_setting.placeholder = placeholder
		core_setting.help_text = help_text
		core_setting.required = required

		extra = dict(core_setting.extra_config or {})
		if field_key == 'urgency':
			default_u = request.POST.get('default_urgency', 'medium')
			if default_u in dict(TicketUrgency.choices):
				extra['default_urgency'] = default_u
			for key_name, default_val in (
				('sla_low_hours', 24),
				('sla_medium_hours', 8),
				('sla_high_hours', 4),
				('sla_urgent_hours', 1),
			):
				try:
					val = int(request.POST.get(key_name, default_val))
					extra[key_name] = max(1, min(720, val))
				except (ValueError, TypeError):
					pass
		elif field_key == 'title':
			extra['enable_deflection'] = (request.POST.get('enable_deflection') in ('1', 'on', 'true'))
			try:
				extra['max_length'] = max(20, min(200, int(request.POST.get('max_length', 150))))
			except (ValueError, TypeError):
				pass
		elif field_key == 'location':
			extra['room_details_label'] = request.POST.get('room_details_label', 'Room / Lab / Specific Details').strip()[:120]
			extra['room_details_required'] = (request.POST.get('room_details_required') in ('1', 'on', 'true'))
		elif field_key == 'description':
			try:
				extra['rows'] = max(1, min(20, int(request.POST.get('rows', 4))))
			except (ValueError, TypeError):
				pass
		elif field_key == 'attachment':
			try:
				max_mb = max(1, min(25, int(request.POST.get('max_file_size_mb', 5))))
				extra['max_file_size_mb'] = max_mb
				IssueFormField.objects.filter(field_key='attachment').update(max_file_size_mb=max_mb)
			except (ValueError, TypeError):
				pass
			extra['allowed_extensions'] = request.POST.get('allowed_extensions', 'JPG, JPEG, PNG, GIF, WEBP').strip()[:120]

		core_setting.extra_config = extra
		core_setting.save()
		messages.success(request, f"Core field '{core_setting.label}' updated successfully.")
		return redirect('tickets:form_builder')

	# Action: Inline Campus Location Management (Add, Edit, Delete)
	if request.method == 'POST' and action == 'add_campus_location':
		name = request.POST.get('name', '').strip()[:100]
		if name:
			code = slugify(name).upper().replace('-', '_')[:30]
			try:
				CampusLocation.objects.get_or_create(name=name, defaults={'code': code})
				messages.success(request, f"Campus location '{name}' added successfully.")
			except IntegrityError:
				messages.error(request, f"A campus location named '{name}' already exists.")
		return redirect('tickets:form_builder')

	if request.method == 'POST' and action == 'edit_campus_location':
		loc_id = _parse_int(request.POST.get('location_id'))
		name = request.POST.get('name', '').strip()[:100]
		if loc_id and name:
			try:
				updated = CampusLocation.objects.filter(pk=loc_id).update(name=name)
				if updated:
					messages.success(request, f"Campus location updated to '{name}'.")
			except IntegrityError:
				messages.error(request, f"A campus location named '{name}' already exists.")
		return redirect('tickets:form_builder')

	if request.method == 'POST' and action == 'delete_campus_location':
		loc_id = _parse_int(request.POST.get('location_id'))
		if loc_id:
			loc = CampusLocation.objects.filter(pk=loc_id).first()
			if loc:
				name = loc.name
				try:
					loc.delete()
					messages.success(request, f"Campus location '{name}' removed.")
				except ProtectedError:
					messages.error(request, f"Cannot delete '{name}' while classrooms or labs are still attached. Remove its sub-locations first or mark it inactive.")
		return redirect('tickets:form_builder')

	# Action: Add / Configure Question Field
	form = IssueFormFieldForm(request.POST or None)
	if request.method == 'POST' and (not action or action == 'save_field'):
		if form.is_valid():
			saved_field = form.save()
			# Only sync top-level routing categories for the root 'facing_issue_in' selector
			if saved_field.field_key == 'facing_issue_in' and saved_field.options:
				for opt in saved_field.options:
					clean_opt = opt.strip()
					if clean_opt and clean_opt.lower() != 'other':
						Category.objects.get_or_create(
							name=clean_opt,
							defaults={'description': f'Auto-created category from {saved_field.label}'},
						)
			messages.success(request, f"Question '{saved_field.label}' configured successfully.")
			return redirect('tickets:form_builder')

	fields = list(IssueFormField.objects.select_related('category').all().order_by('order', 'id'))
	categories = Category.objects.select_related('incharge_instructor').annotate(ticket_count=Count('tickets')).order_by('name')
	catalog_items = ServiceCatalogItem.objects.select_related('category').all().order_by('order', 'id')

	fields_schema = [
		{
			'id': f.id,
			'key': f.field_key,
			'label': f.label,
			'type': f.field_type,
			'type_display': f.get_field_type_display(),
			'category_id': f.category_id if f.category_id else 'global',
			'category_name': f.category.name if f.category else 'Global',
			'condition_type': f.condition_type,
			'condition_type_display': f.get_condition_type_display(),
			'condition_field_key': f.condition_field_key,
			'condition_operator': f.condition_operator,
			'condition_value': f.condition_value,
			'options': f.options,
			'required': f.required,
			'order': f.order,
			'is_active': f.is_active,
			'help_text': f.help_text,
			'max_file_size_mb': f.max_file_size_mb,
		}
		for f in fields
	]

	core_settings = CoreFieldSetting.get_all_settings()
	max_attachment_size_mb = 5
	if 'attachment' in core_settings and core_settings['attachment'].extra_config:
		max_attachment_size_mb = core_settings['attachment'].extra_config.get('max_file_size_mb', 5)
	else:
		for f in fields:
			if f.field_key == 'attachment' or f.field_type == IssueFormField.FieldType.FILE:
				max_attachment_size_mb = f.max_file_size_mb
				break

	campus_locations = list(CampusLocation.objects.all().order_by('name'))
	dynamic_fields = [f for f in fields if f.field_key not in ('problem_description', 'description', 'attachment')]

	core_settings_payload = {
		'location': {
			'label': core_settings['location'].label,
			'placeholder': core_settings['location'].placeholder,
			'help_text': core_settings['location'].help_text,
			'required': bool(core_settings['location'].required),
			'room_details_label': (core_settings['location'].extra_config or {}).get('room_details_label', 'Room / Lab / Specific Details'),
			'room_details_required': bool((core_settings['location'].extra_config or {}).get('room_details_required', True)),
		},
		'urgency': {
			'label': core_settings['urgency'].label,
			'help_text': core_settings['urgency'].help_text,
			'required': bool(core_settings['urgency'].required),
			'default_urgency': (core_settings['urgency'].extra_config or {}).get('default_urgency', 'medium'),
			'sla_low_hours': (core_settings['urgency'].extra_config or {}).get('sla_low_hours', 24),
			'sla_medium_hours': (core_settings['urgency'].extra_config or {}).get('sla_medium_hours', 8),
			'sla_high_hours': (core_settings['urgency'].extra_config or {}).get('sla_high_hours', 4),
			'sla_urgent_hours': (core_settings['urgency'].extra_config or {}).get('sla_urgent_hours', 1),
		},
		'title': {
			'label': core_settings['title'].label,
			'placeholder': core_settings['title'].placeholder,
			'help_text': core_settings['title'].help_text,
			'required': bool(core_settings['title'].required),
			'max_length': (core_settings['title'].extra_config or {}).get('max_length', 150),
			'enable_deflection': bool((core_settings['title'].extra_config or {}).get('enable_deflection', True)),
		},
		'description': {
			'label': core_settings['description'].label,
			'placeholder': core_settings['description'].placeholder,
			'help_text': core_settings['description'].help_text,
			'required': bool(core_settings['description'].required),
			'rows': (core_settings['description'].extra_config or {}).get('rows', 4),
		},
		'attachment': {
			'label': core_settings['attachment'].label,
			'help_text': core_settings['attachment'].help_text,
			'required': bool(core_settings['attachment'].required),
			'max_file_size_mb': max_attachment_size_mb,
			'allowed_extensions': (core_settings['attachment'].extra_config or {}).get('allowed_extensions', 'JPG, JPEG, PNG, GIF, WEBP'),
		},
	}
	campus_locations_payload = [
		{'id': loc.id, 'name': loc.name, 'is_active': bool(loc.is_active)}
		for loc in campus_locations
	]

	return render(request, 'tickets/form_builder.html', {
		'form': form,
		'fields': fields,
		'dynamic_fields': dynamic_fields,
		'fields_schema': fields_schema,
		'core_settings_payload': core_settings_payload,
		'campus_locations_payload': campus_locations_payload,
		'categories': categories,
		'catalog_items': catalog_items,
		'campus_locations': campus_locations,
		'max_attachment_size_mb': max_attachment_size_mb,
		'core_settings': core_settings,
	})


@login_required(login_url='accounts:login')
@require_http_methods(['GET', 'POST'])
def service_catalog_manager(request):
	if not is_active_admin(request.user):
		return redirect('accounts:dashboard')

	if request.method == 'POST':
		action = request.POST.get('action')
		if action == 'edit':
			item_id = _parse_int(request.POST.get('item_id'))
			if not item_id:
				messages.error(request, "Invalid catalog item ID.")
				return redirect('tickets:catalog_manager')
			item = get_object_or_404(ServiceCatalogItem, pk=item_id)
			form = ServiceCatalogItemForm(request.POST, instance=item)
			if form.is_valid():
				form.save()
				messages.success(request, f"Service catalog item '{item.title}' updated successfully.")
				return redirect('tickets:catalog_manager')
			else:
				errs = '; '.join([f"{k}: {', '.join(v)}" for k, v in form.errors.items()])
				messages.error(request, f"Failed to update service catalog item: {errs}")
		elif action == 'delete':
			item_id = _parse_int(request.POST.get('item_id'))
			if not item_id:
				messages.error(request, "Invalid catalog item ID.")
				return redirect('tickets:catalog_manager')
			item = get_object_or_404(ServiceCatalogItem, pk=item_id)
			title = item.title
			item.delete()
			messages.success(request, f"Catalog item '{title}' deleted.")
			return redirect('tickets:catalog_manager')
		else:
			form = ServiceCatalogItemForm(request.POST)
			if form.is_valid():
				item = form.save()
				messages.success(request, f"Service catalog item '{item.title}' published successfully.")
				return redirect('tickets:catalog_manager')
			else:
				errs = '; '.join([f"{k}: {', '.join(v)}" for k, v in form.errors.items()])
				messages.error(request, f"Please correct errors in form: {errs}")

	form = ServiceCatalogItemForm()
	catalog_items = ServiceCatalogItem.objects.select_related('category').order_by('order', 'id')
	categories = Category.objects.all()
	return render(request, 'tickets/service_catalog.html', {
		'form': form,
		'catalog_items': catalog_items,
		'categories': categories,
	})


@login_required(login_url='accounts:login')
@require_http_methods(['POST'])
def service_catalog_toggle(request, pk):
	if not is_active_admin(request.user):
		return redirect('accounts:dashboard')
	item = get_object_or_404(ServiceCatalogItem, pk=pk)
	action = request.POST.get('action')
	if action == 'toggle_homepage':
		item.show_on_homepage = not item.show_on_homepage
		item.save(update_fields=['show_on_homepage'])
		state = "visible on" if item.show_on_homepage else "hidden from"
		messages.success(request, f"'{item.title}' is now {state} the user homepage.")
	elif action == 'delete':
		item.delete()
		messages.success(request, f"Catalog item '{item.title}' deleted.")
	return redirect('tickets:catalog_manager')


@login_required(login_url='accounts:login')
@require_http_methods(['GET', 'POST'])
def issue_form_field_edit(request, pk):
	if not is_active_admin(request.user):
		return redirect('accounts:dashboard')
	field = get_object_or_404(IssueFormField, pk=pk)
	form = IssueFormFieldForm(request.POST or None, instance=field)
	if request.method == 'POST' and form.is_valid():
		saved_field = form.save()
		if saved_field.field_key == 'facing_issue_in' and saved_field.options:
			for opt in saved_field.options:
				clean_opt = opt.strip()
				if clean_opt and clean_opt.lower() != 'other':
					Category.objects.get_or_create(
						name=clean_opt,
						defaults={'description': f'Auto-created category from {saved_field.label}'},
					)
		messages.success(request, f"Form field '{saved_field.label}' updated successfully.")
		return redirect('tickets:form_builder')

	all_fields = IssueFormField.objects.exclude(pk=field.pk).filter(is_active=True).order_by('order', 'id')
	return render(request, 'tickets/form_field_edit.html', {
		'form': form,
		'field': field,
		'all_fields': all_fields,
	})


@login_required(login_url='accounts:login')
@require_http_methods(['POST'])
def issue_form_field_delete(request, pk):
	if not is_active_admin(request.user):
		return redirect('accounts:dashboard')
	field = get_object_or_404(IssueFormField, pk=pk)
	label = field.label
	field.delete()
	messages.success(request, f"Form field '{label}' removed from form.")
	return redirect('tickets:form_builder')


@login_required(login_url='accounts:login')
def my_tickets(request):
	status_filter = request.GET.get('status', '')
	all_tickets = (
		Ticket.objects.filter(reporter=request.user)
		.select_related('category', 'assigned_instructor', 'assigned_technician')
		.order_by('-created_at')
	)

	stats = all_tickets.aggregate(
		total_count=Count('id'),
		open_count=Count('id', filter=Q(status=TicketStatus.OPEN)),
		in_progress_count=Count('id', filter=Q(status=TicketStatus.IN_PROGRESS)),
		awaiting_confirm_count=Count('id', filter=Q(status=TicketStatus.RESOLVED)),
		resolved_count=Count('id', filter=Q(status__in=[TicketStatus.RESOLVED, TicketStatus.CLOSED])),
		closed_count=Count('id', filter=Q(status=TicketStatus.CLOSED)),
	)

	filtered_tickets = all_tickets
	if status_filter in dict(TicketStatus.choices):
		filtered_tickets = filtered_tickets.filter(status=status_filter)

	paginator = Paginator(filtered_tickets, 15)
	tickets_page = paginator.get_page(request.GET.get('page'))

	for t in tickets_page:
		t.display_technician_name = get_display_technician(t, request.user)[0]
		t.display_instructor_name = get_display_instructor(t, request.user)[0]

	context = {
		'tickets': tickets_page,
		'page_obj': tickets_page,
		'total_count': stats['total_count'] or 0,
		'open_count': stats['open_count'] or 0,
		'in_progress_count': stats['in_progress_count'] or 0,
		'awaiting_confirm_count': stats['awaiting_confirm_count'] or 0,
		'resolved_count': stats['resolved_count'] or 0,
		'closed_count': stats['closed_count'] or 0,
		'selected_status': status_filter,
		'status_choices': TicketStatus.choices,
	}
	return render(request, 'tickets/my_tickets.html', context)


@login_required(login_url='accounts:login')
def user_service_catalog(request):
	catalog_items = (
		ServiceCatalogItem.objects.filter(is_active=True, show_on_homepage=True)
		.select_related('category')
		.order_by('order', 'id')
	)
	return render(request, 'tickets/user_service_catalog.html', {
		'catalog_items': catalog_items,
	})


@login_required(login_url='accounts:login')
@require_http_methods(['GET', 'POST'])
def ticket_edit(request, pk):
	if not is_active_admin(request.user):
		messages.error(request, "Only administrators have permission to edit ticket specifications.")
		return redirect('tickets:detail', pk=pk)

	if request.method == 'POST':
		recalc_categories = []
		with transaction.atomic():
			ticket = get_object_or_404(
				Ticket.objects.select_for_update(of=('self',)).select_related(
					'category', 'campus_location', 'assigned_instructor', 'assigned_technician'
				),
				pk=pk,
			)

			# Optimistic concurrency lock against simultaneous admin/technician edits
			expected_updated_at = (request.POST.get('expected_updated_at') or '').strip()
			if expected_updated_at and ticket.updated_at and expected_updated_at != ticket.updated_at.isoformat():
				messages.warning(
					request,
					f"Ticket #{ticket.ticket_number} was modified by another user while you were editing. "
					"Please review the latest values and submit again."
				)
				return redirect('tickets:edit', pk=ticket.pk)

			old_category = ticket.category
			old_urgency = ticket.urgency
			old_status = ticket.status
			old_values = {
				'title': ticket.title,
				'description': ticket.description,
				'category': str(ticket.category.name if ticket.category else ''),
				'urgency': ticket.get_urgency_display(),
				'campus_location': str(ticket.campus_location.name if ticket.campus_location else ''),
				'location_details': ticket.location_details or '',
				'location': ticket.location,
				'assigned_instructor': str(ticket.assigned_instructor.username if ticket.assigned_instructor else ''),
				'assigned_technician': str(ticket.assigned_technician.username if ticket.assigned_technician else ''),
				'status': ticket.get_status_display(),
			}

			form = AdminTicketForm(request.POST, instance=ticket)
			if form.is_valid():
				updated_ticket = form.save(commit=False)

				# Lock urgency if Admin explicitly overrode it so auto-priority won't revert it
				if updated_ticket.urgency != old_urgency:
					updated_ticket.is_urgency_locked = True

				# Keep lifecycle timestamps coherent with status changes
				if updated_ticket.status == TicketStatus.RESOLVED and old_status != TicketStatus.RESOLVED:
					updated_ticket.resolved_at = timezone.now()
				elif updated_ticket.status == TicketStatus.CLOSED:
					if not updated_ticket.resolved_at:
						updated_ticket.resolved_at = timezone.now()
					if not updated_ticket.closed_at:
						updated_ticket.closed_at = timezone.now()
				elif updated_ticket.status in (TicketStatus.OPEN, TicketStatus.IN_PROGRESS):
					if old_status in (TicketStatus.RESOLVED, TicketStatus.CLOSED):
						updated_ticket.resolved_at = None
						updated_ticket.closed_at = None

				updated_ticket.save()

				field_labels = {
					'title': 'Title',
					'description': 'Description',
					'category': 'Category',
					'urgency': 'Urgency',
					'campus_location': 'Campus Block',
					'location_details': 'Location Details',
					'location': 'Location',
					'assigned_instructor': 'Incharge (Instructor)',
					'assigned_technician': 'Technician',
					'status': 'Status',
				}

				new_values = {
					'title': updated_ticket.title,
					'description': updated_ticket.description,
					'category': str(updated_ticket.category.name if updated_ticket.category else ''),
					'urgency': updated_ticket.get_urgency_display(),
					'campus_location': str(updated_ticket.campus_location.name if updated_ticket.campus_location else ''),
					'location_details': updated_ticket.location_details or '',
					'location': updated_ticket.location,
					'assigned_instructor': str(updated_ticket.assigned_instructor.username if updated_ticket.assigned_instructor else ''),
					'assigned_technician': str(updated_ticket.assigned_technician.username if updated_ticket.assigned_technician else ''),
					'status': updated_ticket.get_status_display(),
				}

				history_items = [
					TicketHistory(
						ticket=updated_ticket,
						changed_by=request.user,
						field_name=f_label,
						old_value=old_values.get(f_key, ''),
						new_value=new_values.get(f_key, ''),
					)
					for f_key, f_label in field_labels.items()
					if old_values.get(f_key, '') != new_values.get(f_key, '')
				]
				if history_items:
					TicketHistory.objects.bulk_create(history_items)

				if old_category != updated_ticket.category or old_status != updated_ticket.status:
					if old_category:
						recalc_categories.append(old_category)
					if updated_ticket.category and updated_ticket.category != old_category:
						recalc_categories.append(updated_ticket.category)

				messages.success(request, f"Ticket #{updated_ticket.ticket_number} updated successfully.")
			else:
				return render(request, 'tickets/ticket_edit.html', {
					'form': form,
					'ticket': ticket,
				})

		if recalc_categories:
			from .services import recalculate_category_priority
			for cat_obj in recalc_categories:
				recalculate_category_priority(cat_obj, actor=request.user)

		return redirect('tickets:detail', pk=pk)

	ticket = get_object_or_404(Ticket, pk=pk)
	form = AdminTicketForm(instance=ticket)
	return render(request, 'tickets/ticket_edit.html', {
		'form': form,
		'ticket': ticket,
	})


@login_required(login_url='accounts:login')
@require_http_methods(['POST'])
def ticket_allocate_technician(request, pk):
	"""Allow the Category Incharge (Instructor) or Admin to allocate an active technician atomically."""
	tech_id = _parse_int(request.POST.get('technician') or request.POST.get('technician_id'))
	is_admin = is_active_admin(request.user)

	with transaction.atomic():
		ticket = get_object_or_404(
			Ticket.objects.select_for_update(of=('self',)).select_related('category', 'reporter', 'assigned_instructor'),
			pk=pk,
		)
		is_instructor = _is_active_role(request.user, UserRole.INSTRUCTOR) and (
			ticket.assigned_instructor_id == request.user.id
			or (ticket.assigned_instructor_id is None and ticket.category and ticket.category.incharge_instructor_id == request.user.id)
		)

		if not (is_instructor or is_admin):
			messages.error(request, "Only the assigned Issue Incharge or an Administrator can allocate a technician.")
			return redirect('accounts:dashboard')

		if not is_admin and ticket.status in (TicketStatus.RESOLVED, TicketStatus.CLOSED):
			messages.warning(request, "Resolved or closed tickets cannot be reallocated.")
			return redirect('tickets:detail', pk=ticket.pk)

		technician = None
		if tech_id:
			technician = User.objects.filter(
				pk=tech_id,
				is_active=True,
				profile__role=UserRole.TECHNICIAN,
				profile__is_active=True,
				profile__is_suspended=False,
			).select_related('profile').first()

		if not technician:
			messages.error(request, "Please select an active technician to allocate.")
			return redirect('tickets:detail', pk=ticket.pk)

		if not ticket.assigned_instructor_id and is_instructor:
			ticket.assigned_instructor = request.user
			ticket.save(update_fields=['assigned_instructor', 'updated_at'])

		ticket.allocate_technician(technician, assigned_by=request.user)

	tech_label = technician.get_full_name() or technician.username
	messages.success(request, f"Ticket #{ticket.ticket_number} has been allocated to {tech_label}. Notification queued.")
	return _safe_redirect(request, request.POST.get('next'), 'tickets:detail', pk=ticket.pk)


@login_required(login_url='accounts:login')
def ticket_detail(request, pk):
	ticket = get_object_or_404(
		Ticket.objects.select_related(
			'reporter',
			'assigned_instructor',
			'assigned_technician',
			'category',
			'category__incharge_instructor',
			'campus_location',
		),
		pk=pk,
	)
	viewer_role = get_ticket_viewer_role(ticket, request.user)
	if viewer_role is None:
		messages.error(request, "You do not have permission to view this ticket.")
		return redirect('accounts:dashboard')

	is_admin = (viewer_role == 'admin')
	is_reporter = (ticket.reporter_id == request.user.id)
	is_technician = (
		_is_active_role(request.user, UserRole.TECHNICIAN)
		and ticket.assigned_technician_id == request.user.id
	)
	is_instructor = (
		_is_active_role(request.user, UserRole.INSTRUCTOR)
		and (
			ticket.assigned_instructor_id == request.user.id
			or (ticket.assigned_instructor_id is None and ticket.category and ticket.category.incharge_instructor_id == request.user.id)
		)
	)

	# Mark unread notifications for this ticket and user as read (targeted UPDATE only)
	TicketNotification.objects.filter(ticket=ticket, recipient=request.user, is_read=False).update(is_read=True)

	# 5-Stage Visual Progress Pipeline
	step_submitted = True
	step_assigned = bool(ticket.assigned_technician_id)
	step_in_progress = (ticket.status in [TicketStatus.IN_PROGRESS, TicketStatus.RESOLVED, TicketStatus.CLOSED])
	step_resolved = (ticket.status in [TicketStatus.RESOLVED, TicketStatus.CLOSED])
	step_closed = (ticket.status == TicketStatus.CLOSED)

	if is_admin:
		status_choices = [
			(TicketStatus.OPEN, 'Open'),
			(TicketStatus.IN_PROGRESS, 'In Progress'),
			(TicketStatus.RESOLVED, 'Resolved (Submit for Client Confirmation)'),
		]
	elif is_technician and ticket.status != TicketStatus.CLOSED:
		status_choices = [
			(TicketStatus.IN_PROGRESS, 'In Progress'),
			(TicketStatus.RESOLVED, 'Resolved (Submit for Client Confirmation)'),
		]
		if ticket.status == TicketStatus.OPEN:
			status_choices.insert(0, (TicketStatus.OPEN, 'Open'))
	else:
		status_choices = []

	awaiting_client_confirmation = (ticket.status == TicketStatus.RESOLVED and is_reporter)
	latest_resolution_comment = ticket.comments.filter(content__icontains='Resolved').order_by('-created_at').first()

	comments = list(ticket.comments.select_related('author', 'author__profile').order_by('created_at'))
	for comment in comments:
		comment.display_actor_name, comment.display_actor_badge, comment.display_actor_class = get_display_actor(
			ticket, comment.author, request.user
		)
	history_entries = [
		get_display_history_entry(ticket, item, request.user)
		for item in ticket.history.select_related('changed_by', 'changed_by__profile').order_by('-changed_at')
	]

	available_technicians = []
	can_allocate_technician = (
		(is_admin and ticket.status != TicketStatus.CLOSED)
		or (is_instructor and ticket.status not in (TicketStatus.RESOLVED, TicketStatus.CLOSED))
	)
	if can_allocate_technician:
		available_technicians = User.objects.filter(
			is_active=True,
			profile__role=UserRole.TECHNICIAN,
			profile__is_active=True,
			profile__is_suspended=False,
		).select_related('profile').order_by('first_name', 'last_name', 'username')

	rep_name, rep_sub, rep_visible = get_display_reporter(ticket, request.user)
	tech_name, tech_sub, tech_visible = get_display_technician(ticket, request.user)
	inst_name, inst_sub, inst_visible = get_display_instructor(ticket, request.user)

	context = {
		'ticket': ticket,
		'display_reporter_name': rep_name,
		'display_reporter_sub': rep_sub,
		'display_reporter_visible': rep_visible,
		'display_technician_name': tech_name,
		'display_technician_sub': tech_sub,
		'display_technician_visible': tech_visible,
		'display_instructor_name': inst_name,
		'display_instructor_sub': inst_sub,
		'display_instructor_visible': inst_visible,
		'comments': comments,
		'history': history_entries,
		'status_choices': status_choices,
		'available_technicians': available_technicians,
		'can_allocate_technician': can_allocate_technician,
		'can_update_status': (is_technician and ticket.status != TicketStatus.CLOSED) or is_admin,
		'can_force_close': is_admin and ticket.status != TicketStatus.CLOSED,
		'is_reporter': is_reporter,
		'is_technician': is_technician,
		'is_instructor': is_instructor,
		'is_admin': is_admin,
		'awaiting_client_confirmation': awaiting_client_confirmation,
		'latest_resolution_comment': latest_resolution_comment,
		'step_submitted': step_submitted,
		'step_assigned': step_assigned,
		'step_in_progress': step_in_progress,
		'step_resolved': step_resolved,
		'step_closed': step_closed,
	}
	return render(request, 'tickets/ticket_detail.html', context)


@login_required(login_url='accounts:login')
@require_http_methods(['GET'])
def ticket_attachment_download(request, pk):
	"""Authenticated object-level download endpoint for ticket attachments."""
	ticket = get_object_or_404(
		Ticket.objects.select_related('category', 'reporter', 'assigned_instructor', 'assigned_technician'),
		pk=pk,
	)
	if not can_view_ticket(ticket, request.user):
		return HttpResponseForbidden("You do not have permission to access this attachment.")
	return _serve_protected_attachment(request, ticket.attachment, f"ticket_{ticket.ticket_number}_attachment")


@login_required(login_url='accounts:login')
@require_http_methods(['GET'])
def comment_attachment_download(request, pk):
	"""Authenticated object-level download endpoint for ticket comment attachments."""
	comment = get_object_or_404(
		TicketComment.objects.select_related(
			'ticket',
			'ticket__category',
			'ticket__reporter',
			'ticket__assigned_instructor',
			'ticket__assigned_technician',
		),
		pk=pk,
	)
	if not can_view_ticket(comment.ticket, request.user):
		return HttpResponseForbidden("You do not have permission to access this attachment.")
	return _serve_protected_attachment(
		request,
		comment.attachment,
		f"ticket_{comment.ticket.ticket_number}_comment_{comment.pk}",
	)


@login_required(login_url='accounts:login')
@require_http_methods(['POST'])
def ticket_update_status(request, pk):
	is_admin = is_active_admin(request.user)
	new_status = request.POST.get('status')
	comment_text = request.POST.get('comment', '').strip()
	attachment = request.FILES.get('attachment')
	valid_statuses = dict(TicketStatus.choices)

	should_send_resolved_email = False
	should_recalc_category = None
	detail_url = f"{reverse('tickets:detail', kwargs={'pk': pk})}#status"

	with transaction.atomic():
		ticket = get_object_or_404(
			Ticket.objects.select_for_update(of=('self',)).select_related(
				'category', 'category__incharge_instructor', 'assigned_instructor', 'assigned_technician', 'reporter'
			),
			pk=pk,
		)
		is_technician = (
			_is_active_role(request.user, UserRole.TECHNICIAN)
			and ticket.assigned_technician_id == request.user.id
		)

		if not (is_technician or is_admin):
			messages.error(request, "You do not have permission to update this ticket's status.")
			return redirect('accounts:dashboard')

		if not is_admin and ticket.status == TicketStatus.CLOSED:
			messages.error(request, "Closed tickets cannot be modified by technicians.")
			return redirect('tickets:detail', pk=ticket.pk)

		if not is_admin and new_status == TicketStatus.CLOSED:
			messages.error(
				request,
				"Technicians cannot mark tickets directly as Closed. Mark as 'Resolved' so the client who reported the issue can verify and confirm closure.",
			)
			return redirect('tickets:detail', pk=ticket.pk)

		status_changed = bool(new_status in valid_statuses and new_status != ticket.status)

		# Validate attachment comment upfront BEFORE mutating status so invalid uploads roll back cleanly
		pending_comment = None
		if comment_text or attachment:
			display_after = valid_statuses[new_status] if status_changed else ticket.get_status_display()
			pending_comment = TicketComment(
				ticket=ticket,
				author=request.user,
				content=comment_text or f"Status updated to {display_after}.",
				attachment=attachment,
			)
			try:
				pending_comment.full_clean()
			except ValidationError as e:
				err_msg = "; ".join(e.messages) if hasattr(e, 'messages') else str(e)
				messages.error(request, f"Attachment error: {err_msg}")
				return redirect(detail_url)

		if status_changed:
			old_status = ticket.status
			old_display = ticket.get_status_display()
			new_display = valid_statuses[new_status]

			ticket.status = new_status
			if new_status == TicketStatus.RESOLVED:
				ticket.resolved_at = timezone.now()
			elif new_status == TicketStatus.CLOSED:
				if not ticket.resolved_at:
					ticket.resolved_at = timezone.now()
				ticket.closed_at = timezone.now()
			elif new_status in (TicketStatus.OPEN, TicketStatus.IN_PROGRESS):
				ticket.resolved_at = None
				ticket.closed_at = None
			ticket.save()

			TicketHistory.objects.create(
				ticket=ticket,
				changed_by=request.user,
				field_name='status',
				old_value=old_display,
				new_value=new_display,
			)
			active_statuses = {TicketStatus.OPEN, TicketStatus.IN_PROGRESS}
			if (old_status in active_statuses) != (new_status in active_statuses):
				should_recalc_category = ticket.category

			if pending_comment is not None:
				pending_comment.save()
				pending_comment = None

			if new_status == TicketStatus.RESOLVED:
				TicketNotification.objects.create(
					recipient=ticket.reporter,
					ticket=ticket,
					title=f"Ticket #{ticket.ticket_number} Marked as Resolved",
					message=f"The assigned technician has resolved your ticket '{ticket.title}'. Please verify the fix and confirm closure or reopen.",
					notification_type=TicketNotification.NotificationType.RESOLVED,
				)
				incharge = ticket.assigned_instructor or (ticket.category.incharge_instructor if ticket.category else None)
				if incharge and incharge != request.user and incharge != ticket.reporter:
					TicketNotification.objects.create(
						recipient=incharge,
						ticket=ticket,
						title=f"Ticket #{ticket.ticket_number} Submitted for Client Verification",
						message=f"Ticket #{ticket.ticket_number} ('{ticket.title}') was marked Resolved and is awaiting reporter confirmation.",
						notification_type=TicketNotification.NotificationType.RESOLVED,
					)
				should_send_resolved_email = True
				messages.success(
					request,
					f"Ticket #{ticket.ticket_number} marked as Resolved. The reporter has been notified via email and dashboard to verify and confirm closure.",
				)
			else:
				if ticket.reporter != request.user:
					TicketNotification.objects.create(
						recipient=ticket.reporter,
						ticket=ticket,
						title=f"Ticket #{ticket.ticket_number} Status Updated",
						message=f"Ticket status changed to {new_display}.",
						notification_type=TicketNotification.NotificationType.COMMENT,
					)
				messages.success(request, f"Ticket #{ticket.ticket_number} status updated to {new_display}.")
		elif pending_comment is not None:
			pending_comment.save()
			messages.success(request, "Status note added successfully.")

	if should_recalc_category is not None:
		from .services import recalculate_category_priority
		recalculate_category_priority(should_recalc_category, actor=request.user)

	if should_send_resolved_email:
		try:
			from .services import send_ticket_resolved_email
			send_ticket_resolved_email(ticket, resolution_notes=comment_text)
		except Exception as e:
			logger.error("Failed to dispatch resolution email: %s", e)

	return redirect(detail_url)


@login_required(login_url='accounts:login')
@require_http_methods(['POST'])
def ticket_confirm_resolution(request, pk):
	"""Strictly reporter-only confirmation to Close or Reopen a RESOLVED ticket (plus Admin emergency Force Close)."""
	is_admin = is_active_admin(request.user)
	action = request.POST.get('action')
	should_recalc_category = None
	should_send_reopen_email = False
	reopen_reason_for_email = ''

	with transaction.atomic():
		ticket = get_object_or_404(
			Ticket.objects.select_for_update(of=('self',)).select_related(
				'category', 'category__incharge_instructor', 'assigned_instructor', 'assigned_technician', 'reporter'
			),
			pk=pk,
		)
		is_reporter = (ticket.reporter_id == request.user.id)
		incharge = ticket.assigned_instructor or (ticket.category.incharge_instructor if ticket.category else None)

		if action == 'force_close':
			if not is_admin:
				messages.error(request, "Only an administrator can perform an emergency force close.")
				return redirect('tickets:detail', pk=ticket.pk)
			if ticket.status == TicketStatus.CLOSED:
				messages.info(request, f"Ticket #{ticket.ticket_number} is already closed.")
				return redirect('tickets:detail', pk=ticket.pk)

			old_display = ticket.get_status_display()
			now = timezone.now()
			ticket.status = TicketStatus.CLOSED
			if not ticket.resolved_at:
				ticket.resolved_at = now
			ticket.closed_at = now
			ticket.save()

			TicketHistory.objects.create(
				ticket=ticket,
				changed_by=request.user,
				field_name='status',
				old_value=old_display,
				new_value='Closed (Admin Override)',
			)
			reason = request.POST.get('closing_notes', '').strip()
			note = "Ticket force-closed by Administrator."
			if reason:
				note += f"\nAdmin Note: {reason}"
			TicketComment.objects.create(ticket=ticket, author=request.user, content=note)
			should_recalc_category = ticket.category
			messages.success(request, f"Ticket #{ticket.ticket_number} has been force-closed by Admin.")

		elif action in ('confirm_close', 'reopen'):
			if not is_reporter:
				messages.error(request, "Only the user who opened this ticket can verify, close, or reopen it.")
				return redirect('tickets:detail', pk=ticket.pk)

			if ticket.status != TicketStatus.RESOLVED:
				messages.warning(
					request,
					f"Ticket #{ticket.ticket_number} is currently '{ticket.get_status_display()}' and is not awaiting resolution confirmation.",
				)
				return redirect('tickets:detail', pk=ticket.pk)

			if action == 'confirm_close':
				old_display = ticket.get_status_display()
				ticket.status = TicketStatus.CLOSED
				ticket.closed_at = timezone.now()
				ticket.save()

				TicketHistory.objects.create(
					ticket=ticket,
					changed_by=request.user,
					field_name='status',
					old_value=old_display,
					new_value=TicketStatus.CLOSED.label,
				)

				feedback = request.POST.get('closing_notes', '').strip()
				comment_body = "Resolution confirmed by the reporter. Ticket closed."
				if feedback:
					comment_body += f"\nReporter Feedback: {feedback}"

				TicketComment.objects.create(
					ticket=ticket,
					author=request.user,
					content=comment_body,
				)

				notified_ids = set()
				for staff_user in (ticket.assigned_technician, incharge):
					if staff_user and staff_user.id != request.user.id and staff_user.id not in notified_ids:
						notified_ids.add(staff_user.id)
						TicketNotification.objects.create(
							recipient=staff_user,
							ticket=ticket,
							title=f"Ticket #{ticket.ticket_number} Confirmed & Closed",
							message=f"The reporter has verified the fix and confirmed closure of Ticket #{ticket.ticket_number}.",
							notification_type=TicketNotification.NotificationType.CLOSED,
						)

				should_recalc_category = ticket.category
				messages.success(request, f"Thank you! You have confirmed the resolution and closed Ticket #{ticket.ticket_number}.")

			elif action == 'reopen':
				reopen_reason = request.POST.get('reopen_reason', '').strip()
				if not reopen_reason:
					messages.error(request, "Please provide an explanation describing why the issue is not yet resolved.")
					return redirect('tickets:detail', pk=ticket.pk)

				# Validate reopen comment & optional attachment BEFORE mutating ticket status
				attachment = request.FILES.get('reopen_attachment')
				comment = TicketComment(
					ticket=ticket,
					author=request.user,
					content=f"ISSUE REOPENED BY REPORTER:\n{reopen_reason}",
					attachment=attachment,
				)
				try:
					comment.full_clean()
				except ValidationError as e:
					err_msg = "; ".join(e.messages) if hasattr(e, 'messages') else str(e)
					messages.error(request, f"Attachment error: {err_msg}")
					return redirect('tickets:detail', pk=ticket.pk)

				old_display = ticket.get_status_display()
				ticket.status = TicketStatus.IN_PROGRESS if ticket.assigned_technician_id else TicketStatus.OPEN
				ticket.resolved_at = None
				ticket.closed_at = None
				ticket.save()

				TicketHistory.objects.create(
					ticket=ticket,
					changed_by=request.user,
					field_name='status',
					old_value=old_display,
					new_value=f"{ticket.get_status_display()} (Reopened by reporter)",
				)
				comment.save()

				notified_ids = set()
				for staff_user in (incharge, ticket.assigned_technician):
					if staff_user and staff_user.id != request.user.id and staff_user.id not in notified_ids:
						notified_ids.add(staff_user.id)
						TicketNotification.objects.create(
							recipient=staff_user,
							ticket=ticket,
							title=f"Ticket #{ticket.ticket_number} Reopened by Reporter",
							message=f"The reporter indicated Ticket #{ticket.ticket_number} is not yet solved: \"{reopen_reason[:160]}\"",
							notification_type=TicketNotification.NotificationType.REOPENED,
						)

				should_recalc_category = ticket.category
				should_send_reopen_email = True
				reopen_reason_for_email = reopen_reason
				messages.warning(
					request,
					f"Ticket #{ticket.ticket_number} has been reopened. Both the Issue Incharge and Assigned Technician have been notified via email and dashboard.",
				)
		else:
			messages.error(request, "Invalid ticket confirmation action.")
			return redirect('tickets:detail', pk=ticket.pk)

	if should_recalc_category is not None:
		from .services import recalculate_category_priority
		recalculate_category_priority(should_recalc_category, actor=request.user)

	if should_send_reopen_email:
		try:
			from .services import send_ticket_reopened_email
			send_ticket_reopened_email(ticket, reopen_reason=reopen_reason_for_email)
		except Exception as e:
			logger.error("Failed to dispatch reopen email: %s", e)

	return redirect('tickets:detail', pk=ticket.pk)


@login_required(login_url='accounts:login')
@require_http_methods(['POST'])
def ticket_add_comment(request, pk):
	ticket = get_object_or_404(
		Ticket.objects.select_related('category', 'category__incharge_instructor', 'assigned_instructor', 'assigned_technician', 'reporter'),
		pk=pk,
	)
	viewer_role = get_ticket_viewer_role(ticket, request.user)
	if viewer_role is None:
		messages.error(request, "You do not have permission to comment on this ticket.")
		return redirect('accounts:dashboard')

	if ticket.status == TicketStatus.CLOSED and viewer_role != 'admin':
		messages.warning(request, "Closed tickets can no longer receive new messages.")
		return redirect('tickets:detail', pk=ticket.pk)

	content = request.POST.get('content', '').strip()
	attachment = request.FILES.get('attachment')

	if content or attachment:
		try:
			comment = TicketComment(
				ticket=ticket,
				author=request.user,
				content=content,
				attachment=attachment,
			)
			comment.full_clean()
			comment.save()
		except ValidationError as e:
			err_msg = "; ".join(e.messages) if hasattr(e, 'messages') else str(e)
			messages.error(request, f"Attachment error: {err_msg}")
			return redirect('tickets:detail', pk=ticket.pk)

		incharge = ticket.assigned_instructor or (ticket.category.incharge_instructor if ticket.category else None)
		if viewer_role == 'reporter':
			recipients = [ticket.assigned_technician, incharge]
		elif viewer_role == 'technician':
			recipients = [ticket.reporter, incharge]
		elif viewer_role == 'instructor':
			recipients = [ticket.reporter, ticket.assigned_technician]
		else:
			recipients = [ticket.reporter, ticket.assigned_technician, incharge]

		notified_ids = set()
		for recipient in recipients:
			if recipient and recipient.id != request.user.id and recipient.id not in notified_ids:
				notified_ids.add(recipient.id)
				TicketNotification.objects.create(
					recipient=recipient,
					ticket=ticket,
					title=f"New Message on Ticket #{ticket.ticket_number}",
					message=f"New message on Ticket #{ticket.ticket_number}: {content[:120]}{'...' if len(content) > 120 else ''}",
					notification_type=TicketNotification.NotificationType.COMMENT,
				)

		messages.success(request, "Message posted successfully.")
	else:
		messages.error(request, "Message content cannot be empty.")

	return redirect(f"{reverse('tickets:detail', kwargs={'pk': ticket.pk})}#activity")


@login_required(login_url='accounts:login')
def notification_mark_read(request, pk):
	notif = get_object_or_404(TicketNotification, pk=pk, recipient=request.user)
	if not notif.is_read:
		TicketNotification.objects.filter(pk=notif.pk, recipient=request.user).update(is_read=True)
	if notif.ticket_id:
		return redirect('tickets:detail', pk=notif.ticket_id)
	return redirect('accounts:dashboard')


@login_required(login_url='accounts:login')
@require_http_methods(['POST'])
def notifications_clear_all(request):
	TicketNotification.objects.filter(recipient=request.user, is_read=False).update(is_read=True)
	messages.success(request, "All notifications marked as read.")
	return _safe_redirect(request, request.META.get('HTTP_REFERER'), 'accounts:dashboard')


@login_required(login_url='accounts:login')
def solutions_list(request):
	"""Knowledge base & self-help troubleshooting guides for students, faculty, and staff."""
	target = (request.GET.get('target') or request.GET.get('category') or 'all').strip().lower()
	query = request.GET.get('q', '').strip()

	solutions_qs = SolutionArticle.objects.filter(is_active=True).select_related('category').order_by('order', 'id')

	if target in [t.value for t in SolutionArticle.TargetCategory]:
		solutions_qs = solutions_qs.filter(target_category=target)

	if query:
		solutions_qs = solutions_qs.filter(
			Q(title__icontains=query) |
			Q(summary__icontains=query) |
			Q(symptoms__icontains=query) |
			Q(solution_steps__icontains=query) |
			Q(verification_checklist__icontains=query)
		)

	agg = SolutionArticle.objects.filter(is_active=True).aggregate(
		all=Count('id'),
		wifi_lan=Count('id', filter=Q(target_category=SolutionArticle.TargetCategory.WIFI_LAN)),
		seb=Count('id', filter=Q(target_category=SolutionArticle.TargetCategory.SEB)),
		hardware=Count('id', filter=Q(target_category=SolutionArticle.TargetCategory.HARDWARE)),
		hostel=Count('id', filter=Q(target_category=SolutionArticle.TargetCategory.HOSTEL)),
	)
	categories_count = {k: (v or 0) for k, v in agg.items()}

	can_manage = is_active_admin(request.user) or _is_active_role(request.user, UserRole.TECHNICIAN)

	paginator = Paginator(solutions_qs, 12)
	solutions_page = paginator.get_page(request.GET.get('page'))

	return render(request, 'tickets/solutions_list.html', {
		'solutions': solutions_page,
		'page_obj': solutions_page,
		'selected_target': target,
		'query': query,
		'categories_count': categories_count,
		'target_choices': SolutionArticle.TargetCategory.choices,
		'can_manage': can_manage,
	})


@login_required(login_url='accounts:login')
@require_http_methods(['POST'])
def solution_feedback(request, pk):
	"""Records helpful feedback atomically (deduplicated per session to prevent vote inflation)."""
	solution = get_object_or_404(SolutionArticle, pk=pk, is_active=True)
	voted_ids = set(request.session.get('voted_solutions', []))
	if solution.pk not in voted_ids:
		SolutionArticle.objects.filter(pk=solution.pk).update(helpful_count=F('helpful_count') + 1)
		voted_ids.add(solution.pk)
		request.session['voted_solutions'] = list(voted_ids)
		solution.refresh_from_db(fields=['helpful_count'])

	if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.POST.get('ajax') or request.META.get('HTTP_X_REQUESTED_WITH') == 'XMLHttpRequest':
		return JsonResponse({'success': True, 'status': 'ok', 'helpful_count': solution.helpful_count})

	messages.success(request, f"Thank you for confirming! We're glad '{solution.title}' resolved your issue without needing a ticket.")
	return _safe_redirect(request, request.META.get('HTTP_REFERER'), 'tickets:solutions_list')


@login_required(login_url='accounts:login')
@require_http_methods(['GET', 'POST'])
def admin_solutions_manager(request):
	"""Admin & active Technician control center for publishing and managing self-help troubleshooting guides."""
	is_admin = is_active_admin(request.user)
	is_tech = _is_active_role(request.user, UserRole.TECHNICIAN)

	if not (is_admin or is_tech):
		return redirect('accounts:dashboard')

	if request.method == 'POST':
		action = request.POST.get('action')
		if action == 'create':
			form = SolutionArticleForm(request.POST)
			if form.is_valid():
				art = form.save()
				messages.success(request, f"Solution guide '{art.title}' published successfully.")
				return redirect('tickets:admin_solutions')
			else:
				messages.error(request, "Please correct the errors in the solution guide form.")
		elif action == 'toggle_active':
			art_id = _parse_int(request.POST.get('article_id') or request.POST.get('solution_id'))
			if not art_id:
				messages.error(request, "Invalid solution article ID.")
				return redirect('tickets:admin_solutions')
			art = get_object_or_404(SolutionArticle, pk=art_id)
			art.is_active = not art.is_active
			art.save(update_fields=['is_active'])
			state = "published" if art.is_active else "hidden"
			messages.success(request, f"Solution guide '{art.title}' is now {state}.")
			return redirect('tickets:admin_solutions')
		elif action == 'delete':
			art_id = _parse_int(request.POST.get('article_id') or request.POST.get('solution_id'))
			if not art_id:
				messages.error(request, "Invalid solution article ID.")
				return redirect('tickets:admin_solutions')
			art = get_object_or_404(SolutionArticle, pk=art_id)
			title = art.title
			art.delete()
			messages.success(request, f"Solution guide '{title}' was deleted.")
			return redirect('tickets:admin_solutions')

	form = SolutionArticleForm()
	solutions = list(SolutionArticle.objects.select_related('category').order_by('order', 'id'))
	categories = Category.objects.all()
	total_deflected = sum(s.helpful_count for s in solutions)

	return render(request, 'tickets/admin_solutions.html', {
		'form': form,
		'solutions': solutions,
		'categories': categories,
		'total_deflected': total_deflected,
		'is_admin': is_admin,
		'is_technician': is_tech,
	})


@login_required(login_url='accounts:login')
@require_http_methods(['GET', 'POST'])
def admin_solution_edit(request, pk):
	"""Admin & active Technician edit view for a specific solution article."""
	is_admin = is_active_admin(request.user)
	is_tech = _is_active_role(request.user, UserRole.TECHNICIAN)

	if not (is_admin or is_tech):
		return redirect('accounts:dashboard')

	article = get_object_or_404(SolutionArticle, pk=pk)
	form = SolutionArticleForm(request.POST or None, instance=article)
	if request.method == 'POST' and form.is_valid():
		form.save()
		messages.success(request, f"Solution guide '{article.title}' updated successfully.")
		return redirect('tickets:admin_solutions')

	return render(request, 'tickets/admin_solution_edit.html', {
		'form': form,
		'article': article,
		'is_admin': is_admin,
		'is_technician': is_tech,
	})


@login_required(login_url='accounts:login')
@require_http_methods(['GET', 'POST'])
def admin_locations(request):
	"""Admin manager for campus buildings, blocks, and nested sub-locations (classrooms/labs)."""
	if not is_active_admin(request.user):
		messages.error(request, "Only administrators have permission to manage campus locations.")
		return redirect('accounts:dashboard')

	if not CampusLocation.objects.exists():
		CampusSubLocation.ensure_default_locations_and_rooms()

	valid_sub_types = set(CampusSubLocation.SubType.values)

	if request.method == 'POST':
		action = request.POST.get('action', 'create')
		if action == 'create':
			form = CampusLocationForm(request.POST)
			if form.is_valid():
				loc = form.save()
				messages.success(request, f"Campus location '{loc.name}' created successfully.")
				return redirect('tickets:admin_locations')
			else:
				messages.error(request, "Please correct the errors in the campus location form.")
		elif action == 'edit':
			loc_id = _parse_int(request.POST.get('location_id'))
			if not loc_id:
				messages.error(request, "Invalid location ID.")
				return redirect('tickets:admin_locations')
			loc = get_object_or_404(CampusLocation, pk=loc_id)
			form = CampusLocationForm(request.POST, instance=loc)
			if form.is_valid():
				form.save()
				messages.success(request, f"Campus location '{loc.name}' updated successfully.")
				return redirect('tickets:admin_locations')
			else:
				messages.error(request, "Failed to update campus location. Please verify inputs.")
		elif action == 'toggle_active':
			loc_id = _parse_int(request.POST.get('location_id'))
			if not loc_id:
				messages.error(request, "Invalid location ID.")
				return redirect('tickets:admin_locations')
			loc = get_object_or_404(CampusLocation, pk=loc_id)
			loc.is_active = not loc.is_active
			loc.save(update_fields=['is_active'])
			state = "active" if loc.is_active else "inactive"
			messages.success(request, f"Location '{loc.name}' is now {state}.")
			return redirect('tickets:admin_locations')
		elif action == 'delete':
			loc_id = _parse_int(request.POST.get('location_id'))
			if not loc_id:
				messages.error(request, "Invalid location ID.")
				return redirect('tickets:admin_locations')
			loc = get_object_or_404(CampusLocation, pk=loc_id)
			name = loc.name
			try:
				loc.delete()
				messages.success(request, f"Campus location '{name}' deleted successfully.")
			except ProtectedError:
				messages.error(request, f"Cannot delete '{name}' while classrooms or labs exist under it. Remove its sub-locations first or mark it inactive.")
			return redirect('tickets:admin_locations')
		elif action == 'add_sub_location':
			loc_id = _parse_int(request.POST.get('location_id'))
			sub_name = (request.POST.get('sub_name') or '').strip()[:120]
			sub_type = (request.POST.get('sub_type') or CampusSubLocation.SubType.CLASSROOM).strip()
			if sub_type not in valid_sub_types:
				sub_type = CampusSubLocation.SubType.CLASSROOM
			if not loc_id:
				messages.error(request, "Invalid campus location.")
				return redirect('tickets:admin_locations')
			loc = get_object_or_404(CampusLocation, pk=loc_id)
			if not sub_name:
				messages.error(request, "Please enter a room / classroom / lab name.")
			else:
				_, created = CampusSubLocation.objects.get_or_create(
					campus_location=loc,
					name=sub_name,
					defaults={'sub_type': sub_type, 'is_active': True},
				)
				if created:
					messages.success(request, f"Added '{sub_name}' under {loc.name}.")
				else:
					messages.warning(request, f"'{sub_name}' already exists under {loc.name}.")
			return redirect('tickets:admin_locations')
		elif action == 'edit_sub_location':
			sub_id = _parse_int(request.POST.get('sub_location_id'))
			sub_name = (request.POST.get('sub_name') or '').strip()[:120]
			sub_type = (request.POST.get('sub_type') or CampusSubLocation.SubType.CLASSROOM).strip()
			if sub_type not in valid_sub_types:
				sub_type = CampusSubLocation.SubType.CLASSROOM
			if not sub_id:
				messages.error(request, "Invalid sub-location ID.")
				return redirect('tickets:admin_locations')
			sub = get_object_or_404(CampusSubLocation, pk=sub_id)
			if sub_name:
				try:
					sub.name = sub_name
					sub.sub_type = sub_type
					sub.is_active = ('sub_is_active' in request.POST)
					sub.save()
					messages.success(request, f"Updated sub-location '{sub.name}' under {sub.campus_location.name}.")
				except IntegrityError:
					messages.error(request, f"Sub-location '{sub_name}' already exists under {sub.campus_location.name}.")
			return redirect('tickets:admin_locations')
		elif action == 'delete_sub_location':
			sub_id = _parse_int(request.POST.get('sub_location_id'))
			if not sub_id:
				messages.error(request, "Invalid sub-location ID.")
				return redirect('tickets:admin_locations')
			sub = get_object_or_404(CampusSubLocation, pk=sub_id)
			label = f"{sub.campus_location.name} - {sub.name}"
			sub.delete()
			messages.success(request, f"Removed sub-location '{label}'.")
			return redirect('tickets:admin_locations')
		elif action == 'sync_venue_rooms':
			from bookings.models import Venue
			Venue.ensure_default_venues()
			tp, _ = CampusLocation.objects.get_or_create(
				name='Tech Park',
				defaults={'code': 'TECH_PARK', 'description': 'Main Tech Park building with classrooms 1A-3C and labs.', 'is_active': True},
			)
			added = 0
			for idx, v in enumerate(Venue.objects.filter(is_active=True).order_by('order', 'code'), start=1):
				_, created = CampusSubLocation.objects.get_or_create(
					campus_location=tp,
					name=v.code,
					defaults={'sub_type': CampusSubLocation.SubType.CLASSROOM, 'order': idx, 'is_active': True},
				)
				if created:
					added += 1
			messages.success(request, f"Synced Venue Booking classrooms (1A-3C) to Tech Park ({added} added).")
			return redirect('tickets:admin_locations')

	form = CampusLocationForm()
	locations = list(
		CampusLocation.objects
		.prefetch_related('sub_locations')
		.annotate(ticket_count=Count('tickets'))
		.order_by('name')
	)
	total_sub_locations = sum(len(loc.sub_locations.all()) for loc in locations)

	return render(request, 'tickets/admin_locations.html', {
		'form': form,
		'locations': locations,
		'total_locations': len(locations),
		'active_locations': sum(1 for loc in locations if loc.is_active),
		'total_sub_locations': total_sub_locations,
		'sub_type_choices': CampusSubLocation.SubType.choices,
	})
