from django.apps import AppConfig


class OperationsConfig(AppConfig):
    name = "apps.operations"
    label = "operations"
    verbose_name = "Operations samples"

    def ready(self) -> None:
        # Registers the metrics.
        from apps.operations import collectors  # noqa: F401
