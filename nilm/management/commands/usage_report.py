"""
Informe de uso de la app por usuario: quién ha entrado, cuántas veces, si ha interactuado y si
tiene las notificaciones activas.

    python manage.py usage_report                    # últimos 30 días, sin administradores
    python manage.py usage_report --days 7
    python manage.py usage_report --csv uso.csv      # para abrir en Excel
    python manage.py usage_report --include-staff
    python manage.py usage_report --purge 365        # borra eventos de más de 365 días (y sale)
"""
import csv
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db.models import Count, Exists, Max, OuterRef, Q
from django.db.models.functions import TruncDate
from django.utils import timezone

from nilm.usage import UsageEvent


class Command(BaseCommand):
    help = "Resumen de uso de la app por usuario."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=30, help="ventana en días (por defecto 30)")
        parser.add_argument("--csv", default=None, help="guardar además el informe en este CSV")
        parser.add_argument("--include-staff", action="store_true", help="incluir superusuarios")
        parser.add_argument("--purge", type=int, default=None, metavar="DIAS",
                            help="borrar los eventos de más de DIAS días y terminar")

    def handle(self, *args, **o):
        if o["purge"] is not None:
            n, _ = UsageEvent.objects.filter(timestamp__lt=timezone.now() - timedelta(days=o["purge"])).delete()
            self.stdout.write(self.style.SUCCESS(f"{n} eventos borrados (anteriores a {o['purge']} días)."))
            return

        since = timezone.now() - timedelta(days=o["days"])
        K = UsageEvent.Kind
        in_window = Q(usage_events__timestamp__gte=since)

        users = get_user_model().objects.filter(is_active=True)
        if not o["include_staff"]:
            users = users.filter(is_superuser=False)
        users = users.annotate(
            logins=Count("usage_events", filter=in_window & Q(usage_events__kind=K.LOGIN)),
            page_views=Count("usage_events", filter=in_window & Q(usage_events__kind=K.PAGE_VIEW)),
            interactions=Count("usage_events", filter=in_window & Q(usage_events__kind=K.INTERACTION)),
            active_days=Count(TruncDate("usage_events__timestamp"), distinct=True, filter=in_window),
            last_seen=Max("usage_events__timestamp"),
        ).order_by("username")

        try:
            from webpush.models import PushInformation
            users = users.annotate(push=Exists(PushInformation.objects.filter(user=OuterRef("pk"))))
        except ImportError:
            pass

        header = ["usuario", "ultimo_acceso", "accesos", "paginas_vistas", "interacciones",
                  "dias_activos", "ultimo_uso", "notificaciones"]
        rows = []
        for u in users:
            rows.append([
                u.username,
                f"{timezone.localtime(u.last_login):%Y-%m-%d %H:%M}" if u.last_login else "nunca",
                u.logins, u.page_views, u.interactions, u.active_days,
                f"{timezone.localtime(u.last_seen):%Y-%m-%d %H:%M}" if u.last_seen else "-",
                "sí" if getattr(u, "push", False) else "no",
            ])

        self.stdout.write(f"\nUso de la app: últimos {o['days']} días (desde {timezone.localtime(since):%Y-%m-%d})\n")
        widths = [max(len(str(r[i])) for r in [header] + rows) for i in range(len(header))]
        for r in [header] + rows:
            self.stdout.write("  ".join(str(c).ljust(w) for c, w in zip(r, widths)))

        total = len(rows)
        entered = sum(1 for r in rows if r[2] > 0)
        interacted = sum(1 for r in rows if r[4] > 0)
        subscribed = sum(1 for r in rows if r[7] == "sí")
        self.stdout.write(
            f"\n{total} usuarios: {entered} han iniciado sesión, {interacted} han interactuado "
            f"con la página, {subscribed} tienen las notificaciones activas."
        )
        if UsageEvent.objects.count() == 0:
            self.stdout.write(self.style.WARNING(
                "Aún no hay eventos registrados: el registro empieza al desplegar esta versión."))

        if o["csv"]:
            with open(o["csv"], "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f, delimiter=";")
                w.writerow(header)
                w.writerows(rows)
            self.stdout.write(f"Guardado en {o['csv']}")
