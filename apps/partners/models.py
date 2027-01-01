"""Partner Applications: the OAuth clients partners use to reach OPEN.

``PartnerApplication`` is django-oauth-toolkit's swapped Application model
(``OAUTH2_PROVIDER_APPLICATION_MODEL``, decision Q3). Approval decides
whether an application can get production tokens (#29), so it is
security-sensitive (CLAUDE.md, hard rule 8): ``approved_at``,
``approved_by``, and ``scope_set``, with the first approval of a
platform, suspension, and revocation (``REVIEW_FIELDS``), are written only
through ``update_fields``, by the approval service
(``apps.partners.approval``). The Scope Set names the scopes an approved
application may hold (``apps.partners.scopes``, #28); an unapproved one
holds none.

Log in with OPEN (#75) needs its own approval (``LINKING_FIELDS``):
``linking_approved_at`` and ``linking_approved_by``, with a platform's
pending first linking approval, are written the same way, only by the
approval service through ``update_fields``. While set, the application may
hold the linking scopes for players, or an AI assistant ``players:read``
(``apps.partners.scopes.linking_scopes_for``).

Direct submission (#554, ADR 0128) needs its own approval too
(``DIRECT_FIELDS``): ``direct_approved_at`` and ``direct_approved_by``,
with a pending first direct approval, are written the same way, only by
the approval service through ``update_fields``: a Scope Set without
``matches:write`` clears them, and suspension clears a pending first
one. While ``direct_approved_at`` is set, and while the application is
approved, not suspended or revoked, and holds ``matches:write``, it has
direct authority (``apps.matches.permissions.has_direct_authority``).
``direct_trial_ended_at`` is when its trial ended (#557): the application
is in its trial while it is approved for direct submission and that field
is empty (``in_direct_trial``). The daily trial end
(``apps.partners.trials``) sets it; whatever clears the approval clears
it too, so a new approval starts a new trial, and a suspension keeps it.

A rotation of the client secret (#118, ``apps.partners.secrets``) keeps
the old secret's stored hash in ``previous_client_secret`` until
``previous_client_secret_expires_at`` (``SECRET_ROTATION_FIELDS``),
written the same way, only through ``update_fields``.

``is_assistant`` (``ASSISTANT_FIELDS``, #942, ADR 0159) says that the
application is an AI assistant, its own kind of client: a public one, with
no client secret it can use and no Scope Set, that may hold only
``players:read`` for a player. It is written the same way, only by the
approval service (``set_assistant``) through ``update_fields``, and only
before the first approval. Any other application is what it was before.

``card_origins`` (``CARD_FIELDS``, #717, ADR 0149) lists the sites that
may frame the application's rating cards. The owner sets it at
registration and changes it through ``apps.partners.registration``.
"""

from collections.abc import Collection
from datetime import datetime, timedelta
from typing import Any, ClassVar, Final, NoReturn

from django.conf import settings
from django.contrib.auth.hashers import check_password, identify_hasher
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import F, Q
from django.utils import timezone
from oauth2_provider.models import AbstractApplication

from apps.audit.access import AccessChange, Actor, AuditedAccessModel
from apps.audit.models import AuditAction
from apps.clubs.models import (
    CLOSED_ORGANIZER_MESSAGE,
    Club,
    Organizer,
    _LinkMessagesModel,
    names_closed_organizer,
    refuse_closed_organizer,
)
from apps.partners.scopes import ScopeSet

# Written only through update_fields, by the approval service (#29).
APPROVAL_FIELDS = ("approved_at", "approved_by", "scope_set")
# Every field the approval service writes (#29): approval, a platform's
# pending first approval, suspension, and revocation. A full save never
# writes them, and a new application starts with none of them set.
REVIEW_FIELDS = (
    *APPROVAL_FIELDS,
    "first_approved_at",
    "first_approved_by",
    "first_approved_scope_set",
    "suspended_at",
    "revoked_at",
)
# The Log in with OPEN approval (#75), and a platform's pending first
# one: written only through update_fields, by the approval service
# (approve_linking, withdraw_linking, and revocation, which clears it). A
# full save never writes them, and a new application starts with none.
LINKING_FIELDS = (
    "linking_approved_at",
    "linking_approved_by",
    "linking_first_approved_at",
    "linking_first_approved_by",
)
# The direct submission approval (#554, ADR 0128), and a pending first
# one: written only through update_fields, by the approval service.
# approve_direct writes them and withdraw_direct clears them;
# set_scope_set to a set without matches:write clears them all;
# suspend_application clears a pending first one and keeps a completed
# one; unsuspension and revocation leave them as they are. The end of the
# application's trial (#557) is the one field here that the daily trial
# end sets (apps.partners.trials), and the approval service clears it with
# the approval. A full save never writes them, and a new application
# starts with none.
DIRECT_FIELDS = (
    "direct_approved_at",
    "direct_approved_by",
    "direct_first_approved_at",
    "direct_first_approved_by",
    "direct_trial_ended_at",
)
# The open production access request (#430): written only through
# update_fields, by the request service (apps.partners.registration) and
# the approval service, which closes it. A full save never writes it, and
# a new application starts with none open.
REQUEST_FIELDS = ("production_requested_at",)
# The previous client secret's stored hash and its expiry (#118): written
# only through update_fields, by the rotation service
# (apps.partners.secrets). A full save never writes them, so a stale copy
# cannot bring back a revoked previous secret, and a new application
# starts with neither.
SECRET_ROTATION_FIELDS = (
    "previous_client_secret",
    "previous_client_secret_expires_at",
)
# Whether the application is an AI assistant (#942, ADR 0159): written only
# through update_fields, by the approval service (set_assistant). A full
# save never writes it, and a new application never starts as one.
ASSISTANT_FIELDS = ("is_assistant",)
# The sites that may frame the application's rating cards (#717, ADR 0149):
# on an existing row, written only through update_fields, by
# apps.partners.registration.set_card_origins. A full save never writes
# it, so a stale copy cannot bring back an origin the owner removed; a new
# application may start with some.
CARD_FIELDS = ("card_origins",)
# Left out of a full save of an existing application: the review fields,
# the request, the previous secret, the assistant mark, the card origins,
# and is_sandbox, which approval sets (a stale copy must not put an approved application back in
# the sandbox: the owner's MFA rule in apps.accounts.mfa reads it). The
# admin reads it too, to know which fields a save writes (#615).
NOT_IN_FULL_SAVE = (
    *REVIEW_FIELDS,
    *LINKING_FIELDS,
    *DIRECT_FIELDS,
    *REQUEST_FIELDS,
    *SECRET_ROTATION_FIELDS,
    *ASSISTANT_FIELDS,
    *CARD_FIELDS,
    "is_sandbox",
)
# The permission to approve, reject, suspend, unsuspend, and revoke an
# application and set its Scope Set (the Moderator group holds it).
REVIEW_PERMISSION = "partners.review_partnerapplication"
_ALWAYS_INSERTED = (
    "A new partner application is always inserted: it cannot be saved "
    "with force_update or update_fields."
)
# Messages never include the submitted value (CLAUDE.md, API).
_BLANK_SECRET = "Enter a client secret."  # noqa: S105 - an error message
_HASH_SHAPED_SECRET = (
    "Choose a client secret that does not look like a stored password hash."  # noqa: S105 - an error message
)
# An unknown id, or an id of the wrong type, on a link (_LinkMessagesModel).
_CLUB_MESSAGES = {"invalid": "Choose an existing club."}
_ORGANIZER_MESSAGES = {"invalid": "Choose an existing organizer."}
_ACCOUNT_MESSAGES = {"invalid": "Choose an existing account."}
_APPLICATION_MESSAGES = {"invalid": "Choose an existing partner application."}
# The verifier never acts for its Organizer through an application it
# owns (#231, ADR 0118), as it may never be a member.
VERIFIER_APPLICATION_MESSAGE = (
    "The account that verified this organizer cannot own an application "
    "that acts for it."
)
_STARTS_UNAPPROVED = (
    "A new partner application starts unapproved: approve it "
    "through the approval service."
)
_STARTS_WITHOUT_PREVIOUS = (
    "A new partner application starts with no previous client secret: "
    "rotate its secret through the rotation service."
)


