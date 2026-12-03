from django.apps import AppConfig
from django.db.models.signals import post_migrate


class ClientsConfig(AppConfig):
    name = "adspend.web.clients"
    label = "clients"
    verbose_name = "Clients"

    def ready(self) -> None:
        from adspend.web.clients.roles import ensure_roles

        # After every migrate, when every app's permissions exist.
        post_migrate.connect(ensure_roles, dispatch_uid="adspend.web.clients.roles")
