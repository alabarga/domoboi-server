from django.contrib import admin, messages
from django.shortcuts import redirect
from unfold.admin import ModelAdmin, StackedInline
from django.utils import timezone
from datetime import timedelta
from import_export import resources
from import_export.admin import ImportExportModelAdmin
from unfold.contrib.import_export.forms import ExportForm, ImportForm
from .models import (Location, Person, UserProfile, Measurement, Event, Comment, Device, Appliance,
                     UsageEvent, EventValidation, UserEvent)


class ImportExportAdmin(ModelAdmin, ImportExportModelAdmin):
    """ModelAdmin de Unfold con importar/exportar (django-import-export)."""
    import_form_class = ImportForm
    export_form_class = ExportForm

    def has_import_permission(self, request):
        # Importar crea o modifica filas: solo con permiso de añadir y cambiar (los roles de
        # solo lectura pueden exportar lo que ven, pero no importar).
        opts = self.model._meta
        return (request.user.has_perm(f'{opts.app_label}.add_{opts.model_name}')
                and request.user.has_perm(f'{opts.app_label}.change_{opts.model_name}'))

class ApplianceInline(admin.TabularInline):
    model = Appliance
    extra = 0


@admin.register(Location)
class LocationAdmin(ImportExportAdmin):
    list_display = ['description', 'address', 'location', 'get_device_models']
    list_filter = ['description']
    search_fields = ['description', 'address']
    ordering = ['description']
    inlines = [ApplianceInline]

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related('devices')

    def get_device_models(self, obj):
        models = sorted(list(set(device.model for device in obj.devices.all())))
        return ", ".join(models) if models else "-"
    get_device_models.short_description = 'Dispositivos'

@admin.register(Person)
class PersonAdmin(ImportExportAdmin):
    list_display = ['name', 'age', 'gender', 'location', 'description']
    list_filter = ['gender', 'location', 'age']
    search_fields = ['name', 'description']
    ordering = ['name']
    raw_id_fields = ['location']

@admin.register(UserProfile)
class UserProfileAdmin(ModelAdmin):
    list_display = ['user', 'get_locations_count']
    list_filter = ['user__is_active']
    search_fields = ['user__username', 'user__email']
    filter_horizontal = ['locations']
    
    def get_locations_count(self, obj):
        return obj.locations.count()
    get_locations_count.short_description = 'Assigned Locations'

@admin.register(Measurement)
class MeasurementAdmin(ImportExportAdmin):
    list_display = ['device', 'get_device_type', 'get_location', 'timestamp', 'value']
    list_filter = ['device__device_type', 'device__location', 'timestamp']
    search_fields = ['device__device_id', 'device__location__description', 'telemetry']
    ordering = ['-timestamp']
    raw_id_fields = ['device']
    date_hierarchy = 'timestamp'
    # La tabla tiene cientos de miles de filas (270 MB): exportarla entera desborda el
    # temp_file_limit de Postgres (InvalidCursorName) y la memoria del proceso web.
    export_max_rows = 50_000

    def export_action(self, request):
        if request.method == 'POST':
            n = self.get_export_queryset(request).count()
            if n > self.export_max_rows:
                self.message_user(request, (
                    f'La exportación tendría {n:,} mediciones (máximo {self.export_max_rows:,}). '
                    'Filtra por domicilio o dispositivo y por fechas antes de exportar.'
                ).replace(',', '.'), messages.ERROR)
                return redirect(f"{request.path.rsplit('export/', 1)[0]}?{request.GET.urlencode()}")
        return super().export_action(request)

    def get_location(self, obj):
        return obj.location.description if obj.location else "-"
    get_location.short_description = 'Ubicación'

    def get_device_type(self, obj):
        return obj.device.device_type if obj.device else "-"
    get_device_type.short_description = 'Tipo'
    get_device_type.admin_order_field = 'device__device_type'

class EventResource(resources.ModelResource):
    class Meta:
        model = Event

    def before_save_instance(self, instance, row, **kwargs):
        # Importar carga histórico: no avisar por push como si fueran alertas nuevas.
        instance.skip_push = True


