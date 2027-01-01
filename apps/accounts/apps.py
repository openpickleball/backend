from django.apps import AppConfig


class AccountsConfig(AppConfig):
    name = "apps.accounts"
    verbose_name = "Accounts"

    def ready(self) -> None:
        from allauth.account import signals as account_signals
        from allauth.mfa import signals as mfa_signals
        from allauth.socialaccount.models import SocialAccount
        from allauth.socialaccount.signals import social_account_added
        from django.contrib.auth.signals import user_logged_out
        from django.core import checks
        from django.db.models.signals import pre_save

        from apps.accounts.checks import check_webauthn_origins
        from apps.accounts.receivers import (
            forget_session_on_logout,
            lift_add_email_block,
        )
        from apps.accounts.sign_in_methods import (
            connect_receivers,
            sign_in_method_changed,
        )
        from apps.accounts.sign_in_notice import note_change
        from apps.accounts.social_adapter import (
            clear_extra_data,
            install_frontend_callback_urls,
            lock_before_update,
            record_connect,
        )
        from apps.accounts.social_callback import install_callback_transactions

        checks.register(check_webauthn_origins)

        # Social login (#176, ADR 0151): every provider account is stored
        # with empty extra_data, and every provider callback URL is on the
        # web app's origin.
        pre_save.connect(
            clear_extra_data,
            sender=SocialAccount,
            dispatch_uid="apps.accounts.clear_extra_data",
        )
        # And an existing row is saved only under the Account lock, then
        # its own, so a login never writes back a row deleted meanwhile.
        pre_save.connect(
            lock_before_update,
            sender=SocialAccount,
            dispatch_uid="apps.accounts.lock_before_update",
        )
        install_frontend_callback_urls()
        # And a callback asks the provider with no transaction open (#177).
        install_callback_transactions()
        social_account_added.connect(
            record_connect, dispatch_uid="apps.accounts.record_connect"
        )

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
        # One OPEN signal for every change to how an Account signs in (#976).
        connect_receivers()
        # And one email to the player for each action that made one.
        sign_in_method_changed.connect(
            note_change, dispatch_uid="apps.accounts.note_change"
        )
