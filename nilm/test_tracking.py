import datetime

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Event, EventValidation, Location, UserEvent


def make_event(location, minutes=10, **kw):
    start = kw.pop('start', timezone.now() - datetime.timedelta(hours=1))
    return Event.objects.create(
        location=location, start_time=start, end_time=start + datetime.timedelta(minutes=minutes),
        type=kw.pop('type', 'KETTLE'), class_name='NORMAL', **kw)


class ValidationViewTests(TestCase):
    def setUp(self):
        self.loc = Location.objects.create(description='Casa A', address='x', location='42.8,-1.6')
        self.admin = User.objects.create_superuser('adm', 'a@a.es', 'pw')
        self.user = User.objects.create_user('usr', password='pw')
        self.ev = make_event(self.loc)

    def post(self, action, **data):
        self.client.force_login(self.admin)
        return self.client.post(reverse('nilm:validate_event_save', args=[self.ev.pk]),
                                {'action': action, **data})

    def test_only_admin(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse('nilm:validate_events')).status_code, 302)
        self.assertEqual(self.client.post(reverse('nilm:validate_event_save', args=[self.ev.pk]),
                                          {'action': 'correct'}).status_code, 302)
        self.assertFalse(EventValidation.objects.exists())

    def test_get_shows_event(self):
        self.client.force_login(self.admin)
        r = self.client.get(reverse('nilm:validate_events'))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context['event'], self.ev)

    def test_correct_keeps_event_untouched(self):
        self.post('correct')
        v = EventValidation.objects.get(event=self.ev)
        self.assertEqual((v.status, v.corrected_type, v.validator), ('CORRECT', '', self.admin))
        self.ev.refresh_from_db()
        self.assertEqual(self.ev.type, 'KETTLE')

    def test_change_appliance(self):
        self.post('change', type='MICROWAVE', comment='era el micro')
        v = EventValidation.objects.get(event=self.ev)
        self.assertEqual((v.status, v.corrected_type, v.comment), ('CORRECTED', 'MICROWAVE', 'era el micro'))
        self.ev.refresh_from_db()
        self.assertEqual(self.ev.type, 'KETTLE')

    def test_change_to_same_type_rejected(self):
        self.post('change', type='KETTLE')
        self.assertFalse(EventValidation.objects.exists())

    def test_change_to_other_requires_name(self):
        self.post('change', type='OTHER')
        self.assertFalse(EventValidation.objects.exists())
        self.post('change', type='OTHER', other_name='  cafetera  ')
        v = EventValidation.objects.get()
        self.assertEqual((v.corrected_type, v.corrected_other_name, v.corrected_label), ('OTHER', 'cafetera', 'cafetera'))

    def test_noise(self):
        self.post('noise')
        v = EventValidation.objects.get()
        self.assertEqual(v.status, 'NOISE')
        self.assertIsNone(v.final_type)

    def test_duration_changed_only_when_edited(self):
        local = lambda dt: timezone.localtime(dt).strftime('%Y-%m-%dT%H:%M')
        # mismos valores (precisión de minuto): no cuenta como corrección
        self.post('correct', start=local(self.ev.start_time), end=local(self.ev.end_time))
        self.assertEqual(EventValidation.objects.get().status, 'CORRECT')
        new_end = self.ev.end_time + datetime.timedelta(minutes=5)
        self.post('correct', start=local(self.ev.start_time), end=local(new_end))
        v = EventValidation.objects.get()
        self.assertEqual(v.status, 'CORRECTED')
        self.assertEqual(v.corrected_end, new_end.replace(second=0, microsecond=0))
        self.assertIsNone(v.corrected_start)

    def test_end_before_start_rejected(self):
        local = lambda dt: timezone.localtime(dt).strftime('%Y-%m-%dT%H:%M')
        self.post('correct', start=local(self.ev.end_time), end=local(self.ev.start_time))
        self.assertFalse(EventValidation.objects.exists())

    def test_queue_moves_on_skip_and_undo(self):
        newer = make_event(self.loc, start=timezone.now() - datetime.timedelta(minutes=30))
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse('nilm:validate_events')).context['event'], newer)
        r = self.client.post(reverse('nilm:validate_event_save', args=[newer.pk]), {'action': 'skip'})
        self.assertIn(f'skip={newer.pk}', r['Location'])
        r = self.client.get(r['Location'])
        self.assertEqual(r.context['event'], self.ev)
        self.post('correct')
        self.client.post(reverse('nilm:validate_event_undo', args=[self.ev.pk]))
        self.assertFalse(EventValidation.objects.exists())

    def test_revalidating_updates_same_row(self):
        self.post('correct')
        self.post('noise')
        self.assertEqual(EventValidation.objects.count(), 1)
        self.assertEqual(EventValidation.objects.get().status, 'NOISE')


