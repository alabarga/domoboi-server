from django.apps import AppConfig
from django.db.models.signals import post_migrate


class NilmConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'nilm'

    def ready(self):
        from . import usage
        usage.connect_signals()
        from . import roles
        post_migrate.connect(roles.ensure_roles, sender=self, dispatch_uid='nilm_ensure_roles')
