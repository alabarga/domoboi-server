"""
Importa a la base local los eventos clasificados (nilm.Event) exportados de producción
con scripts/sync_from_production.ps1 (eventos_export.csv).

Los ids no coinciden entre producción y local: cada evento se une al domicilio por su
descripción y al dispositivo por device_id. Se puede relanzar: no duplica (un evento ya
existente con el mismo domicilio, inicio, tipo y origen se salta). Se insertan con
bulk_create, así que no se envía ninguna notificación push.

Uso:
    python manage.py import_events_csv eventos_export.csv
"""
import csv
import json
from datetime import datetime

from django.core.management.base import BaseCommand
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from nilm.models import Device, Event, Location


def _read(path):
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc).splitlines()
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1").splitlines()


def _dt(value):
    """Fecha de psql ('2026-12-15 11:44:00+00' o con microsegundos) -> datetime con zona."""
    if not value:
        return None
    value = value.strip()
    dt = parse_datetime(value) or parse_datetime(value.replace(" ", "T", 1))
    if dt is None:
        try:
            dt = datetime.fromisoformat(value)
        except ValueError:
            return None
    return timezone.make_aware(dt) if timezone.is_naive(dt) else dt


class Command(BaseCommand):
    help = "Importa eventos clasificados exportados de producción."

    def add_arguments(self, parser):
        parser.add_argument("events_csv")
        parser.add_argument("--batch-size", type=int, default=500)

    def handle(self, *args, **options):
        locations = {l.description: l for l in Location.objects.all()}
        devices = {d.device_id: d for d in Device.objects.all()}
        valid_types = {c[0] for c in Event.APPLIANCE_TYPES}
        valid_classes = {c[0] for c in Event.EVENT_CLASSES}
        valid_sources = {c[0] for c in Event.SOURCES}

        existing = set(Event.objects.values_list("location_id", "start_time", "type", "source"))
        batch, created, existing_n, no_location, invalid = [], 0, 0, 0, 0

        def flush():
            nonlocal batch, created
            if batch:
                # ignore_conflicts: respeta uniq_auto_event_device_start
                Event.objects.bulk_create(batch, ignore_conflicts=True)
                created += len(batch)
                batch = []

        for row in csv.DictReader(_read(options["events_csv"])):
            location = locations.get(row.get("location_desc", ""))
            if location is None:
                no_location += 1  # ¿falta importar los dispositivos/domicilios primero?
                continue
            start, end = _dt(row.get("start_time")), _dt(row.get("end_time"))
            etype, cls = row.get("type", ""), row.get("class_name", "")
            source = row.get("source") or "EDGE"
            if not start or not end or etype not in valid_types or cls not in valid_classes \
                    or source not in valid_sources:
                invalid += 1
                continue
            key = (location.pk, start, etype, source)
            if key in existing:
                existing_n += 1
                continue
            existing.add(key)
            try:
                features = json.loads(row["features"]) if row.get("features") else None
            except ValueError:
                features = None
            batch.append(Event(
                location=location, start_time=start, end_time=end, type=etype, class_name=cls,
                description=row.get("description", "") or "", source=source,
                device=devices.get(row.get("device_id", "")),
                confidence=float(row["confidence"]) if row.get("confidence") else None,
                features=features,
            ))
            if len(batch) >= options["batch_size"]:
                flush()
        flush()

        self.stdout.write(self.style.SUCCESS(
            f"Eventos: {created} nuevos, {existing_n} ya existían, "
            f"{no_location} sin domicilio local, {invalid} no válidos."
        ))