def _is_hash_shaped(value: object) -> bool:
    """True when ``identify_hasher`` recognizes ``value`` as a hash."""
    if not isinstance(value, str):
        return False
    try:
        identify_hasher(value)
    except ValueError:
        return False
    return True


class PartnerApplication(_LinkMessagesModel, AbstractApplication):
    """An OAuth client registered by a partner (CONTEXT.md, Partner).

    A new application starts unapproved, in the sandbox, and with no
    Scope Set. Its client secret is always stored hashed: a check
    constraint refuses ``hash_client_secret=False``. Only an approved
    application may have a Scope Set (a check constraint). An
    application with no owning Organizer is a platform, approved by two
    different moderators (``first_approved_*`` holds the first). A
    suspended application must be approved, and a revoked one holds no
    approval, first approval, suspension, or Log in with OPEN approval
    (check constraints). A Log in with OPEN approval, and a platform's
    pending first one, need production approval and are each whole (check
    constraints). A direct submission approval (#554) and a pending first
    one are each whole, never both set, and only on an application with
    production approval or a revoked one, since revocation keeps them
    recorded (check constraints). A trial end (#557) is set only with a
    direct submission approval (a check constraint). After a
    rotation the previous secret's hash and its expiry are both set or
    both empty (a check constraint); the previous secret matches only
    before that expiry (``previous_secret_matches``). An AI assistant
    (#942) is a public client with no Scope Set requested, first approved,
    or held, and only an assistant's first approval may name none (check
    constraints).
    """

    # Django-oauth-toolkit's owner link, the same, with a fixed message.
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="%(app_label)s_%(class)s",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        verbose_name="user",
        error_messages=_ACCOUNT_MESSAGES,
    )
    # PROTECT: an Organizer whose application exists is not deleted out
    # from under it. Null for a platform that is not an Organizer.
    organizer = models.ForeignKey(
        "clubs.Organizer",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="partner_applications",
        error_messages=_ORGANIZER_MESSAGES,
    )
    # Registration data (#29, #430). The purpose is free text that may
    # name a person, and the contact address is personal data.
    purpose = models.TextField(blank=True, max_length=1000)
    security_contact_email = models.EmailField(blank=True, max_length=254)
    # When the partner accepted the sharing rules (ADR 0064). Written by
    # registration (#430), never in the admin.
    sharing_rules_accepted_at = models.DateTimeField(
        null=True, blank=True, editable=False
    )
    # The Scope Set the partner asked for. Approval grants it or a
    # narrower one.
    requested_scope_set = models.CharField(
        max_length=32, choices=ScopeSet.choices, default=ScopeSet.NONE, blank=True
    )
    approved_at = models.DateTimeField(null=True, blank=True, editable=False)
    # PROTECT, like Organizer.verified_by: an Account that has approved is
    # deactivated, not deleted.
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        editable=False,
        error_messages=_ACCOUNT_MESSAGES,
    )
    is_sandbox = models.BooleanField(default=True)
    # The scopes it may hold while approved (#28). An approval field.
    scope_set = models.CharField(
        max_length=32,
        choices=ScopeSet.choices,
        default=ScopeSet.NONE,
        blank=True,
        editable=False,
    )
    # A platform's pending first approval, by the first of its two
    # moderators, and the Scope Set that moderator named.
    first_approved_at = models.DateTimeField(null=True, blank=True, editable=False)
    first_approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        editable=False,
        error_messages=_ACCOUNT_MESSAGES,
    )
    first_approved_scope_set = models.CharField(
        max_length=32,
        choices=ScopeSet.choices,
        default=ScopeSet.NONE,
        blank=True,
        editable=False,
    )
    # Suspension can be undone; revocation is permanent (#29).
    suspended_at = models.DateTimeField(null=True, blank=True, editable=False)
    revoked_at = models.DateTimeField(null=True, blank=True, editable=False)
    # When the owner asked for production access (#430), while the request
    # is open. Approval needs one open; approval, rejection, and revocation
    # close it.
    production_requested_at = models.DateTimeField(
        null=True, blank=True, editable=False
    )
    # The Log in with OPEN approval (#75): when, and which moderator (for a
    # platform, the second). Only on a production-approved application.
    linking_approved_at = models.DateTimeField(null=True, blank=True, editable=False)
    linking_approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        editable=False,
        error_messages=_ACCOUNT_MESSAGES,
    )
    # A platform's pending first Log in with OPEN approval, by the first of
    # its two moderators.
    linking_first_approved_at = models.DateTimeField(
        null=True, blank=True, editable=False
    )
    linking_first_approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        editable=False,
        error_messages=_ACCOUNT_MESSAGES,
    )
    # The direct submission approval (#554, ADR 0128): when, and which
    # moderator (the second of two). Only on a production-approved or a
    # revoked application: revocation keeps it recorded.
    direct_approved_at = models.DateTimeField(null=True, blank=True, editable=False)
    direct_approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        editable=False,
        error_messages=_ACCOUNT_MESSAGES,
    )
    # A pending first direct submission approval, by the first of its two
    # moderators (every application, platform or Organizer-owned).
    direct_first_approved_at = models.DateTimeField(
        null=True, blank=True, editable=False
    )
    direct_first_approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        editable=False,
        error_messages=_ACCOUNT_MESSAGES,
    )
    # When the application's trial ended (#557, ADR 0128). Empty while it is
    # in its trial, and while it has no direct submission approval.
    direct_trial_ended_at = models.DateTimeField(null=True, blank=True, editable=False)
    # The previous client secret's stored hash, kept by a rotation for an
    # overlap (#118): never raw, never shown. The database default lets
    # code from before the column insert rows.
    previous_client_secret = models.CharField(
        max_length=255, blank=True, default="", db_default="", editable=False
    )
    # When the previous secret stops working. Set exactly when the hash is.
    previous_client_secret_expires_at = models.DateTimeField(
        null=True, blank=True, editable=False
    )
    # An AI assistant (#942, ADR 0159): a public client that may hold only
    # players:read, for a player. The database default lets code from before
    # the column insert rows.
    is_assistant = models.BooleanField(default=False, db_default=False, editable=False)
    # The origins of the sites that may frame its rating cards (#717, ADR
    # 0149), space separated like redirect_uris, each as
    # apps.partners.registration.card_origin gives it. The database default
    # lets code from before the column insert rows.
    card_origins = models.TextField(
        blank=True, default="", db_default="", editable=False
    )

    class Meta(AbstractApplication.Meta):
        swappable = "OAUTH2_PROVIDER_APPLICATION_MODEL"
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(approved_at__isnull=True, approved_by__isnull=True)
                | Q(approved_at__isnull=False, approved_by__isnull=False),
                name="partners_application_approved_pair",
            ),
            models.CheckConstraint(
                condition=Q(hash_client_secret=True),
                name="partners_application_secret_hashed",
            ),
            models.CheckConstraint(
                condition=~Q(client_secret=""),
                name="partners_application_secret_not_blank",
            ),
            models.CheckConstraint(
                condition=Q(scope_set__in=ScopeSet.values),
                name="partners_application_scope_set_valid",
            ),
            models.CheckConstraint(
                condition=Q(approved_at__isnull=False) | Q(scope_set=""),
                name="partners_application_scopes_need_approval",
            ),
            models.CheckConstraint(
                condition=Q(requested_scope_set__in=ScopeSet.values),
                name="partners_application_requested_scope_set_valid",
            ),
            models.CheckConstraint(
                condition=Q(
                    first_approved_at__isnull=True,
                    first_approved_by__isnull=True,
                    first_approved_scope_set="",
                )
                | (
                    Q(
                        first_approved_at__isnull=False,
                        first_approved_by__isnull=False,
                        first_approved_scope_set__in=ScopeSet.values,
                    )
                    # Only an AI assistant's first approval names no Scope
                    # Set (#942).
                    & (~Q(first_approved_scope_set="") | Q(is_assistant=True))
                ),
                name="partners_application_first_approval_whole",
            ),
            models.CheckConstraint(
                condition=Q(is_assistant=False)
                | Q(
                    client_type="public",
                    scope_set="",
                    requested_scope_set="",
                    first_approved_scope_set="",
                ),
                name="partners_application_assistant_shape",
            ),
            models.CheckConstraint(
                condition=Q(suspended_at__isnull=True) | Q(approved_at__isnull=False),
                name="partners_application_suspension_needs_approval",
            ),
            models.CheckConstraint(
                condition=Q(revoked_at__isnull=True)
                | Q(
                    approved_at__isnull=True,
                    first_approved_at__isnull=True,
                    suspended_at__isnull=True,
                    production_requested_at__isnull=True,
                    linking_approved_at__isnull=True,
                    linking_first_approved_at__isnull=True,
                ),
                name="partners_application_revoked_is_clean",
            ),
            models.CheckConstraint(
                condition=Q(
                    linking_approved_at__isnull=True, linking_approved_by__isnull=True
                )
                | Q(
                    linking_approved_at__isnull=False,
                    linking_approved_by__isnull=False,
                ),
                name="partners_application_linking_approved_pair",
            ),
            models.CheckConstraint(
                condition=Q(
                    linking_first_approved_at__isnull=True,
                    linking_first_approved_by__isnull=True,
                )
                | Q(
                    linking_first_approved_at__isnull=False,
                    linking_first_approved_by__isnull=False,
                ),
                name="partners_application_linking_first_approved_pair",
            ),
            models.CheckConstraint(
                condition=Q(
                    linking_approved_at__isnull=True,
                    linking_first_approved_at__isnull=True,
                )
                | Q(approved_at__isnull=False),
                name="partners_application_linking_needs_approval",
            ),
            models.CheckConstraint(
                condition=Q(
                    direct_approved_at__isnull=True, direct_approved_by__isnull=True
                )
                | Q(
                    direct_approved_at__isnull=False,
                    direct_approved_by__isnull=False,
                ),
                name="partners_application_direct_approved_pair",
            ),
            models.CheckConstraint(
                condition=Q(
                    direct_first_approved_at__isnull=True,
                    direct_first_approved_by__isnull=True,
                )
                | Q(
                    direct_first_approved_at__isnull=False,
                    direct_first_approved_by__isnull=False,
                ),
                name="partners_application_direct_first_approved_pair",
            ),
            models.CheckConstraint(
                condition=Q(direct_approved_at__isnull=True)
                | Q(direct_first_approved_at__isnull=True),
                name="partners_application_direct_one_stage",
            ),
            models.CheckConstraint(
                condition=Q(
                    direct_approved_at__isnull=True,
                    direct_first_approved_at__isnull=True,
                )
                | Q(approved_at__isnull=False)
                | Q(revoked_at__isnull=False),
                name="partners_application_direct_needs_approval",
            ),
            models.CheckConstraint(
                condition=Q(direct_trial_ended_at__isnull=True)
                | Q(direct_approved_at__isnull=False),
                name="partners_application_direct_trial_needs_direct",
            ),
            models.CheckConstraint(
                condition=Q(
                    previous_client_secret="",
                    previous_client_secret_expires_at__isnull=True,
                )
                | (
                    ~Q(previous_client_secret="")
                    & Q(previous_client_secret_expires_at__isnull=False)
                ),
                name="partners_application_previous_secret_pair",
            ),
        ]
        permissions = (
            (
                "review_partnerapplication",
                "Can approve, reject, suspend, and revoke partner applications",
            ),
        )

    def __str__(self) -> str:
        # The client_id, never the name: it may name a person.
        return self.client_id

    @property
    def is_approved(self) -> bool:
        """True while it may act: approved, not suspended, not revoked,
        and, for an application still marked ``is_sandbox``, only in a
        sandbox deployment (``settings.OPEN_SANDBOX``, #74, ADR 0114).

        The approval service sets ``is_sandbox`` to False, so a production
        application is unaffected; a row still marked as a sandbox one never
        gets or uses a token outside a sandbox, even with an approval.
        Every check of whether an application may get a token or use one
        (``PartnerAuth``, the authorize and token endpoints, ``scopes_for``,
        and ``linking_scopes_for``) reads this.
        ``apps.matches.permissions`` reads the same rule from the database.
        """
        return (
            self.approved_at is not None
            and self.suspended_at is None
            and self.revoked_at is None
            and (not self.is_sandbox or settings.OPEN_SANDBOX)
        )

    @property
    def in_direct_trial(self) -> bool:
        """True while it is approved for direct submission and its trial
        has not ended (#557, ADR 0128). A suspended application keeps its
        trial state, so this says nothing about whether it may act now."""
        return (
            self.direct_approved_at is not None and self.direct_trial_ended_at is None
        )

    @property
    def card_origin_list(self) -> list[str]:
        """The stored card origins, in the owner's order."""
        return self.card_origins.split()

    def redirect_uri_registered(self, uri: str) -> bool:
        """Whether ``uri`` is, as the exact string, one of the registered
        redirect URIs, and django-oauth-toolkit allows it too. Its own
        match (``redirect_uri_allowed``) folds the scheme's and host's
        case, so Log in with OPEN (#75) checks with this instead. An AI
        assistant's must use https too (#943), as its approval required."""
        if self.is_assistant and not uri.startswith("https://"):
            return False
        return uri in self.redirect_uris.split() and bool(
            self.redirect_uri_allowed(uri)
        )

    @property
    def previous_secret_expires_at(self) -> datetime | None:
        """When the previous client secret stops working, while it still
        works; None when there is none or its overlap has ended."""
        expires = self.previous_client_secret_expires_at
        if not self.previous_client_secret or expires is None:
            return None
        return expires if expires > timezone.now() else None

    def previous_secret_matches(self, raw: str, *, now: datetime) -> bool:
        """True when ``raw`` is the previous client secret and its overlap
        has not ended at ``now``.

        Only a stored value ``identify_hasher`` recognizes is checked, and
        only with ``check_password``: never compared as plain text. A
        blank or non-text ``raw`` never matches.
        """
        if not isinstance(raw, str) or not raw:
            return False
        expires = self.previous_client_secret_expires_at
        if expires is None or expires <= now:
            return False
        stored = self.previous_client_secret
        if not _is_hash_shaped(stored):
            return False
        return check_password(raw, stored)

    @property
    def get_absolute_url(self) -> NoReturn:
        """Absent: a partner application has no page outside the admin.

        DOT's version reverses its application detail view, which OPEN
        does not mount. Raising AttributeError makes ``hasattr`` false, so
        the admin's ``r/`` shortcut answers 404, not a 500.
        """
        raise AttributeError("A partner application has no page.")

    def _has_review_value(self) -> bool:
        """True when any review field, linking field, direct field, the
        production access request, the AI assistant mark (#942), or
        ``is_sandbox`` holds something but its default. A new application
        starts in the sandbox: only a completed approval takes it out, so
        Account deletion can read ``is_sandbox`` False as "ever approved"
        (#430)."""
        return (
            not self.is_sandbox
            or self.approved_at is not None
            or self.approved_by_id is not None
            or self.scope_set != ScopeSet.NONE
            or self.first_approved_at is not None
            or self.first_approved_by_id is not None
            or self.first_approved_scope_set != ScopeSet.NONE
            or self.suspended_at is not None
            or self.revoked_at is not None
            or self.production_requested_at is not None
            or self.linking_approved_at is not None
            or self.linking_approved_by_id is not None
            or self.linking_first_approved_at is not None
            or self.linking_first_approved_by_id is not None
            or self.direct_approved_at is not None
            or self.direct_approved_by_id is not None
            or self.direct_first_approved_at is not None
            or self.direct_first_approved_by_id is not None
            or self.direct_trial_ended_at is not None
            or self.is_assistant
        )

    def _keeps_stored_secret(self) -> bool:
        """True when a save of this row leaves ``client_secret`` out.

        The stored secret is never rewritten. On an existing row a save
        that would write it (a full save, or ``update_fields`` naming it,
        as ``update_or_create`` does) skips it when it is deferred or when
        the value in memory is hash-shaped: the loaded hash, or anything
        that looks like one. A value that is not hash-shaped is a new raw
        secret and is written.
        """
        if self._state.adding:
            return False
        if "client_secret" in self.get_deferred_fields():
            return True
        return _is_hash_shaped(self.client_secret)

    def _raw_secret_error(self) -> str | None:
        """The reason a client secret about to be written is refused.

        A written secret must be raw, since ``ClientSecretField`` hashes
        it: text that is not blank (its hash would let a client in with
        no secret) and that ``identify_hasher`` does not recognize at all.
        A hash-shaped value would be stored as is, and DOT, failing to
        check it, would compare the plaintext. So a copy (``pk = None``,
        ``_state.adding = True``) needs a new raw secret too.
        """
        secret = self.client_secret
        if not isinstance(secret, str) or not secret.strip():
            return _BLANK_SECRET
        if _is_hash_shaped(secret):
            return _HASH_SHAPED_SECRET
        return None

    def clean_fields(self, exclude: Collection[str] | None = None) -> None:
        skip = set(exclude or ())
        errors: dict[str, list[ValidationError]] = {}
        if "client_secret" not in skip and not self._keeps_stored_secret():
            reason = self._raw_secret_error()
            if reason is not None:
                errors["client_secret"] = [ValidationError(reason)]
        try:
            super().clean_fields(exclude=skip | set(errors))
        except ValidationError as error:
            errors = error.update_error_dict(errors)
        if errors:
            raise ValidationError(errors)

    def clean(self) -> None:
        """Refuse an owner Account that verified an Organizer acting
        through this application (#231, ADR 0118): the staff admin path,
        since registration already needs an admin member and the verifier
        cannot be a member. On ``organizer`` for the owning Organizer, and
        on ``user`` for an Organizer that granted the application (an
        owner changed in the admin before review). Refuse a closed
        Organizer as the owner too (#889)."""
        super().clean()
        if names_closed_organizer(self):
            raise ValidationError({"organizer": CLOSED_ORGANIZER_MESSAGE})
        if self.user_id is None:
            return
        if self.organizer_id is not None:
            verified_by = (
                Organizer.objects.filter(pk=self.organizer_id)
                .values_list("verified_by_id", flat=True)
                .first()
            )
            if verified_by is not None and verified_by == self.user_id:
                raise ValidationError({"organizer": VERIFIER_APPLICATION_MESSAGE})
        if (
            self.pk is not None
            and OrganizerApplicationGrant.objects.filter(
                application_id=self.pk, organizer__verified_by_id=self.user_id
            ).exists()
        ):
            raise ValidationError({"user": VERIFIER_APPLICATION_MESSAGE})

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Save, without writing the review fields on a full save.

        A full save of an existing application writes every loaded field
        except the review fields (``REVIEW_FIELDS``: ``approved_at``,
        ``approved_by``, ``scope_set``, the first approval, suspension, and
        revocation), the Log in with OPEN approval (``LINKING_FIELDS``,
        #75), the direct submission approval (``DIRECT_FIELDS``, #554), the
        production access request (``REQUEST_FIELDS``),
        the previous client secret (``SECRET_ROTATION_FIELDS``, #118), the
        AI assistant mark (``ASSISTANT_FIELDS``, #942), the card origins (``CARD_FIELDS``, #717), and
        ``is_sandbox``, which approval sets, so an instance
        loaded before a review cannot write the old value back (a stale
        copy cannot unsuspend, un-revoke, bring back a revoked previous
        secret, or put an approved application back in the sandbox).
        Write ``is_sandbox`` on an existing row only through
        ``update_fields``.
        A new application must start unapproved, in the sandbox, and not
        an AI assistant, with no Scope Set, no review field set, no production access request
        open, and no previous client secret, so a copy of an approved,
        suspended, revoked, or rotated one is refused before any write. A new application is always inserted:
        ``force_insert`` is set even when ``asave()`` or a caller passes
        False, and a truthy ``force_update`` or any ``update_fields`` is
        refused before any write, so an instance built with an existing
        pk cannot overwrite that row.

        The stored client secret is never rewritten: a save of an existing
        row leaves it out when it is deferred or hash-shaped (see
        ``_keeps_stored_secret``), whether the save is a full one or names
        it in ``update_fields`` (``update_or_create`` always does). So a
        hash-shaped value given as a rotation is silently not written. Any
        other write of it (a new application, a new non-hash value) must
        be a raw secret, or is refused before any write (see
        ``_raw_secret_error``). ``QuerySet.update``,
        ``bulk_create``, ``bulk_update``, ``loaddata``, and raw SQL skip
        that check; the database still refuses a blank secret.

        An explicit ``update_fields`` naming a review field writes
        it with no actor check and no Audit Event, as does every raw write
        (``QuerySet.update``, ``bulk_create``, ``bulk_update``,
        ``loaddata``, raw SQL). ``update_or_create`` always names every
        field that overrides ``pre_save``, ``approved_at`` included, but
        writes the value it just loaded under ``select_for_update``, so it
        changes approval only when ``defaults`` sets it. Only the approval
        service (``apps.partners.approval``) may.

        A new application, or one moved to another Organizer, holds that
        Organizer and is refused when it is closed (#889), and raises
        ``ValueError`` when it no longer exists.
        """
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            # Read a one-pass iterator once, and hand Django the same values.
            update_fields = tuple(update_fields)
            kwargs["update_fields"] = update_fields
        if self._state.adding and (
            kwargs.get("force_update") or update_fields is not None
        ):
            # Either would UPDATE whatever row has this pk.
            raise ValueError(_ALWAYS_INSERTED)
        if self._state.adding and self._has_review_value():
            raise ValueError(_STARTS_UNAPPROVED)
        if self._state.adding and (
            self.previous_client_secret
            or self.previous_client_secret_expires_at is not None
        ):
            raise ValueError(_STARTS_WITHOUT_PREVIOUS)
        names_secret = update_fields is not None and "client_secret" in update_fields
        writes_secret = update_fields is None or names_secret
        keep_secret = writes_secret and self._keeps_stored_secret()
        if update_fields is not None and names_secret and keep_secret:
            # update_or_create names every field with its own pre_save,
            # client_secret included: the stored hash stays as it is.
            kwargs["update_fields"] = [
                name for name in update_fields if name != "client_secret"
            ]
        if writes_secret and not keep_secret:
            reason = self._raw_secret_error()
            if reason is not None:
                raise ValueError(f"The client secret is refused: {reason}")
        if self._state.adding:
            # A new instance given an existing pk would otherwise UPDATE
            # that row, approval included. It fails on the pk instead.
            # asave() always passes force_insert=False, so a falsy value is
            # replaced; a truthy one (such as a tuple of parents) is kept.
            if not kwargs.get("force_insert"):
                kwargs["force_insert"] = True
        elif update_fields is None:
            deferred = self.get_deferred_fields()
            kwargs["update_fields"] = [
                field.name
                for field in self._meta.concrete_fields
                if not field.primary_key
                and field.attname not in deferred
                and field.name not in NOT_IN_FULL_SAVE
                and not (keep_secret and field.name == "client_secret")
            ]
        with transaction.atomic():
            refuse_closed_organizer(self, kwargs.get("update_fields"))
            super().save(*args, **kwargs)


class OrganizerApplicationGrant(_LinkMessagesModel, AuditedAccessModel):
    """An Organizer's permission for one Partner Application (ADR 0021).

    ``apps.matches.permissions`` uses it: an approved application with a
    grant may submit and confirm matches for that Organizer's Events
    while the Organizer is verified, as an application the Organizer owns
    may. Change it only through ``apps.audit.access`` (the admin does),
    which records each add, change, and removal.
    """

    organizer = models.ForeignKey(
        "clubs.Organizer",
        on_delete=models.CASCADE,
        related_name="application_grants",
        error_messages=_ORGANIZER_MESSAGES,
    )
    application = models.ForeignKey(
        PartnerApplication,
        on_delete=models.CASCADE,
        related_name="organizer_grants",
        error_messages=_APPLICATION_MESSAGES,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    AUDIT_ADD = AuditAction.ORGANIZER_APPLICATION_GRANT_ADD
    AUDIT_CHANGE = AuditAction.ORGANIZER_APPLICATION_GRANT_CHANGE
    AUDIT_REMOVE = AuditAction.ORGANIZER_APPLICATION_GRANT_REMOVE
    AUDIT_RELATED = ("organizer", "application")
    # save() locks the Organizer first (the verifier rule), so the audited
    # save takes it before the grant row too.
    AUDIT_LOCK_FIRST = ("organizer",)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["organizer", "application"],
                name="partners_organizerapplicationgrant_unique_pair",
            ),
        ]

    def __str__(self) -> str:
        # Codes, never a name (CLAUDE.md, Personal data).
        return f"{self.organizer.public_code} {self.application.client_id}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Save, refusing an application the Organizer's verifier owns, and
        any grant by a closed Organizer (#889).

        The Organizer row is locked first, as ``OrganizerMember.save()``
        and the verify services lock it, so a verify or a close and this
        save run in turn and the rules hold either way (#231, ADR 0118).
        """
        with transaction.atomic():
            if self._verifier_owns_application(lock=True):
                raise ValidationError({"application": VERIFIER_APPLICATION_MESSAGE})
            if names_closed_organizer(self):
                raise ValidationError({"organizer": CLOSED_ORGANIZER_MESSAGE})
            super().save(*args, **kwargs)

    def clean(self) -> None:
        super().clean()
        if self._verifier_owns_application(lock=False):
            raise ValidationError({"application": VERIFIER_APPLICATION_MESSAGE})
        if names_closed_organizer(self):
            raise ValidationError({"organizer": CLOSED_ORGANIZER_MESSAGE})

    def _verifier_owns_application(self, *, lock: bool) -> bool:
        """True when the application's owner Account is the Organizer's
        ``verified_by``. Read from the database by ids."""
        if self.organizer_id is None or self.application_id is None:
            # Field validation reports a missing link.
            return False
        organizer_field = self._meta.get_field("organizer")
        application_field = self._meta.get_field("application")
        assert isinstance(organizer_field, models.ForeignKey)  # noqa: S101 - for mypy: the model's own foreign key
        assert isinstance(application_field, models.ForeignKey)  # noqa: S101 - for mypy: the model's own foreign key
        try:
            organizer_id = organizer_field.to_python(self.organizer_id)
            application_id = application_field.to_python(self.application_id)
        except ValidationError:
            # An id of the wrong type: field validation reports it.
            return False
        organizers = Organizer.objects.filter(pk=organizer_id)
        if lock:
            organizers = organizers.select_for_update()
        verified_by = organizers.values_list("verified_by_id", flat=True).first()
        if verified_by is None:
            return False
        return PartnerApplication.objects.filter(
            pk=application_id, user_id=verified_by
        ).exists()

    def audit_values(self) -> dict[str, Any]:
        # The Organizer's OPEN Code, never its name, and the client id,
        # never the application's name or secret.
        return {
            "organizer": self.organizer.public_code,
            "application": self.application.client_id,
        }

    def access_notice(
        self,
        change: AccessChange,
        *,
        actor: Actor,
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
    ) -> None:
        """Tell the Organizer's admins, but the actor (#232). Never the
        application's client id or name. A row moved to another Organizer
        or application reads as a removal from the stored side and an add
        on the new one."""
        from apps.clubs.models import Organizer
        from apps.clubs.notices import (
            ORGANIZER,
            NoticeKind,
            SecurityNotice,
            account_ids,
            schedule_notice,
        )

        if change == "change" and before is not None:
            old_organizer = (
                Organizer.objects.filter(public_code=before["organizer"])
                .values_list("pk", flat=True)
                .first()
            )
            if old_organizer is not None:
                schedule_notice(
                    SecurityNotice(
                        kind=NoticeKind.APPLICATION_GRANT_REMOVED,
                        scope=ORGANIZER,
                        scope_id=old_organizer,
                        code=before["organizer"],
                        exclude=account_ids(actor),
                    )
                )

        kind = (
            NoticeKind.APPLICATION_GRANT_REMOVED
            if change == "remove"
            else NoticeKind.APPLICATION_GRANT_ADDED
        )
        schedule_notice(
            SecurityNotice(
                kind=kind,
                scope=ORGANIZER,
                scope_id=self.organizer_id,
                code=self.organizer.public_code,
                exclude=account_ids(actor),
            )
        )


class ClubApplicationGrant(_LinkMessagesModel, AuditedAccessModel):
    """A Club's permission for one Partner Application to name it on direct
    matches (#556, ADR 0128).

    ``apps.matches.permissions`` uses it: an application with direct
    authority may name the Club on a match with no Event only while the
    Club grants it. The grant gives that one right: no trust, no
    confirmation, no read of the Club but its code and name (#654), and
    nothing on a match with an Event, which needs the Club Organizer Grant. An application with no
    direct authority gets nothing from it, so a suspension ends its use
    and the row stays. Change it only through ``apps.audit.access`` (the
    admin and ``apps.partners.club_grants`` do), which records each add,
    change, and removal.
    """

    club = models.ForeignKey(
        Club,
        on_delete=models.CASCADE,
        related_name="application_grants",
        error_messages=_CLUB_MESSAGES,
    )
    application = models.ForeignKey(
        PartnerApplication,
        on_delete=models.CASCADE,
        related_name="club_grants",
        error_messages=_APPLICATION_MESSAGES,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    AUDIT_ADD = AuditAction.CLUB_APPLICATION_GRANT_ADD
    AUDIT_CHANGE = AuditAction.CLUB_APPLICATION_GRANT_CHANGE
    AUDIT_REMOVE = AuditAction.CLUB_APPLICATION_GRANT_REMOVE
    AUDIT_RELATED = ("club", "application")
    # The Club before the grant row, as the self-service removal and
    # ``apps.matches.services.hold_direct_authority`` lock them.
    AUDIT_LOCK_FIRST = ("club",)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["club", "application"],
                name="partners_clubapplicationgrant_unique_pair",
            ),
        ]

    def __str__(self) -> str:
        # Codes, never a name (CLAUDE.md, Personal data).
        return f"{self.club.public_code} {self.application.client_id}"

    def audit_values(self) -> dict[str, Any]:
        # The Club's OPEN Code and the client id, never a name or secret.
        return {
            "club": self.club.public_code,
            "application": self.application.client_id,
        }

    def access_notice(
        self,
        change: AccessChange,
        *,
        actor: Actor,
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
    ) -> None:
        """Tell the Club's admins, but the actor (#232). Never the
        application's client id or name. A row moved to another Club or
        application reads as a removal from the stored side and an add on
        the new one."""
        from apps.clubs.notices import (
            CLUB,
            NoticeKind,
            SecurityNotice,
            account_ids,
            schedule_notice,
        )

        if change == "change" and before is not None:
            old_club = (
                Club.objects.filter(public_code=before["club"])
                .values_list("pk", flat=True)
                .first()
            )
            if old_club is not None:
                schedule_notice(
                    SecurityNotice(
                        kind=NoticeKind.CLUB_APPLICATION_GRANT_REMOVED,
                        scope=CLUB,
                        scope_id=old_club,
                        code=before["club"],
                        exclude=account_ids(actor),
                    )
                )
        schedule_notice(
            SecurityNotice(
                kind=(
                    NoticeKind.CLUB_APPLICATION_GRANT_REMOVED
                    if change == "remove"
                    else NoticeKind.CLUB_APPLICATION_GRANT_ADDED
                ),
                scope=CLUB,
                scope_id=self.club_id,
                code=self.club.public_code,
                exclude=account_ids(actor),
            )
        )


# The only PKCE method a link request is stored with (RFC 9700).
LINK_REQUEST_PKCE_METHOD = "S256"


class ReviewCloseRule(models.TextChoices):
    """What closed an app review (#560)."""

    MODERATOR = "moderator", "Cleared by a moderator"
    APPLICATION_REVOKED = "application_revoked", "Application revoked"
    DIRECT_APPROVAL_ENDED = "direct_approval_ended", "Direct approval ended"


class ApplicationReview(_LinkMessagesModel):
    """A Partner Application approved for direct submission that moderators
    must look at again (#560, ADR 0128): an app review.

    Only ``apps.partners.reviews`` opens one, when the flag check counts
    enough unusual submission flags on the application's direct matches.
    A moderator clears it with a reason
    (``apps.partners.approval.clear_application_review``), and the approval
    service closes it when the application is revoked or its direct approval
    ends. At most one open review per application (a partial unique
    constraint). A review changes nothing else: no application, Match,
    flag, or rating field, and no authority. The partner is never told.
    """

    # PROTECT, like OrganizerRereview.organizer: the record of the review
    # stays. The application's matches already refuse its delete.
    application = models.ForeignKey(
        PartnerApplication,
        on_delete=models.PROTECT,
        related_name="app_reviews",
        error_messages=_APPLICATION_MESSAGES,
    )
    # How many unusual submission flags the flag check counted.
    flag_count = models.PositiveIntegerField()
    opened_at = models.DateTimeField(auto_now_add=True)
    # When OPEN queued the moderators' emails about it (#977, ADR 0184).
    # Empty: not yet. Only apps.clubs.review_emails sets it.
    moderators_told_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    # What closed it; empty while open.
    close_rule = models.CharField(
        max_length=32, choices=ReviewCloseRule, blank=True, default=""
    )

    class Meta:
        default_permissions = ("view",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["application"],
                condition=Q(closed_at__isnull=True),
                name="partners_one_open_review_per_application",
                violation_error_message=(
                    "This application already has an open review."
                ),
            ),
            models.CheckConstraint(
                condition=Q(closed_at__isnull=True, close_rule="")
                | Q(closed_at__isnull=False, close_rule__in=ReviewCloseRule.values),
                name="partners_applicationreview_close_whole",
            ),
        ]

    def __str__(self) -> str:
        # The row id only: Django lists protected rows by this text.
        return f"Application review {self.pk}"

    @property
    def is_open(self) -> bool:
        return self.closed_at is None


class LinkRequest(models.Model):
    """A pending Log in with OPEN request (#75), between the authorize
    step and the player's approval or denial on the PWA's consent page,
    or its approval at the authorize step for a remembered Link Consent
    (#76).

    ``/oauth/authorize/`` stores one for a signed-in Account after it
    checked the client, the exact redirect URI, the S256 PKCE challenge,
    and the scopes; the consent API (``apps.partners.
    linking_api``) reads it, and approval (either kind) or denial deletes
    it, as does the player removing the app (``apps.partners.linked_apps``,
    #77). The opaque handle the PWA carries is never stored:
    ``handle_hash`` is its SHA-256. Each row lives ``OAUTH_LINK_REQUEST_SECONDS``; an Account
    keeps at most ``apps.partners.linking.MAX_LINK_REQUESTS_PER_ACCOUNT``.
    Create and read rows only through ``apps.partners.linking``. No admin.
    """

    handle_hash = models.CharField(max_length=64, unique=True, editable=False)
    account = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="+",
        editable=False,
    )
    application = models.ForeignKey(
        settings.OAUTH2_PROVIDER_APPLICATION_MODEL,
        on_delete=models.CASCADE,
        related_name="+",
        editable=False,
    )
    redirect_uri = models.TextField(editable=False)
    # Space separated, as django-oauth-toolkit stores a grant's scopes.
    scope = models.TextField(editable=False)
    # The resource the code is for (RFC 8707, #943): an AI assistant's
    # always names OPEN's MCP server. Empty for a platform.
    resource = models.TextField(blank=True, default="", db_default="", editable=False)
    state = models.CharField(max_length=500, blank=True, editable=False)
    code_challenge = models.CharField(max_length=128, editable=False)
    code_challenge_method = models.CharField(
        max_length=10, default=LINK_REQUEST_PKCE_METHOD, editable=False
    )
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    expires_at = models.DateTimeField(db_index=True, editable=False)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(code_challenge_method=LINK_REQUEST_PKCE_METHOD),
                name="partners_linkrequest_s256_only",
            ),
        ]

    def __str__(self) -> str:
        return f"Link request {self.pk}"


