from django.apps import AppConfig


class AuditConfig(AppConfig):
    name = "apps.audit"
    verbose_name = "Audit log"

    def ready(self) -> None:
        # Here, not at import: the admin modules load during the admin's
        # autodiscovery, which runs first (config.apps.OpenAdminConfig).
        from apps.audit.admin_audit import connect_before_read

        connect_before_read()
