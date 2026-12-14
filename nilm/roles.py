"""
Roles de solo lectura para el admin y comprobaciones de permiso del menú lateral.

- «Despliegue»: ve Personas, Domicilios y Dispositivos.
- «Seguimiento»: ve Datos (Measurement) y Eventos.
Los grupos se crean una sola vez (si no existen) tras migrar; después se pueden
editar desde Usuarios → Groups sin que se vuelvan a pisar. El usuario además debe
tener «Staff status» marcado para entrar al admin.
"""
from django.contrib.auth.models import Group, Permission

ROLES = {
    'Despliegue': ['person', 'location', 'device'],
    'Seguimiento': ['measurement', 'event'],
}


def ensure_roles(sender=None, **kwargs):
    for name, models_ in ROLES.items():
        group, created = Group.objects.get_or_create(name=name)
        if not created:
            continue
        perms = Permission.objects.filter(
            content_type__app_label='nilm',
            codename__in=[f'view_{m}' for m in models_],
        )
        group.permissions.set(perms)


# Menú lateral de Unfold: cada elemento se muestra solo si el usuario puede ver ese modelo.
def _can(request, codename):
    return request.user.is_active and request.user.has_perm(f'nilm.view_{codename}')


def can_view_person(request):
    return _can(request, 'person')


def can_view_location(request):
    return _can(request, 'location')


def can_view_device(request):
    return _can(request, 'device')


def can_view_measurement(request):
    return _can(request, 'measurement')


def can_view_event(request):
    return _can(request, 'event')


def can_view_eventvalidation(request):
    return _can(request, 'eventvalidation')


def can_view_userevent(request):
    return _can(request, 'userevent')


def can_view_usage(request):
    return _can(request, 'usageevent')


def can_view_user(request):
    return request.user.is_active and request.user.has_perm('auth.view_user')


def can_view_group(request):
    return request.user.is_active and request.user.has_perm('auth.view_group')


def is_superuser(request):
    return request.user.is_active and request.user.is_superuser