class LinkConsent(models.Model):
    """A player's remembered consent to one Partner Application (#76, ADR
    0116): the scopes the Account allowed it on the consent page.

    Approving a Link Request on the consent page writes it, in the same
    transaction as the code and the ``oauth_link.authorize`` Audit Event,
    and only when a code was issued. ``scope`` is the sorted,
    space-separated union of the scopes allowed since the application's
    current linking approval; a consent given after a new linking approval
    replaces an older one (and resets ``first_granted_at``). It covers an
    authorize request only while ``granted_at`` is after the application's
    ``linking_approved_at`` and every requested scope is in ``scope``; then
    the authorize step issues the code with no consent page, after the
    same Account and Player checks, with the application row held ``FOR
    SHARE``. An AI assistant's never does (#943): it asks every time, and
    its row is only for the linked apps list and the data export, holds only
    the last time the player allowed it, and is deleted 90 days after that
    (#944). A consent page whose request was made at or before the
    current linking approval writes none. Denying never changes it. Suspension, revocation, and
    withdrawal of the linking approval delete the application's consents
    (``apps.partners.approval.delete_link_consents``); Account deletion
    and deleting the application delete them too, and so does the player
    removing the app (``apps.partners.linked_apps.revoke_linked_app``, #77,
    ADR 0117). Write rows only through ``apps.partners.linking`` and
    ``delete_link_consents``; besides them, only Account deletion, the
    linked apps service, and the data export read or delete rows, and the
    weekly total of linked apps on the staff Operations pages counts the
    platforms' ones (``apps.operations.collectors``, #815). No admin.
    """

    account = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="+",
        editable=False,
    )
    application = models.ForeignKey(
        settings.OAUTH2_PROVIDER_APPLICATION_MODEL,
        on_delete=models.CASCADE,
        related_name="+",
        editable=False,
    )
    # Sorted and space separated (django-oauth-toolkit also separates scopes
    # with spaces).
    scope = models.TextField(editable=False)
    first_granted_at = models.DateTimeField(editable=False)
    granted_at = models.DateTimeField(editable=False)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["account", "application"],
                name="partners_linkconsent_one_per_application",
            ),
        ]

    def __str__(self) -> str:
        return f"Link consent {self.pk}"


