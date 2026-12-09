from django.apps import AppConfig


class NilmConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'nilm'

    def ready(self):
        from . import usage
        usage.connect_signals()
