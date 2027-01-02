"""Every model that links to an Account or a Player is in the export, or
listed here with the reason it is not (issue #39, ADR 0051).

A new model with a foreign key or one-to-one link to ``AUTH_USER_MODEL``
or ``players.Player`` fails this test until it is exported (a section in
``apps.exports.builder``) or excluded below with a reason.
"""

from django.apps import apps
from django.contrib.auth import get_user_model

from apps.players.models import Player

# (model label, field name): the export section that holds it.
EXPORTED: dict[tuple[str, str], str] = {
    ("account.EmailAddress", "user"): "email_addresses",
    ("mfa.Authenticator", "user"): "mfa_methods",
    ("socialaccount.SocialAccount", "user"): "connected_providers",
    ("usersessions.UserSession", "user"): "sessions",
    ("accounts.AgreementAcceptance", "account"): "agreements",
    ("players.Player", "account"): "profile",
    ("players.PlayerPrivacy", "player"): "profile.privacy",
    ("players.SignupHold", "account"): "signup_hold",
    ("clubs.OrganizerMember", "account"): "organizer_memberships",
    ("players.ClubMembership", "player"): "club_memberships",
    ("clubs.ClubRole", "account"): "club_roles",
    ("clubs.OrganizerReport", "reporter"): "organizer_reports",
    ("clubs.ClubReport", "reporter"): "club_reports",
    ("clubs.ClubPictureReport", "reporter"): "club_picture_reports",
    ("players.PictureReport", "reporter"): "picture_reports",
    ("partners.PartnerApplication", "user"): "partner_applications",
    ("platform_links.PlatformPlayerLink", "player"): "platform_player_links",
    ("matches.SubmissionBatch", "submitted_by_user"): "submission_batches",
    ("matches.Match", "submitted_by_user"): "submitted_matches",
    ("matches.MatchParticipant", "player"): "matches",
    ("matches.MatchConfirmation", "player"): "confirmations",
    ("matches.MatchVouch", "account"): "vouches",
    ("matches.VoidDispute", "player"): "void_disputes",
    ("ratings.RatingState", "player"): "ratings",
    ("ratings.RatingHistory", "player"): "rating_history",
    ("audit.AuditEvent", "actor_user"): "audit_events",
    ("oauth2_provider.AccessToken", "user"): "oauth",
    ("oauth2_provider.RefreshToken", "user"): "oauth",
    ("oauth2_provider.IDToken", "user"): "oauth",
    ("oauth2_provider.Grant", "user"): "oauth",
    ("oauth2_provider.DeviceGrant", "user"): "oauth",
    ("partners.LinkConsent", "account"): "link_consents",
    ("notifications.Notification", "account"): "notifications",
    ("notifications.PushSubscription", "account"): "push_subscriptions",
}