@admin.register(Event)
class EventAdmin(ImportExportAdmin):
    resource_classes = [EventResource]
    list_display = ['location', 'type', 'class_name', 'start_time', 'end_time', 'source', 'confidence']
    list_filter = ['source', 'type', 'location', 'start_time']
    search_fields = ['location__description', 'class_name', 'description']
    ordering = ['-start_time']
    raw_id_fields = ['location']
    date_hierarchy = 'start_time'

@admin.register(Device)
class DeviceAdmin(ImportExportAdmin):
    list_display = ['device_id', 'model', 'device_type', 'location', 'get_is_active', 'get_last_active']
    list_filter = ['model', 'location']
    search_fields = ['device_id', 'model', 'location__description']
    ordering = ['model', 'device_id']
    raw_id_fields = ['location']
    readonly_fields = ['get_is_active', 'get_last_active']
    
    def get_is_active(self, obj):
        return obj.is_active
    get_is_active.short_description = 'Is Active'
    get_is_active.boolean = True
    
    def get_last_active(self, obj):
        return obj.last_active
    get_last_active.short_description = 'Last Active'

@admin.register(Comment)
class CommentAdmin(ModelAdmin):
    list_display = ['person', 'author', 'timestamp', 'get_message_preview']
    list_filter = ['timestamp', 'author', 'person__location']
    search_fields = ['person__name', 'author__username', 'message']
    ordering = ['-timestamp']
    raw_id_fields = ['person', 'author']
    date_hierarchy = 'timestamp'
    
    def get_message_preview(self, obj):
        return obj.message[:50] + '...' if len(obj.message) > 50 else obj.message
    get_message_preview.short_description = 'Message Preview'


@admin.register(UsageEvent)
class UsageEventAdmin(ModelAdmin):
    """Registro de uso de la app (solo lectura). Resumen por usuario: manage.py usage_report."""
    list_display = ['timestamp', 'user', 'kind', 'path', 'detail', 'client']
    list_filter = ['kind', 'client', 'timestamp']
    search_fields = ['user__username', 'path', 'detail']
    date_hierarchy = 'timestamp'
    ordering = ['-timestamp']
    readonly_fields = ['user', 'timestamp', 'kind', 'path', 'view_name', 'detail', 'client', 'session']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(EventValidation)
class EventValidationAdmin(ImportExportAdmin):
    """Revisiones manuales de eventos. Se rellenan desde /nilm/validar/."""
    list_display = ['event', 'status', 'corrected_type', 'corrected_other_name', 'validator', 'validated_at']
    list_filter = ['status', 'corrected_type', 'validated_at']
    search_fields = ['event__location__description', 'comment', 'validator__username']
    raw_id_fields = ['event', 'validator']
    date_hierarchy = 'validated_at'
    ordering = ['-validated_at']


@admin.register(UserEvent)
class UserEventAdmin(ModelAdmin):
    """Encendidos/apagados que registran los usuarios desde /nilm/registrar/ (solo lectura)."""
    list_display = ['timestamp', 'location', 'appliance', 'other_name', 'action', 'user']
    list_filter = ['action', 'appliance', 'location']
    search_fields = ['location__description', 'user__username']
    date_hierarchy = 'timestamp'
    ordering = ['-timestamp']
    readonly_fields = ['user', 'location', 'appliance', 'other_name', 'action', 'timestamp', 'created_at']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.admin import GroupAdmin as BaseGroupAdmin
from django.contrib.auth.models import User, Group
from django.db.models import Count, OuterRef, Subquery

from unfold.forms import AdminPasswordChangeForm, UserChangeForm, UserCreationForm

admin.site.unregister(User)
admin.site.unregister(Group)


class UserProfileInline(StackedInline):
    model = UserProfile
    can_delete = False
    extra = 0
    verbose_name_plural = 'Ubicaciones asignadas'
    fields = ['locations']
    filter_horizontal = ['locations']


