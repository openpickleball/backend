from django.apps import AppConfig


class PartnersConfig(AppConfig):
    name = "apps.partners"
    label = "partners"
    verbose_name = "Partners"

    def ready(self) -> None:
        from apps.accounts.sign_in_methods import sign_in_method_changed
        from apps.partners.linked_apps import end_access_on_sign_in_change

        # A new password or a first two-factor method ends every AI
        # assistant's access (#944), in the change's own transaction.
        sign_in_method_changed.connect(
            end_access_on_sign_in_change,
            dispatch_uid="apps.partners.end_access_on_sign_in_change",
        )
