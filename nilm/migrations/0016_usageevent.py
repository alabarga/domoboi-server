import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("nilm", "0015_appliance_power_w"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="UsageEvent",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "timestamp",
                    models.DateTimeField(
                        db_index=True, default=django.utils.timezone.now
                    ),
                ),
                (
                    "kind",
                    models.CharField(
                        choices=[
                            ("LOGIN", "Inicio de sesión"),
                            ("LOGOUT", "Cierre de sesión"),
                            ("PAGE_VIEW", "Página vista"),
                            ("INTERACTION", "Interacción"),
                            ("PUSH_SUBSCRIBE", "Alta de notificaciones"),
                            ("PUSH_UNSUBSCRIBE", "Baja de notificaciones"),
                        ],
                        max_length=20,
                    ),
                ),
                ("path", models.CharField(blank=True, max_length=200)),
                ("view_name", models.CharField(blank=True, max_length=100)),
                ("detail", models.CharField(blank=True, max_length=80)),
                (
                    "client",
                    models.CharField(
                        blank=True,
                        help_text="pwa o browser (lo informa el navegador)",
                        max_length=10,
                    ),
                ),
                (
                    "session",
                    models.CharField(
                        blank=True, help_text="hash corto de la sesión", max_length=16
                    ),
                ),
                (
                    "user",
                    models.ForeignKey(
                        blank=True,
                        db_constraint=False,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="usage_events",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "verbose_name": "evento de uso",
                "verbose_name_plural": "uso de la app",
                "ordering": ["-timestamp"],
                "indexes": [
                    models.Index(
                        fields=["user", "timestamp"], name="usage_user_ts_idx"
                    ),
                    models.Index(
                        fields=["kind", "timestamp"], name="usage_kind_ts_idx"
                    ),
                ],
            },
        ),
    ]
