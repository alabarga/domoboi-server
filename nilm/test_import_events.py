import csv
import os
import tempfile
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from .models import Device, Event, Location


class ImportEventsCsvTests(TestCase):
    def setUp(self):
        self.loc = Location.objects.create(description='Casa Ñ', address='x', location='1,1')
        self.dev = Device.objects.create(device_id='dev1', model='M', device_type='DOMOBOI', location=self.loc)
        fd, self.path = tempfile.mkstemp(suffix='.csv')
        os.close(fd)
        self.addCleanup(os.remove, self.path)
        cols = ['device_id', 'location_desc', 'start_time', 'end_time', 'type', 'class_name',
                'description', 'source', 'confidence', 'features']
        rows = [
            ['dev1', 'Casa Ñ', '2026-12-15 11:44:00+00', '2026-12-15 11:54:00.250000+00', 'KETTLE',
             'NORMAL', 'hervidor', 'AUTO', '0.91', '{"mean_w": 1800}'],
            ['', 'Casa Ñ', '2026-12-15 12:00:00+00', '2026-12-15 12:05:00+00', 'TV', 'NORMAL', '', 'EDGE', '', ''],
            ['dev1', 'Otra casa', '2026-12-15 13:00:00+00', '2026-12-15 13:05:00+00', 'TV', 'NORMAL', '', 'AUTO', '', ''],
            ['dev1', 'Casa Ñ', '2026-12-15 14:00:00+00', '2026-12-15 14:05:00+00', 'NAVE', 'NORMAL', '', 'AUTO', '', ''],
        ]
        with open(self.path, 'w', newline='', encoding='cp1252') as f:
            w = csv.writer(f)
            w.writerow(cols)
            w.writerows(rows)

    def run_cmd(self):
        out = StringIO()
        call_command('import_events_csv', self.path, stdout=out)
        return out.getvalue()

    def test_imports_once_and_skips_bad_rows(self):
        msg = self.run_cmd()
        self.assertEqual(Event.objects.count(), 2)
        ev = Event.objects.get(type='KETTLE')
        self.assertEqual((ev.device, ev.confidence, ev.features, ev.source), (self.dev, 0.91, {'mean_w': 1800}, 'AUTO'))
        self.assertIsNone(Event.objects.get(type='TV').device)
        self.assertIn('2 nuevos', msg)
        self.assertIn('1 sin domicilio', msg)
        self.assertIn('1 no válidos', msg)

    def test_rerun_does_not_duplicate(self):
        self.run_cmd()
        msg = self.run_cmd()
        self.assertEqual(Event.objects.count(), 2)
        self.assertIn('0 nuevos, 2 ya existían', msg)

    def test_no_push_side_effects(self):
        # bulk_create no dispara post_save: push_* queda a 0
        self.run_cmd()
        self.assertEqual(sum(Event.objects.values_list('push_sent', flat=True)), 0)
