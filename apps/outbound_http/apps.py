from django.apps import AppConfig


class OutboundHttpConfig(AppConfig):
    name = "apps.outbound_http"
    verbose_name = "Outbound HTTP"

    def ready(self) -> None:
        # urllib3's log records for this client's requests name the
        # target, host, and address, where webhook secrets live.
        from .client import install_log_filter

        install_log_filter()