class AssistantConnection(models.Model):
    """When a player allowed one sign-in of an AI assistant (#944, ADR
    0191), so that its tokens end 90 days later.

    ``token_family`` is the value django-oauth-toolkit puts on every refresh
    token of the sign-in. The row names no Account and no application, and
    gives no access by itself: once the tokens are gone it does nothing.
    The daily token sweep deletes it when the connection ends. Write rows
    only through ``apps.partners.assistant_connections``. No admin.
    """

    token_family = models.UUIDField(unique=True, editable=False)
    allowed_at = models.DateTimeField(db_index=True, editable=False)

    def __str__(self) -> str:
        return f"Assistant connection {self.pk}"


# The longest an API token from the exchange may live (#945, ADR 0189).
# Fixed: no setting changes it, and the database refuses a longer row.
API_TOKEN_SECONDS: Final = 60


class McpServerSecret(models.Model):
    """A secret OPEN's own MCP server proves itself with at the token
    exchange (#945, ADR 0159, ADR 0189).

    Only its SHA-256 is stored: it is 256 random bits that nobody chose. At
    most one is current (``ends_at`` is null). A rotation gives the one
    before a time to end, and a revocation ends each at once. A row that
    ended works nowhere, and neither does an API token made with it. Create
    and change rows only through ``apps.partners.token_exchange``. No admin.
    """

    secret_hash = models.CharField(max_length=64, unique=True, editable=False)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    ends_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["ends_at"],
                condition=Q(ends_at__isnull=True),
                # Without this, Postgres lets any number of rows be null.
                nulls_distinct=False,
                name="partners_mcpserversecret_one_current",
            ),
        ]

    def __str__(self) -> str:
        return f"MCP server secret {self.pk}"