# (model label, field name): why it is not exported.
EXCLUDED: dict[tuple[str, str], str] = {
    ("admin.LogEntry", "user"): (
        "Staff admin history; its object_repr can name other records. The "
        "admin changes the Account made are in audit_events (admin.*)."
    ),
    ("clubs.Organizer", "verified_by"): (
        "A staff action on an Organizer, shown as the Account's own "
        "organizer.verify event in audit_events."
    ),
    ("matches.BulkVoidRun", "requested_by"): (
        "A staff action on another submitter's matches (#542), or an "
        "Organizer member's void of its Event's upload (#761), shown as the "
        "Account's own match.bulk_void event in audit_events once the run "
        "finishes; an unfinished run is passing operational state."
    ),
    ("matches.BulkVoidRun", "submitted_by_user"): (
        "A moderator's run over the Account's matches (#542). Its result is "
        "already in the export as the voided status of each submitted match; "
        "the run holds only the moderator's note and counts."
    ),
    ("accounts.NewDeviceNotice", "account"): (
        "When the last new sign-in email went out and how many sign-ins wait "
        "for the next one (ADR 0047), deleted a day after the last email: "
        "passing working state, like a queued email. The sessions are in the "
        "export."
    ),
    ("matches.NoticeDigestEntry", "account"): (
        "A match notice waiting for the hourly digest email (#37, ADR 0127), "
        "deleted once sent or stale; like a queued email, passing working "
        "state. Each notice is in the export as its notification."
    ),
    ("partners.PartnerApplication", "approved_by"): (
        "A staff action on an application, shown as the Account's own "
        "events in audit_events."
    ),
    ("partners.LinkRequest", "account"): (
        "A pending Log in with OPEN request (#75) that lives at most ten "
        "minutes, deleted when the player approves or denies it, or when a "
        "remembered consent approves it at authorize (#76); the approval "
        "is in audit_events (oauth_link.authorize)."
    ),
    ("partners.PartnerApplication", "first_approved_by"): (
        "A platform's pending first approval by a moderator, shown as the "
        "Account's own oauth_app.approve event in audit_events."
    ),
    ("partners.PartnerApplication", "linking_approved_by"): (
        "A moderator's Log in with OPEN approval (#75), shown as the "
        "Account's own oauth_app.linking_approve event in audit_events."
    ),
    ("partners.PartnerApplication", "linking_first_approved_by"): (
        "A platform's pending first Log in with OPEN approval by a moderator "
        "(#75), shown as the Account's own oauth_app.linking_approve event "
        "in audit_events."
    ),
    ("partners.PartnerApplication", "direct_approved_by"): (
        "A moderator's direct submission approval (#554, ADR 0128), shown "
        "as the Account's own oauth_app.direct_approve event in audit_events."
    ),
    ("partners.PartnerApplication", "direct_first_approved_by"): (
        "A pending first direct submission approval by a moderator (#554), "
        "shown as the Account's own oauth_app.direct_approve event in "
        "audit_events."
    ),
    ("exports.DataExport", "account"): "The export itself.",
    ("webhooks.WebhookEvent", "player"): (
        "A rating change for an app the player linked (#85, "
        "ADR 0135), deleted after 30 days: a copy of the rating history, "
        "which the export holds."
    ),
    ("ratings.RatingPercentile", "player"): (
        "A stat derived from other players' ratings and recomputed every "
        "refresh (#57, ADR 0109); the export holds the player's own ratings."
    ),
    ("ratings.RatingNotice", "player"): (
        "Which rating changes the daily email has not told the player about "
        "(#58, ADR 0145); working state. The export holds the rating history "
        "it points at."
    ),
    ("players.PictureReport", "player"): (
        "Other Accounts' reports of the player's picture: the player is never "
        "told who reported them (ADR 0107)."
    ),
    ("platform_links.PlatformPlayerLink", "confirmed_by"): (
        "An Organizer member's confirmation of another player's link; the "
        "member's own platform_player_link.confirm events are in audit_events."
    ),
    ("clubs.OrganizerInvite", "invited_by"): (
        "Short-lived and deleted once accepted or expired; the sender's own "
        "organizer_invite.create events are in audit_events."
    ),
    ("clubs.ClubInvite", "invited_by"): (
        "Short-lived and deleted once accepted or expired; the sender's own "
        "club_invite.create events are in audit_events."
    ),
}


def _links() -> set[tuple[str, str]]:
    """Every (model label, field) with a link to an Account or a Player."""
    targets = {get_user_model(), Player}
    return {
        (model._meta.label, field.name)
        for model in apps.get_models()
        for field in model._meta.concrete_fields
        if field.is_relation
        and (field.many_to_one or field.one_to_one)
        and field.related_model in targets
    }


def _unlisted(links: set[tuple[str, str]]) -> set[tuple[str, str]]:
    return links - set(EXPORTED) - set(EXCLUDED)


def test_every_link_is_exported_or_excluded() -> None:
    assert _unlisted(_links()) == set()


def test_every_listed_link_exists() -> None:
    assert set(EXPORTED) | set(EXCLUDED) <= _links()


def test_no_link_is_both_exported_and_excluded() -> None:
    assert set(EXPORTED) & set(EXCLUDED) == set()


def test_a_new_unlisted_link_is_reported() -> None:
    new = ("madeup.NewThing", "account")

    assert _unlisted(_links() | {new}) == {new}


def test_no_many_to_many_link_to_an_account_or_player() -> None:
    # Groups and permissions are reached from the Account, not to it.
    targets = {get_user_model(), Player}
    found = {
        (model._meta.label, field.name)
        for model in apps.get_models()
        for field in model._meta.many_to_many
        if field.related_model in targets
    }
    assert found == set()
