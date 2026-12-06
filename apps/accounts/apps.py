from django.apps import AppConfig


class AccountsConfig(AppConfig):
    name = "apps.accounts"
    verbose_name = "Accounts"

    def ready(self) -> None:
        from allauth.account import signals as account_signals
        from allauth.mfa import signals as mfa_signals
        from django.contrib.auth.signals import user_logged_out
        from django.core import checks

        from apps.accounts.checks import check_webauthn_origins
        from apps.accounts.receivers import (
            forget_session_on_logout,
            lift_add_email_block,
        )

        checks.register(check_webauthn_origins)

        user_logged_out.connect(
            forget_session_on_logout, dispatch_uid="apps.accounts.forget_session"
        )
        # allauth.mfa (ready before this app) refuses every added address
        # for an Account with MFA. OPEN's receiver calls that refusal and
        # lifts it only after a recent two-factor reauthentication (#464,
        # ADR 0105). If the disconnect ever finds nothing, allauth's
        # receiver still runs first and the refusal stands.
        account_signals._add_email.disconnect(mfa_signals.on_add_email)
        account_signals._add_email.connect(
            lift_add_email_block, dispatch_uid="apps.accounts.lift_add_email_block"
        )
