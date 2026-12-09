"""Tests del registro de uso (nilm/usage.py).  python manage.py test nilm.test_usage"""
import json
from io import StringIO
from unittest import mock

from django.contrib.auth.models import AnonymousUser, User
from django.core.management import call_command
from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.utils import timezone

from nilm.usage import UsageEvent, UsageMiddleware, record

K = UsageEvent.Kind


def html(_request):
    return HttpResponse("<p>hola</p>", content_type="text/html")


class MiddlewareTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ana", password="x")
        self.rf = RequestFactory()

    def _get(self, path="/nilm/", user=None, response=html, method="get", **extra):
        request = getattr(self.rf, method)(path, **extra)
        request.user = user or self.user
        return UsageMiddleware(response)(request)

    def test_logs_page_view_of_authenticated_user(self):
        self._get("/nilm/locations/")
        ev = UsageEvent.objects.get()
        self.assertEqual((ev.user, ev.kind, ev.path), (self.user, K.PAGE_VIEW, "/nilm/locations/"))

    def test_ignores_anonymous(self):
        self._get(user=AnonymousUser())
        self.assertEqual(UsageEvent.objects.count(), 0)

    def test_ignores_excluded_paths(self):
        for path in ("/static/css/a.css", "/admin/", "/nilm/api/events/", "/nilm/sw.js",
                     "/webpush/save_information", "/reconstruction/", "/favicon.ico"):
            self._get(path)
        self.assertEqual(UsageEvent.objects.count(), 0)

    def test_ignores_non_get_errors_non_html_and_partials(self):
        self._get(method="post")
        self._get(response=lambda r: HttpResponse("x", status=404, content_type="text/html"))
        self._get(response=lambda r: HttpResponse("{}", content_type="application/json"))
        self._get(HTTP_HX_REQUEST="true")
        self._get(HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(UsageEvent.objects.count(), 0)

    def test_logging_failure_never_breaks_the_response(self):
        with mock.patch.object(UsageEvent.objects, "create", side_effect=RuntimeError("db caída")):
            with self.assertLogs("nilm.usage", level="ERROR"):
                response = self._get()
        self.assertEqual(response.status_code, 200)


class SignalAndViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ana", password="x")

    def test_login_and_logout_are_recorded(self):
        self.client.force_login(self.user)
        self.client.logout()
        self.assertEqual(list(UsageEvent.objects.order_by("id").values_list("kind", "user")),
                         [(K.LOGIN, self.user.pk), (K.LOGOUT, self.user.pk)])

    def test_interaction_endpoint(self):
        self.client.force_login(self.user)
        r = self.client.post("/nilm/api/usage/", json.dumps(
            {"path": "/nilm/locations/", "detail": "x" * 200, "client": "pwa"}), content_type="application/json")
        self.assertEqual(r.status_code, 204)
        ev = UsageEvent.objects.get(kind=K.INTERACTION)
        self.assertEqual((ev.user, ev.path, ev.client, len(ev.detail)), (self.user, "/nilm/locations/", "pwa", 80))
        self.assertTrue(ev.session)

    def test_interaction_endpoint_rejects_bad_requests(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.post("/nilm/api/usage/", "no json", content_type="application/json").status_code, 400)
        self.assertEqual(self.client.get("/nilm/api/usage/").status_code, 405)
        self.client.logout()
        self.assertEqual(self.client.post("/nilm/api/usage/", "{}", content_type="application/json").status_code, 302)
        self.assertEqual(UsageEvent.objects.filter(kind=K.INTERACTION).count(), 0)

    def test_untrusted_path_and_client_are_sanitised(self):
        self.client.force_login(self.user)
        self.client.post("/nilm/api/usage/", json.dumps({"path": "http://evil", "client": "<b>"}),
                         content_type="application/json")
        ev = UsageEvent.objects.get(kind=K.INTERACTION)
        self.assertEqual((ev.path, ev.client), ("", "browser"))

    def test_push_subscription_and_deleting_user(self):
        from webpush.models import PushInformation, SubscriptionInfo
        sub = SubscriptionInfo.objects.create(browser="chrome", endpoint="https://x.test/1", auth="a", p256dh="p")
        PushInformation.objects.create(user=self.user, subscription=sub)
        sub.delete()                                   # baja: se borra la suscripción (y en cascada la info)
        self.assertEqual(list(UsageEvent.objects.order_by("id").values_list("kind", flat=True)),
                         [K.PUSH_SUBSCRIBE, K.PUSH_UNSUBSCRIBE])
        # borrar un usuario con suscripción activa no puede fallar por el registro
        sub2 = SubscriptionInfo.objects.create(browser="chrome", endpoint="https://x.test/2", auth="a", p256dh="p")
        PushInformation.objects.create(user=self.user, subscription=sub2)
        self.user.delete()
        self.assertTrue(UsageEvent.objects.filter(kind=K.PUSH_SUBSCRIBE).exists())

    def test_record_helper_swallows_errors(self):
        with mock.patch.object(UsageEvent.objects, "create", side_effect=RuntimeError):
            with self.assertLogs("nilm.usage", level="ERROR"):
                self.assertIsNone(record(K.LOGIN, user=self.user))


class ReportTests(TestCase):
    def setUp(self):
        self.ana = User.objects.create_user("ana", password="x")
        self.beto = User.objects.create_user("beto", password="x")
        self.admin = User.objects.create_superuser("admin", password="x")
        for kind in (K.LOGIN, K.PAGE_VIEW, K.PAGE_VIEW, K.INTERACTION):
            UsageEvent.objects.create(user=self.ana, kind=kind)
        UsageEvent.objects.create(user=self.beto, kind=K.LOGIN)
        UsageEvent.objects.create(user=self.admin, kind=K.PAGE_VIEW)

    def _run(self, *args):
        out = StringIO()
        call_command("usage_report", *args, stdout=out)
        return out.getvalue()

    def test_summary_counts_and_excludes_staff_by_default(self):
        out = self._run()
        self.assertIn("2 usuarios: 2 han iniciado sesión, 1 han interactuado", out)
        self.assertNotIn("admin", out.split("Uso de la app")[1].split("\n\n")[0].replace("usuario", ""))
        self.assertIn("3 usuarios", self._run("--include-staff"))

    def test_csv_and_purge(self):
        import os, tempfile
        path = os.path.join(tempfile.mkdtemp(), "uso.csv")
        self._run("--csv", path)
        content = open(path, encoding="utf-8-sig").read()
        self.assertIn("usuario;ultimo_acceso;accesos", content)
        self.assertIn("ana;", content)
        UsageEvent.objects.filter(user=self.beto).update(timestamp=timezone.now() - timezone.timedelta(days=400))
        self.assertIn("1 eventos borrados", self._run("--purge", "365"))
        self.assertFalse(UsageEvent.objects.filter(user=self.beto).exists())


class AdminUserListTests(TestCase):
    def test_pwa_last_seen_comes_from_usage_events(self):
        admin_user = User.objects.create_superuser("root", password="x")
        ana = User.objects.create_user("ana", password="x")
        UsageEvent.objects.create(user=ana, kind=K.INTERACTION, client="browser")
        pwa = UsageEvent.objects.create(user=ana, kind=K.INTERACTION, client="pwa")
        UsageEvent.objects.create(user=ana, kind=K.INTERACTION, client="browser")
        self.client.force_login(admin_user)
        r = self.client.get("/admin/auth/user/")
        self.assertEqual(r.status_code, 200)
        users = {u.username: u for u in r.context["cl"].result_list}
        self.assertEqual((users["ana"].pwa_last_seen, users["root"].pwa_last_seen), (pwa.timestamp, None))
        r = self.client.get("/admin/")
        self.assertEqual((r.status_code, r.context["push_reach_pct"]), (200, None))
