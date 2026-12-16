from django.db import models
from django.contrib.auth.models import User
from django.core.validators import MinValueValidator, MaxValueValidator
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from location_field.models.plain import PlainLocationField
import random

class Location(models.Model):
    """Model for storing location information"""
    description = models.CharField(max_length=200)
    address = models.CharField(max_length=255)
    location = PlainLocationField(based_fields=['address'], zoom=7, default='41.3874,2.1686')
    
    def __str__(self):
        return self.description
    
    class Meta:
        ordering = ['description']

    @property
    def score(self):
        # Deterministic score based on self.id as a seed to ensure constancy
        import random
        random.seed(self.id)
        return random.randint(35, 100)

    @property
    def score_class(self):
        s = self.score
        if s >= 80:
            return 'score-green'
        elif s >= 50:
            return 'score-orange'
        else:
            return 'score-red'

    @property
    def alerts_last_24h(self):
        from django.utils import timezone
        return self.events.filter(class_name='ALERT', start_time__gte=timezone.now() - timezone.timedelta(days=1)).count()

    @property
    def alerts_last_week(self):
        from django.utils import timezone
        return self.events.filter(class_name='ALERT', start_time__gte=timezone.now() - timezone.timedelta(days=7)).count()

class Person(models.Model):
    """Model for storing person information"""
    GENDER_CHOICES = [
        ('M', 'Male'),
        ('F', 'Female'),
        ('O', 'Other'),
    ]
    
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    age = models.PositiveIntegerField(
        validators=[MinValueValidator(0), MaxValueValidator(150)]
    )
    gender = models.CharField(max_length=1, choices=GENDER_CHOICES)
    location = models.ForeignKey(Location, on_delete=models.CASCADE, related_name='persons')
    
    def __str__(self):
        return f"{self.name} ({self.location.description})"
    
    class Meta:
        ordering = ['name']

class UserProfile(models.Model):
    """Model for extending user with location access"""
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')
    locations = models.ManyToManyField(Location, related_name='assigned_users')

    def __str__(self):
        return f"Profile for {self.user.username}"
    
    def has_access_to_location(self, location):
        """Check if user has access to a specific location"""
        return self.user.is_superuser or location in self.locations.all()


class Device(models.Model):
    """Model for storing device information"""
    DEVICE_TYPES = [
        ('DOMOBOI', 'Domoboi Edge (ATM90E36)'),
        ('TUYA',    'Tuya Cloud Device'),
    ]
    #: How long after its last measurement a device still counts as active.
    #: Tuya collection runs as a once-daily history backfill during the training
    #: phase, so anything shorter than a day would report every device inactive.
    #: Referenced by the admin dashboard too — keep the definition in one place.
    ACTIVITY_WINDOW = timezone.timedelta(hours=24)

    device_id = models.CharField(max_length=100, unique=True)
    model = models.CharField(max_length=100)
    device_type = models.CharField(max_length=10, choices=DEVICE_TYPES, default='DOMOBOI')
    location = models.ForeignKey(Location, null=True, blank=True, on_delete=models.SET_NULL, related_name='devices')

    @property
    def last_active(self):
        last_meas = self.measurements.order_by('-timestamp').first()
        return last_meas.timestamp if (last_meas and last_meas.timestamp) else None
    
    @property
    def is_active(self):
        """True if the device has sent a measurement within ACTIVITY_WINDOW."""
        cutoff = timezone.now() - self.ACTIVITY_WINDOW
        return self.measurements.filter(timestamp__gte=cutoff).exists()
    
    def __str__(self):
        loc = self.location.description if self.location else "Unassigned"
        return f"{self.model} ({self.device_id}) - {loc}"
    
    class Meta:
        ordering = ['model', 'device_id']