class AssistantApiToken(models.Model):
    """A token that OPEN's MCP server got for one player's token (#945, ADR
    0159, ADR 0189). It lives ``API_TOKEN_SECONDS`` at most.

    Its own table, and not django-oauth-toolkit's ``AccessToken``, so nothing
    that takes a player's token can take one of these. Only its SHA-256 is
    stored. Who it is for comes from ``player_token`` alone.

    ``player_token`` has no constraint in the database: a removal that read
    the token's rows here just before an exchange committed one would
    otherwise fail. The row it leaves is dead, because
    ``apps.partners.token_exchange.find_api_token``, the only way to read a
    row, joins the player's token. The daily token cleanup deletes it. No
    admin.
    """

    token_hash = models.CharField(max_length=64, unique=True, editable=False)
    player_token = models.ForeignKey(
        settings.OAUTH2_PROVIDER_ACCESS_TOKEN_MODEL,
        on_delete=models.CASCADE,
        db_constraint=False,
        related_name="+",
        editable=False,
    )
    server_secret = models.ForeignKey(
        McpServerSecret,
        on_delete=models.PROTECT,
        related_name="+",
        editable=False,
    )
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    expires_at = models.DateTimeField(db_index=True, editable=False)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(
                    expires_at__lte=F("created_at")
                    + timedelta(seconds=API_TOKEN_SECONDS)
                ),
                name="partners_assistantapitoken_60_seconds",
            ),
        ]

    def __str__(self) -> str:
        return f"Assistant API token {self.pk}"
