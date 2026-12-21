import datetime

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Event, Location


def make_event(location, minutes=10, **kw):
    start = kw.pop('start', timezone.now() - datetime.timedelta(hours=1))
    return Event.objects.create(
        location=location, start_time=start, end_time=start + datetime.timedelta(minutes=minutes),
        type=kw.pop('type', 'KETTLE'), class_name='NORMAL', **kw)


class RolesTests(TestCase):
    def staff(self, group):
        u = User.objects.create_user(group.lower(), password='pw', is_staff=True)
        u.groups.add(Group.objects.get(name=group))
        return u

    def test_groups_created_with_view_only(self):
        for name in ('Despliegue', 'Seguimiento'):
            perms = Group.objects.get(name=name).permissions.values_list('codename', flat=True)
            self.assertTrue(perms)
            self.assertTrue(all(p.startswith('view_') for p in perms))

    def test_despliegue_sees_only_its_models(self):
        self.client.force_login(self.staff('Despliegue'))
        for m in ('person', 'location', 'device'):
            self.assertEqual(self.client.get(reverse(f'admin:nilm_{m}_changelist')).status_code, 200, m)
        for m in ('event', 'measurement', 'usageevent', 'eventvalidation'):
            self.assertEqual(self.client.get(reverse(f'admin:nilm_{m}_changelist')).status_code, 403, m)
        self.assertEqual(self.client.get(reverse('admin:auth_user_changelist')).status_code, 403)
        html = self.client.get(reverse('admin:index')).content.decode()
        self.assertIn(reverse('admin:nilm_person_changelist'), html)
        self.assertNotIn(reverse('admin:nilm_event_changelist'), html)
        self.assertNotIn(reverse('admin:auth_user_changelist'), html)

    def test_seguimiento_sees_only_its_models(self):
        self.client.force_login(self.staff('Seguimiento'))
        for m in ('event', 'measurement'):
            self.assertEqual(self.client.get(reverse(f'admin:nilm_{m}_changelist')).status_code, 200, m)
        for m in ('person', 'location', 'device'):
            self.assertEqual(self.client.get(reverse(f'admin:nilm_{m}_changelist')).status_code, 403, m)
        html = self.client.get(reverse('admin:index')).content.decode()
        self.assertIn(reverse('admin:nilm_event_changelist'), html)
        self.assertNotIn(reverse('admin:nilm_person_changelist'), html)
        self.assertNotIn('/nilm/validar/', html)

    def test_read_only(self):
        self.client.force_login(self.staff('Despliegue'))
        self.assertEqual(self.client.get(reverse('admin:nilm_person_add')).status_code, 403)
        # solo lectura: puede exportar lo que ve, pero no importar
        self.assertEqual(self.client.get(reverse('admin:nilm_person_export')).status_code, 200)
        self.assertEqual(self.client.get(reverse('admin:nilm_person_import')).status_code, 403)

    def test_groups_not_overwritten_on_next_migrate(self):
        g = Group.objects.get(name='Despliegue')
        g.permissions.clear()
        from .roles import ensure_roles
        ensure_roles()
        self.assertEqual(g.permissions.count(), 0)


class ImportExportTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('adm', 'a@a.es', 'pw')
        self.client.force_login(self.admin)
        self.loc = Location.objects.create(description='Casa A', address='x', location='1,1')

    def test_pages_open(self):
        for m in ('location', 'person', 'device', 'event', 'eventvalidation'):
            for kind in ('import', 'export'):
                r = self.client.get(reverse(f'admin:nilm_{m}_{kind}'))
                self.assertEqual(r.status_code, 200, f'{m} {kind}')

    def test_measurement_export_needs_filter_when_too_big(self):
        from unittest import mock
        from .models import Device, Measurement
        dev_a = Device.objects.create(device_id='a', location=self.loc)
        other = Location.objects.create(description='Casa Z', address='y', location='2,2')
        dev_b = Device.objects.create(device_id='b', location=other)
        now = timezone.now()
        Measurement.objects.create(device=dev_a, timestamp=now, readings=[1])
        Measurement.objects.create(device=dev_b, timestamp=now, readings=[2])
        url = reverse('admin:nilm_measurement_export')
        with mock.patch('nilm.admin.MeasurementAdmin.export_max_rows', 1):
            r = self.client.post(url, {'format': '0'})
            self.assertRedirects(r, reverse('admin:nilm_measurement_changelist') + '?', fetch_redirect_response=False)
            r = self.client.post(f'{url}?device__location__id__exact={self.loc.pk}', {'format': '0'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content.decode().count('\n'), 2)  # cabecera + 1 fila

    def test_export_csv_contains_row(self):
        make_event(self.loc)
        r = self.client.post(reverse('admin:nilm_event_export'), {'format': '0'})
        self.assertEqual(r.status_code, 200)
        self.assertIn('KETTLE', r.content.decode())

    def test_import_location_csv(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        csv = "id,description,address,location\n,Casa B,Calle 1,\"42.8,-1.6\"\n"
        r = self.client.post(reverse('admin:nilm_location_import'), {
            'import_file': SimpleUploadedFile('l.csv', csv.encode()), 'format': '0'})
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertContains(r, 'Casa B')

    def test_import_alert_event_sends_no_push(self):
        import tablib
        from .admin import EventResource
        data = tablib.Dataset(headers=['id', 'location', 'start_time', 'end_time', 'type', 'class_name'])
        data.append(['', self.loc.pk, '2026-12-01 10:00:00', '2026-12-01 10:05:00', 'OVEN', 'ALERT'])
        with self.captureOnCommitCallbacks() as callbacks:
            result = EventResource().import_data(data, dry_run=False)
        self.assertFalse(result.has_errors() or result.has_validation_errors())
        self.assertEqual(Event.objects.filter(class_name='ALERT').count(), 1)
        self.assertEqual(callbacks, [])  # sin envío de push programado