class Measurement(models.Model):
    """Model for storing high-resolution electrical reading segments during appliance runs"""
    device = models.ForeignKey(Device, on_delete=models.CASCADE, related_name='measurements', null=True, blank=True)
    start_time = models.DateTimeField(null=True, blank=True)
    end_time = models.DateTimeField(null=True, blank=True)

    # JSON array of raw numeric samples (Amperes or Watts) — populated by DOMOBOI edge devices
    readings = models.JSONField(default=list)

    # Statistical summary of the readings window — populated by domoboi-edge: {avg, min, max, std}
    features = models.JSONField(null=True, blank=True, default=None)

    # Structured snapshot from calibrated meters (Tuya) — {power_w, voltage_v, current_a, energy_kwh, ...}
    telemetry = models.JSONField(null=True, blank=True, default=None)

    # Legacy fields (automatically populated for compatibility with existing admin/dashboards)
    timestamp = models.DateTimeField(null=True, blank=True)
    value = models.DecimalField(max_digits=10, decimal_places=2, default=0.0)

    @property
    def location(self):
        return self.device.location if self.device else None

    @property
    def measurement_type(self):
        """'current' (Tuya instantaneous), 'energy_added' (Tuya add_ele tick), or 'current_3s' (DOMOBOI window)."""
        if self.telemetry:
            return 'energy_added' if 'current_a' not in self.telemetry else 'current'
        return 'current_3s'

    def save(self, *args, **kwargs):
        if not self.timestamp:
            self.timestamp = self.start_time
        if self.readings and len(self.readings) > 0 and (self.value is None or self.value == 0.0):
            # DOMOBOI path: auto-compute value from readings mean
            self.value = sum(self.readings) / len(self.readings)
        elif not self.readings and self.telemetry and self.telemetry.get('power_w'):
            # Tuya path: back-fill readings from power_w for backward compat
            power = float(self.telemetry['power_w'])
            self.readings = [power]
            if not self.value:
                self.value = power
        super().save(*args, **kwargs)

    def __str__(self):
        loc = self.location
        loc_desc = loc.description if loc else "Unknown"
        if self.start_time and self.end_time:
            duration = int((self.end_time - self.start_time).total_seconds())
            t_str = self.timestamp.strftime('%Y-%m-%d %H:%M:%S') if self.timestamp else 'N/A'
            return f"{loc_desc} - Segment {t_str} ({duration}s, {len(self.readings)} samples)"
        t_str = self.timestamp.strftime('%Y-%m-%d %H:%M:%S') if self.timestamp else 'N/A'
        return f"{loc_desc} - Segment {t_str}"
    
    class Meta:
        ordering = ['-timestamp']
        constraints = [
            # Makes ingestion idempotent: re-running a backfill is a no-op
            # rather than silently duplicating rows.
            models.UniqueConstraint(
                fields=['device', 'timestamp'],
                name='uniq_measurement_device_timestamp',
            ),
        ]
        indexes = [
            # Serves both Device.is_active (device + timestamp >= cutoff) and
            # Device.last_active (ORDER BY timestamp DESC LIMIT 1), neither of
            # which had an index despite `ordering` forcing a sort on every query.
            models.Index(
                fields=['device', '-timestamp'],
                name='meas_device_ts_idx',
            ),
        ]


class Event(models.Model):
    """Model for storing detected events"""
    APPLIANCE_TYPES = [
        ('FRIDGE', _('Fridge')),
        ('OVEN', _('Oven')),
        ('KETTLE', _('Kettle')),
        ('MICROWAVE', _('Microwave')),
        ('WASHING MACHINE', _('Washing Machine')),
        ('IRON', _('Iron')),
        ('LIGHTS', _('Lights')),
        ('TV', _('TV')),
        ('HEATER', _('Heater')),
        ('COOKTOP', _('Cooktop')),
        ('WATER_HEATER', _('Water heater')),
        ('BRASERO', _('Brazier')),
    ]
    EVENT_CLASSES = [
        ('NORMAL', _('Normal')),
        ('UNEXPECTED', _('Unexpected')),
        ('ANORMAL', _('Anormal')),
        ('ALERT', _('Alert')),
    ]
    SOURCES = [
        ('EDGE', _('Edge device')),
        ('AUTO', _('Automatic detection')),
    ]
    location = models.ForeignKey(Location, on_delete=models.CASCADE, related_name='events')
    start_time = models.DateTimeField()
    end_time = models.DateTimeField()
    type = models.CharField(max_length=20, choices=APPLIANCE_TYPES)
    class_name = models.CharField(max_length=20, choices=EVENT_CLASSES)
    description = models.TextField(blank=True)
    # Detección automática (detect_events): de dónde sale, con qué dispositivo,
    # la confianza del clasificador y el descriptor que se le envió.
    source = models.CharField(max_length=10, choices=SOURCES, default='EDGE')
    device = models.ForeignKey('Device', null=True, blank=True, on_delete=models.SET_NULL, related_name='events')
    confidence = models.FloatField(null=True, blank=True)
    features = models.JSONField(null=True, blank=True)
    # Push de alertas, en usuarios: asignados al domicilio / de ellos, con notificaciones activas /
    # entregado en al menos uno de sus dispositivos. db_default para que el código anterior siga
    # pudiendo crear eventos mientras se despliega.
    push_targets = models.PositiveIntegerField(default=0, db_default=0)
    push_sent = models.PositiveIntegerField(default=0)
    push_received = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f"{self.location.description} - {self.type}: {self.class_name}"

    @property
    def duration_minutes(self):
        diff = self.end_time - self.start_time
        return int(diff.total_seconds() / 60)
    
    class Meta:
        ordering = ['-start_time']
        constraints = [
            # detect_events corre cada hora sobre ventanas solapadas: la misma
            # sesión no se guarda dos veces.
            models.UniqueConstraint(fields=['device', 'start_time'], condition=models.Q(source='AUTO'),
                                    name='uniq_auto_event_device_start'),
        ]


