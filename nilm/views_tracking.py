"""
Pantallas de seguimiento manual:
- Validación de eventos clasificados (solo administradores): /nilm/validar/
- Registro de «encendido / apagado» por el usuario: /nilm/registrar/
"""
import datetime
import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import APPLIANCE_CHOICES_WITH_OTHER, OTHER_APPLIANCE, Event, EventValidation, Location, Measurement, UserEvent, UserProfile

PAD = datetime.timedelta(minutes=10)  # margen de la gráfica antes y después del evento


def _is_admin(user):
    return user.is_authenticated and user.is_superuser


def _parse_dt(value):
    """'2026-12-14T09:30' (datetime-local) -> datetime con zona horaria, o None."""
    if not value:
        return None
    try:
        dt = datetime.datetime.fromisoformat(value)
    except ValueError:
        return None
    return timezone.make_aware(dt) if timezone.is_naive(dt) else dt


def _local_input(dt):
    return timezone.localtime(dt).strftime('%Y-%m-%dT%H:%M') if dt else ''


def _power_points(event):
    """Potencia medida alrededor del evento, para dibujarla en la tarjeta."""
    qs = Measurement.objects.filter(
        timestamp__gte=event.start_time - PAD, timestamp__lte=event.end_time + PAD)
    if event.device_id:
        qs = qs.filter(device_id=event.device_id)
    else:
        qs = qs.filter(device__location_id=event.location_id)
    pts = [[int(m.timestamp.timestamp() * 1000), float(m.value)]
           for m in qs.order_by('timestamp')[:3000]]
    return pts


def _card_context(event):
    """Datos comunes de la tarjeta de validación (cola y evento concreto)."""
    ctx = {
        'event': event,
        'total': Event.objects.count(),
        'done': EventValidation.objects.count(),
        'locations': Location.objects.order_by('description'),
        'sources': Event.SOURCES,
        'appliances': APPLIANCE_CHOICES_WITH_OTHER,
        'recent': EventValidation.objects.select_related('event', 'event__location')[:5],
    }
    if event:
        ctx.update({
            'start_value': _local_input(event.start_time),
            'end_value': _local_input(event.end_time),
            'points_json': json.dumps(_power_points(event)),
            'span_json': json.dumps([int(event.start_time.timestamp() * 1000),
                                     int(event.end_time.timestamp() * 1000)]),
        })
    return ctx


def _day_url(event):
    """Lista del domicilio en el día del evento (de donde se suele llegar)."""
    day = timezone.localtime(event.start_time).date().isoformat()
    return f"{reverse('nilm:location_detail', args=[event.location_id])}?date={day}"


# ── Validación de eventos (admin) ────────────────────────────────────────────

@user_passes_test(_is_admin)
def validate_events(request):
    """Muestra un evento pendiente de revisar; al guardar pasa al siguiente."""
    pending = Event.objects.filter(validation__isnull=True)
    location_id = request.GET.get('location') or ''
    source = request.GET.get('source') or ''
    if location_id.isdigit():
        pending = pending.filter(location_id=int(location_id))
    if source in dict(Event.SOURCES):
        pending = pending.filter(source=source)
    # Los eventos de ruido/otros no se guardan; se revisan del más reciente al más antiguo
    pending = pending.select_related('location', 'device').order_by('-start_time')

    skip = [int(x) for x in request.GET.get('skip', '').split(',') if x.isdigit()]
    event = pending.exclude(pk__in=skip).first()

    ctx = _card_context(event)
    ctx.update({
        'pending_count': pending.count(),
        'skip': ','.join(map(str, skip)),
        'f_location': location_id,
        'f_source': source,
    })
    return render(request, 'nilm/validate_events.html', ctx)


@user_passes_test(_is_admin)
def validate_event(request, pk):
    """Tarjeta de validación de un evento concreto (se llega desde la lista del domicilio)."""
    event = get_object_or_404(Event.objects.select_related('location', 'device', 'validation'), pk=pk)
    ctx = _card_context(event)
    ctx.update({'single': True, 'back_url': _day_url(event)})
    return render(request, 'nilm/validate_events.html', ctx)


def _validate_url(request, extra_skip=None):
    """URL de la cola conservando filtros y saltados (campo oculto «qs»)."""
    from urllib.parse import parse_qsl, urlencode
    params = dict(parse_qsl(request.POST.get('qs', '')))
    if extra_skip:
        params['skip'] = ','.join([x for x in params.get('skip', '').split(',') if x] + [str(extra_skip)])
    base = reverse('nilm:validate_events')
    return f"{base}?{urlencode(params)}" if params else base


def _after_save(request, event, error=False):
    """Con «next» (viene de la lista del domicilio) vuelve allí; si no, a la cola de pendientes."""
    nxt = request.POST.get('next', '')
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        if error:  # se queda en la tarjeta para ver el mensaje
            return reverse('nilm:validate_event', args=[event.pk])
        return nxt
    return _validate_url(request)


