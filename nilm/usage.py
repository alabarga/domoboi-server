"""
Registro de uso de la app: quién entra, qué páginas ve, si interactúa y si activa las notificaciones.

Qué se guarda (modelo UsageEvent), una fila por hecho:
    LOGIN / LOGOUT         inicio y cierre de sesión (señales de Django)
    PAGE_VIEW              página HTML vista por un usuario autenticado (middleware)
    INTERACTION            el usuario toca/pulsa algo en la página (aviso desde el navegador, ver base.html)
    PUSH_SUBSCRIBE / _UNSUBSCRIBE   alta/baja de notificaciones push (señales de django-webpush)

Qué NO se guarda: IP, user-agent, contenido de formularios ni texto de pantalla. La sesión se
guarda como un hash corto, solo para agrupar visitas. Informe: `manage.py usage_report`.
"""
import hashlib
import json
import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.signals import user_logged_in, user_logged_out
from django.db import models
from django.http import HttpResponse, HttpResponseBadRequest
from django.utils import timezone
from django.views.decorators.http import require_POST

logger = logging.getLogger(__name__)

# Rutas que no cuentan como "uso de la app" (recursos, API de dispositivos, admin, herramienta de etiquetado).
DEFAULT_EXCLUDE_PREFIXES = (
    "/static/", "/admin/", "/nilm/api/", "/nilm/sw.js", "/nilm/offline/",
    "/webpush/", "/i18n/", "/reconstruction/", "/favicon",
)


class UsageEvent(models.Model):
    class Kind(models.TextChoices):
        LOGIN = "LOGIN", "Inicio de sesión"
        LOGOUT = "LOGOUT", "Cierre de sesión"
        PAGE_VIEW = "PAGE_VIEW", "Página vista"
        INTERACTION = "INTERACTION", "Interacción"
        PUSH_SUBSCRIBE = "PUSH_SUBSCRIBE", "Alta de notificaciones"
        PUSH_UNSUBSCRIBE = "PUSH_UNSUBSCRIBE", "Baja de notificaciones"

    # db_constraint=False: es un registro; un evento anotado mientras se borra el usuario
    # (p. ej. la baja de notificaciones en cascada) no debe romper el borrado.
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, db_constraint=False,
                             on_delete=models.SET_NULL, related_name="usage_events")
    timestamp = models.DateTimeField(default=timezone.now, db_index=True)
    kind = models.CharField(max_length=20, choices=Kind.choices)
    path = models.CharField(max_length=200, blank=True)
    view_name = models.CharField(max_length=100, blank=True)
    detail = models.CharField(max_length=80, blank=True)
    client = models.CharField(max_length=10, blank=True, help_text="pwa o browser (lo informa el navegador)")
    session = models.CharField(max_length=16, blank=True, help_text="hash corto de la sesión")

    class Meta:
        ordering = ["-timestamp"]
        verbose_name = "evento de uso"
        verbose_name_plural = "uso de la app"
        indexes = [
            models.Index(fields=["user", "timestamp"], name="usage_user_ts_idx"),
            models.Index(fields=["kind", "timestamp"], name="usage_kind_ts_idx"),
        ]

    def __str__(self):
        return f"{self.timestamp:%Y-%m-%d %H:%M} {self.user_id or '-'} {self.kind} {self.path}"


def _session_hash(request):
    key = getattr(getattr(request, "session", None), "session_key", None)
    if not key:
        return ""
    return hashlib.sha256((key + settings.SECRET_KEY).encode()).hexdigest()[:16]


def record(kind, request=None, user=None, user_id=None, **fields):
    """Guarda un UsageEvent sin romper nunca la petición: un fallo de registro solo se anota en el log."""
    try:
        if user_id is None:
            if user is None and request is not None and request.user.is_authenticated:
                user = request.user
            user_id = getattr(user, "pk", None)
        UsageEvent.objects.create(
            user_id=user_id,
            kind=kind,
            session=_session_hash(request) if request is not None else "",
            **fields,
        )
    except Exception:
        logger.exception("No se pudo registrar el evento de uso %s", kind)


class UsageMiddleware:
    """Anota una PAGE_VIEW por cada página HTML que ve un usuario autenticado."""

    def __init__(self, get_response):
        self.get_response = get_response
        self.exclude = tuple(getattr(settings, "USAGE_EXCLUDE_PREFIXES", DEFAULT_EXCLUDE_PREFIXES))

    def __call__(self, request):
        response = self.get_response(request)
        try:
            if self._should_log(request, response):
                match = getattr(request, "resolver_match", None)
                record(UsageEvent.Kind.PAGE_VIEW, request=request, path=request.path[:200],
                       view_name=(getattr(match, "view_name", "") or "")[:100])
        except Exception:
            logger.exception("Error en UsageMiddleware")
        return response

    def _should_log(self, request, response):
        return (
            request.method == "GET"
            and response.status_code == 200
            and request.user.is_authenticated
            and response.get("Content-Type", "").startswith("text/html")
            and not request.headers.get("HX-Request")                      # trozos HTMX
            and request.headers.get("X-Requested-With") != "XMLHttpRequest"  # AJAX (p. ej. cargar más eventos)
            and not request.path.startswith(self.exclude)
        )


@login_required
@require_POST
def record_interaction(request):
    """Recibe el aviso del navegador: el usuario ha interactuado con la página."""
    try:
        data = json.loads(request.body or b"{}")
        if not isinstance(data, dict):
            raise ValueError
    except ValueError:
        return HttpResponseBadRequest()
    path = str(data.get("path", ""))[:200]
    record(
        UsageEvent.Kind.INTERACTION, request=request,
        path=path if path.startswith("/") else "",
        detail=str(data.get("detail", ""))[:80],
        client="pwa" if data.get("client") == "pwa" else "browser",
    )
    return HttpResponse(status=204)


# ------------------------------------------------------------------ señales

def _on_login(sender, request, user, **kwargs):
    record(UsageEvent.Kind.LOGIN, request=request, user=user)


def _on_logout(sender, request, user, **kwargs):
    record(UsageEvent.Kind.LOGOUT, request=request, user=user)


def _on_push_created(sender, instance, created, **kwargs):
    if created and instance.user_id:
        record(UsageEvent.Kind.PUSH_SUBSCRIBE, user_id=instance.user_id)


def _on_push_deleted(sender, instance, **kwargs):
    if instance.user_id:
        record(UsageEvent.Kind.PUSH_UNSUBSCRIBE, user_id=instance.user_id)


def connect_signals():
    user_logged_in.connect(_on_login, dispatch_uid="usage_login")
    user_logged_out.connect(_on_logout, dispatch_uid="usage_logout")
    try:
        from django.db.models.signals import post_delete, post_save
        from webpush.models import PushInformation
    except ImportError:      # sin django-webpush no hay altas de notificaciones que registrar
        return
    post_save.connect(_on_push_created, sender=PushInformation, dispatch_uid="usage_push_save")
    post_delete.connect(_on_push_deleted, sender=PushInformation, dispatch_uid="usage_push_delete")