# «Otro»: electrodoméstico que no está en la lista; el nombre libre va en other_name.
OTHER_APPLIANCE = ('OTHER', _('Otro'))
APPLIANCE_CHOICES_WITH_OTHER = Event.APPLIANCE_TYPES + [OTHER_APPLIANCE]


class EventValidation(models.Model):
    """
    Revisión manual (admin) de un evento clasificado. El Event original no se toca:
    aquí queda lo que decidió la persona que revisa, para comparar después con el clasificador.
    """
    STATUS = [
        ('CORRECT', _('Correcto')),
        ('CORRECTED', _('Corregido')),
        ('NOISE', _('No hubo evento')),
    ]
    event = models.OneToOneField(Event, on_delete=models.CASCADE, related_name='validation')
    status = models.CharField(max_length=10, choices=STATUS)
    # Solo si status == CORRECTED (o si se ajusta la duración)
    corrected_type = models.CharField(max_length=20, choices=APPLIANCE_CHOICES_WITH_OTHER, blank=True)
    corrected_other_name = models.CharField(max_length=60, blank=True)
    corrected_start = models.DateTimeField(null=True, blank=True)
    corrected_end = models.DateTimeField(null=True, blank=True)
    comment = models.TextField(blank=True)
    validator = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                  related_name='event_validations')
    validated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-validated_at']

    def __str__(self):
        return f"{self.event_id}: {self.get_status_display()}"

    @property
    def final_type(self):
        """Etiqueta final: None si no hubo evento (ruido); la corregida o, si no, la original."""
        if self.status == 'NOISE':
            return None
        return self.corrected_type or self.event.type

    @property
    def corrected_label(self):
        if self.corrected_type == 'OTHER':
            return self.corrected_other_name or 'Otro'
        return self.get_corrected_type_display()


class UserEvent(models.Model):
    """Aviso del usuario: «he encendido / apagado» un electrodoméstico (un registro por pulsación)."""
    ACTIONS = [
        ('ON', _('Encendido')),
        ('OFF', _('Apagado')),
    ]
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='appliance_events')
    location = models.ForeignKey(Location, on_delete=models.CASCADE, related_name='user_events')
    appliance = models.CharField(max_length=20, choices=APPLIANCE_CHOICES_WITH_OTHER)
    other_name = models.CharField(max_length=60, blank=True)
    action = models.CharField(max_length=3, choices=ACTIONS)
    timestamp = models.DateTimeField(help_text=_('Momento real en que se encendió/apagó'))
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-timestamp']
        indexes = [models.Index(fields=['location', '-timestamp'], name='userevent_loc_ts_idx')]

    @property
    def appliance_label(self):
        if self.appliance == 'OTHER':
            return self.other_name or 'Otro'
        return self.get_appliance_display()

    def __str__(self):
        return f"{self.location_id} {self.appliance} {self.action} {self.timestamp:%Y-%m-%d %H:%M}"