class RegisterApplianceTests(TestCase):
    def setUp(self):
        self.a = Location.objects.create(description='A', address='x', location='1,1')
        self.b = Location.objects.create(description='B', address='x', location='1,1')
        self.u1 = User.objects.create_user('u1', password='pw')
        self.u2 = User.objects.create_user('u2', password='pw')
        self.u1.profile.locations.add(self.a)
        self.u2.profile.locations.add(self.b)
        self.url = reverse('nilm:register_appliance')

    def test_login_required(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_register_on_and_off(self):
        self.client.force_login(self.u1)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.client.post(self.url, {'location': self.a.pk, 'appliance': 'KETTLE', 'action': 'ON'})
        when = (timezone.localtime() - datetime.timedelta(minutes=3)).strftime('%Y-%m-%dT%H:%M')
        self.client.post(self.url, {'location': self.a.pk, 'appliance': 'KETTLE', 'action': 'OFF', 'when': when})
        evs = list(UserEvent.objects.order_by('created_at'))
        self.assertEqual([(e.action, e.user) for e in evs], [('ON', self.u1), ('OFF', self.u1)])
        self.assertLess(evs[1].timestamp, evs[0].timestamp)

    def test_other_appliance(self):
        self.client.force_login(self.u1)
        self.client.post(self.url, {'location': self.a.pk, 'appliance': 'OTHER', 'action': 'ON'})
        self.assertFalse(UserEvent.objects.exists())
        self.client.post(self.url, {'location': self.a.pk, 'appliance': 'OTHER', 'other_name': 'Cafetera', 'action': 'ON'})
        e = UserEvent.objects.get()
        self.assertEqual((e.appliance, e.other_name, e.appliance_label), ('OTHER', 'Cafetera', 'Cafetera'))
        self.assertContains(self.client.get(self.url), 'Cafetera')

    def test_cannot_use_foreign_location(self):
        self.client.force_login(self.u1)
        r = self.client.post(self.url, {'location': self.b.pk, 'appliance': 'KETTLE', 'action': 'ON'})
        self.assertEqual(r.status_code, 404)
        self.assertFalse(UserEvent.objects.exists())

    def test_rejects_bad_values_and_future(self):
        self.client.force_login(self.u1)
        self.client.post(self.url, {'location': self.a.pk, 'appliance': 'NOPE', 'action': 'ON'})
        self.client.post(self.url, {'location': self.a.pk, 'appliance': 'TV', 'action': 'MAYBE'})
        fut = (timezone.localtime() + datetime.timedelta(hours=2)).strftime('%Y-%m-%dT%H:%M')
        self.client.post(self.url, {'location': self.a.pk, 'appliance': 'TV', 'action': 'ON', 'when': fut})
        self.assertFalse(UserEvent.objects.exists())

    def test_delete_only_own(self):
        e = UserEvent.objects.create(user=self.u1, location=self.a, appliance='TV', action='ON',
                                     timestamp=timezone.now())
        self.client.force_login(self.u2)
        self.client.post(reverse('nilm:delete_user_event', args=[e.pk]))
        self.assertTrue(UserEvent.objects.filter(pk=e.pk).exists())
        self.client.force_login(self.u1)
        self.client.post(reverse('nilm:delete_user_event', args=[e.pk]))
        self.assertFalse(UserEvent.objects.filter(pk=e.pk).exists())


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
        # sin permiso de importar: ni exportar ni importar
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

    def test_measurement_has_no_import_export(self):
        from django.urls import NoReverseMatch
        with self.assertRaises(NoReverseMatch):
            reverse('admin:nilm_measurement_export')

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
