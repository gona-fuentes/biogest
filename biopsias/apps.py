from django.apps import AppConfig


class BiopsiasConfig(AppConfig):
    name = 'biopsias'
    verbose_name = 'Biopsias y trazabilidad'

    def ready(self):
        from . import signals  # noqa: F401