class ClassifiedSession(models.Model):
    """
    Toda sesión ya enviada a Gemini por detect_events, también las OTHER/NOISE
    que no se guardan como Event: evita volver a pagar por ellas en la
    siguiente ejecución horaria.
    """
    device = models.ForeignKey('Device', on_delete=models.CASCADE, related_name='classified_sessions')
    start_time = models.DateTimeField()
    label = models.CharField(max_length=20)
    confidence = models.FloatField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['device', 'start_time'], name='uniq_classified_session')]


class Appliance(models.Model):
    """An appliance type present at a location (one row per type)."""
    location = models.ForeignKey(Location, on_delete=models.CASCADE, related_name='appliances')
    type = models.CharField(max_length=20, choices=Event.APPLIANCE_TYPES)
    # Potencia conocida (W). Para LIGHTS activa la regla de luz de detect_events:
    # los usos de ~power_w (±25 %) se guardan como LIGHTS sin pasar por Gemini.
    power_w = models.PositiveIntegerField(null=True, blank=True)

    def __str__(self):
        return f"{self.location.description} - {self.get_type_display()}"

    class Meta:
        ordering = ['type']
        constraints = [
            models.UniqueConstraint(fields=['location', 'type'], name='uniq_appliance_location_type'),
        ]


class Comment(models.Model):
    """Model for storing user comments about persons"""
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name='comments')
    timestamp = models.DateTimeField(auto_now_add=True)
    message = models.TextField()
    author = models.ForeignKey(User, on_delete=models.CASCADE)
    
    def __str__(self):
        return f"Comment by {self.author.username} on {self.person.name}"
    
    class Meta:
        ordering = ['-timestamp']


# Signals to automatically create/save UserProfile when a User is created/saved
from django.db.models.signals import post_save
from django.dispatch import receiver

@receiver(post_save, sender=User)
def create_user_profile(sender, instance, created, **kwargs):
    if created:
        UserProfile.objects.create(user=instance)

@receiver(post_save, sender=User)
def save_user_profile(sender, instance, **kwargs):
    UserProfile.objects.get_or_create(user=instance)


@receiver(post_save, sender=Event)
def notify_alert_subscribers(sender, instance, created, **kwargs):
    """Send push notification to location subscribers when an ALERT event is created."""
    if not created or instance.class_name != 'ALERT' or not instance.location:
        return
    if getattr(instance, 'skip_push', False):  # p. ej. importación de histórico desde el admin
        return
    import json
    import threading
    from django.db import transaction
    try:
        from webpush.utils import send_to_subscription
    except ImportError:
        return

    profiles = UserProfile.objects.filter(
        locations=instance.location
    ).select_related('user')

    # Same double JSON encoding send_user_notification uses; the SW unwraps both layers.
    head = f'⚠️ {instance.get_type_display()}'
    body = instance.description or f'Actividad inusual en {instance.location.description}'
    payload = json.dumps(json.dumps({
        'head': head,
        'body': body,
        'icon': '/static/images/icon-192.png',
        'url': f'/nilm/locations/{instance.location.pk}/',
    }))

    def _send():
        import logging
        log = logging.getLogger(__name__)
        targets = sent = received = 0
        for profile in profiles:
            targets += 1
            subs = [pi.subscription for pi in profile.user.webpush_info.select_related('subscription')]
            if not subs:
                continue
            sent += 1
            # One subscription per browser/device: a stale one must not stop the rest.
            # send_to_subscription returns None on 410 (expired, and webpush deletes it).
            delivered = False
            for sub in subs:
                try:
                    delivered = bool(send_to_subscription(sub, payload, ttl=3600)) or delivered
                except Exception as exc:
                    log.warning('Push failed for %s (subscription %s): %s', profile.user.username, sub.pk, exc)
            if delivered:
                received += 1
                log.info('Push sent to %s', profile.user.username)
        # update() skips post_save, so this doesn't re-enter the signal
        Event.objects.filter(pk=instance.pk).update(
            push_targets=targets, push_sent=sent, push_received=received)

    # After commit, so the thread sees (and can update) the event row
    transaction.on_commit(lambda: threading.Thread(target=_send, daemon=True).start())


# Registro de uso de la app (modelo, middleware y señales en nilm/usage.py)
from .usage import UsageEvent  # noqa: E402,F401