@admin.register(User)
class UserAdmin(BaseUserAdmin, ModelAdmin):
    form = UserChangeForm
    add_form = UserCreationForm
    change_password_form = AdminPasswordChangeForm
    inlines = [UserProfileInline]
    list_display = ['username', 'email', 'is_staff', 'last_login', 'get_push_subscribed', 'get_pwa_last_seen']

    def get_queryset(self, request):
        last_pwa = UsageEvent.objects.filter(user=OuterRef('pk'), client='pwa').order_by('-timestamp')
        return super().get_queryset(request).annotate(
            push_subs=Count('webpush_info', distinct=True),
            pwa_last_seen=Subquery(last_pwa.values('timestamp')[:1]))

    @admin.display(boolean=True, description='Notificaciones', ordering='push_subs')
    def get_push_subscribed(self, obj):
        return obj.push_subs > 0

    @admin.display(description='Última vez como app', ordering='pwa_last_seen')
    def get_pwa_last_seen(self, obj):
        return obj.pwa_last_seen


@admin.register(Group)
class GroupAdmin(BaseGroupAdmin, ModelAdmin):
    pass


# Custom Admin Site with Dashboard Context
from unfold.sites import UnfoldAdminSite
from django.db.models import Exists, OuterRef, Sum
import json

class CustomAdminSite(UnfoldAdminSite):
    def index(self, request, extra_context=None):
        now = timezone.now()
        # Same window as Device.is_active, so the dashboard and the device list
        # can never disagree about what "active" means.
        active_cutoff = now - Device.ACTIVITY_WINDOW
        seven_days_ago = now - timedelta(days=7)

        active_devices_last_hour = Device.objects.filter(
            measurements__timestamp__gte=active_cutoff
        ).distinct().count()

        assigned_devices = Device.objects.filter(location__isnull=False).count()
        devices_active_7days = Device.objects.filter(
            measurements__timestamp__gte=seven_days_ago
        ).distinct().count()

        # Annotate assigned devices with recent-activity flag for the map
        has_recent_meas = Exists(
            Measurement.objects.filter(device=OuterRef('pk'), timestamp__gte=active_cutoff)
        )
        assigned_device_list = list(
            Device.objects.filter(location__isnull=False)
            .select_related('location')
            .annotate(has_recent=has_recent_meas)
        )

        # Device map: coordinates come from Location.location (PlainLocationField "lat,lon")
        device_map_data = []
        for d in assigned_device_list:
            if not d.location.location:
                continue
            try:
                lat, lon = (float(x.strip()) for x in d.location.location.split(','))
            except ValueError:
                continue
            last = d.last_active
            device_map_data.append({
                'device_id': d.device_id,
                'model': d.model,
                'device_type': d.device_type,
                'location': d.location.description,
                'lat': lat,
                'lon': lon,
                'is_active': d.has_recent,
                'last_active': last.strftime('%Y-%m-%d %H:%M') if last else 'N/A',
            })
        device_map_json = json.dumps(device_map_data)

        push = Event.objects.aggregate(
            targets=Sum('push_targets'), sent=Sum('push_sent'), received=Sum('push_received'))
        push_targets = push['targets'] or 0
        push_sent = push['sent'] or 0
        push_received = push['received'] or 0

        extra_context = extra_context or {}
        extra_context.update({
            'subscribed_users': User.objects.filter(webpush_info__isnull=False).distinct().count(),
            'push_targets': push_targets,
            'push_sent': push_sent,
            # Entregadas sobre los que tienen notificaciones activas / sobre todos los asignados
            'push_received_pct': round(100 * push_received / push_sent) if push_sent else None,
            'push_reach_pct': round(100 * push_received / push_targets) if push_targets else None,
            'assigned_devices': assigned_devices,
            'active_devices_last_hour': active_devices_last_hour,
            'devices_active_7days': devices_active_7days,
            'device_map_json': device_map_json,
        })

        return super().index(request, extra_context=extra_context)

# Replace the default admin site
admin.site = CustomAdminSite(name='custom_admin')

# Re-register all models with the custom admin site
admin.site.register(Location, LocationAdmin)
admin.site.register(Person, PersonAdmin)
admin.site.register(UserProfile, UserProfileAdmin)
admin.site.register(Measurement, MeasurementAdmin)
admin.site.register(Event, EventAdmin)
admin.site.register(Device, DeviceAdmin)
admin.site.register(Comment, CommentAdmin)
admin.site.register(User, UserAdmin)
admin.site.register(Group, GroupAdmin)
admin.site.register(UsageEvent, UsageEventAdmin)
admin.site.register(EventValidation, EventValidationAdmin)
admin.site.register(UserEvent, UserEventAdmin)