@user_passes_test(_is_admin)
@require_POST
def validate_event_save(request, pk):
    event = get_object_or_404(Event, pk=pk)
    action = request.POST.get('action')
    comment = request.POST.get('comment', '').strip()

    if action == 'skip':
        return redirect(_validate_url(request, extra_skip=event.pk))

    fields = {'comment': comment, 'validator': request.user,
              'corrected_type': '', 'corrected_other_name': '', 'corrected_start': None, 'corrected_end': None}

    if action == 'noise':
        fields['status'] = 'NOISE'
    elif action in ('correct', 'change'):
        if action == 'change':
            new_type = request.POST.get('type', '')
            if new_type not in dict(APPLIANCE_CHOICES_WITH_OTHER) or new_type == event.type:
                messages.error(request, 'Elige un electrodoméstico distinto al clasificado.')
                return redirect(_after_save(request, event, error=True))
            if new_type == 'OTHER':
                other = request.POST.get('other_name', '').strip()[:60]
                if not other:
                    messages.error(request, 'Escribe cuál es el electrodoméstico.')
                    return redirect(_after_save(request, event, error=True))
                fields['corrected_other_name'] = other
            fields['corrected_type'] = new_type
        start = _parse_dt(request.POST.get('start'))
        end = _parse_dt(request.POST.get('end'))
        s_eff, e_eff = start or event.start_time, end or event.end_time
        if e_eff <= s_eff:
            messages.error(request, 'El fin debe ser posterior al inicio.')
            return redirect(_after_save(request, event, error=True))
        # El campo solo tiene precisión de minuto: se guarda únicamente si cambia de verdad
        if start and abs((start - event.start_time).total_seconds()) >= 60:
            fields['corrected_start'] = start
        if end and abs((end - event.end_time).total_seconds()) >= 60:
            fields['corrected_end'] = end
        fields['status'] = 'CORRECTED' if (
            fields['corrected_type'] or fields['corrected_start'] or fields['corrected_end']
        ) else 'CORRECT'
    else:
        return redirect(_after_save(request, event, error=True))

    EventValidation.objects.update_or_create(event=event, defaults=fields)
    return redirect(_after_save(request, event))


@user_passes_test(_is_admin)
@require_POST
def validate_event_undo(request, pk):
    """Quita la revisión (el evento vuelve a la cola)."""
    EventValidation.objects.filter(event_id=pk).delete()
    nxt = request.POST.get('next', '')
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        return redirect(nxt)
    return redirect('nilm:validate_events')


# ── Registro de encendido / apagado (usuario) ────────────────────────────────

def _user_locations(user):
    if user.is_superuser:
        return Location.objects.all()
    try:
        return user.profile.locations.all()
    except UserProfile.DoesNotExist:
        return Location.objects.none()


@login_required
def register_appliance(request):
    locations = list(_user_locations(request.user).order_by('description'))
    if not locations:
        return render(request, 'nilm/register_appliance.html', {'locations': []})

    try:
        location = next(l for l in locations if str(l.pk) == request.GET.get('location', ''))
    except StopIteration:
        location = locations[0]

    if request.method == 'POST':
        location = get_object_or_404(_user_locations(request.user), pk=request.POST.get('location'))
        appliance = request.POST.get('appliance', '')
        action = request.POST.get('action', '')
        when = _parse_dt(request.POST.get('when')) or timezone.now()
        other = request.POST.get('other_name', '').strip()[:60] if appliance == 'OTHER' else ''
        if appliance not in dict(APPLIANCE_CHOICES_WITH_OTHER) or action not in dict(UserEvent.ACTIONS):
            messages.error(request, 'Elige un electrodoméstico y si lo has encendido o apagado.')
        elif appliance == 'OTHER' and not other:
            messages.error(request, 'Escribe cuál es el electrodoméstico.')
        elif when > timezone.now() + datetime.timedelta(minutes=5):
            messages.error(request, 'La hora no puede ser futura.')
        else:
            UserEvent.objects.create(user=request.user, location=location, appliance=appliance,
                                     action=action, timestamp=when, other_name=other)
            label = other or dict(APPLIANCE_CHOICES_WITH_OTHER)[appliance]
            messages.success(request, f"{label}: {'encendido' if action == 'ON' else 'apagado'} "
                                      f"a las {timezone.localtime(when):%H:%M}.")
        return redirect(f"{request.path}?location={location.pk}")

    # Electrodomésticos del domicilio primero; si no hay ninguno marcado, todos
    present = list(location.appliances.values_list('type', flat=True))
    choices = ([(c, l) for c, l in Event.APPLIANCE_TYPES if c in present]
               or list(Event.APPLIANCE_TYPES)) + [OTHER_APPLIANCE]
    recent = UserEvent.objects.filter(location=location).select_related('user')[:10]
    return render(request, 'nilm/register_appliance.html', {
        'locations': locations,
        'location': location,
        'choices': choices,
        'recent': recent,
        'now_value': _local_input(timezone.now()),
    })


@login_required
@require_POST
def delete_user_event(request, pk):
    """El usuario puede borrar sus propios registros (por si se ha equivocado)."""
    ev = get_object_or_404(UserEvent, pk=pk)
    if ev.user_id == request.user.pk or request.user.is_superuser:
        loc = ev.location_id
        ev.delete()
        return redirect(f"{reverse('nilm:register_appliance')}?location={loc}")
    return redirect('nilm:register_appliance')
