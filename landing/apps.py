from django.apps import AppConfig


class LandingConfig(AppConfig):
    name = 'landing'
    default_auto_field = 'django.db.models.BigAutoField'

    def ready(self):
        from . import checks  # noqa: F401
