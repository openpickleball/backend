"""The Player admin: read-only, with an audited reveal (issue #115, ADR 0046)
and an under-13 removal (issue #190, ADR 0059).

Staff with ``players.view_player`` see a Player's OPEN Code, display
name, and city and region. The first and last name, birth year and
month, and gender division show only as "Hidden": they are never listed, searched,
filtered, or sorted on. The Account (shown as its email) shows only to
an Account with ``players.view_personal_data``, and "Hidden" to anyone
else, moderators included (ADR 0059). An Account that also has
``players.view_personal_data`` (no role holds it by default; the
Moderator group holds ``players.view_player`` but not this) sees a
"Reveal personal data" button. Its POST records one
``player.personal_data_view`` Audit Event, naming the fields and never a
value, and shows the values in that response only. A POST is an admin
write, so it needs a recent MFA step (ADR 0045). Every query-string
lookup on the list is refused. Nobody adds
or edits a Player here, and nobody deletes one except through the
under-13 removal below: Players change only through
``apps.players.services`` and ``apps.players.underage``.

Only an Account with both ``players.remove_underage_player`` and
``players.view_player`` sees a "Remove personal data (under 13)" button
(#190, ADR 0059); the Moderator group holds both.
It leads to a confirmation page naming only the OPEN Code, whose POST
runs ``apps.players.underage.remove_underage_player``. That service
records the one Audit Event; this view records none.
"""

from typing import Any

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.helpers import ActionForm
from django.contrib.admin.utils import unquote
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import QuerySet
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseNotAllowed,
    HttpResponseRedirect,
)
from django.template.response import TemplateResponse
from django.urls import URLPattern, path, reverse
from django.utils.html import format_html

from apps.accounts.deletion import AccountAlreadyDeleted
from apps.audit.admin_actions import action_reason, reason_problem
from apps.audit.admin_audit import audited_by_service
from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.players import pictures
from apps.players.models import PictureReport, Player
from apps.players.picture_reports import close_report
from apps.players.pictures import REMOVE_PERMISSION as REMOVE_PICTURE_PERMISSION
from apps.players.underage import (
    REMOVE_UNDERAGE_PERMISSION,
    UnderageRemovalRefused,
    remove_underage_player,
)

VIEW_PERSONAL_DATA_PERMISSION = "players.view_personal_data"
HIDDEN = "Hidden"
# The fields a reveal shows, as the Audit Event names them. Events recorded
# before ADR 0119 name ``legal_name`` instead of the first and last name;
# the audit log is append-only, so they keep it.
REVEALED_FIELDS = (
    "birth_month",
    "birth_year",
    "first_name",
    "gender_division",
    "last_name",
)
# The encrypted fields the list and detail pages never load: the reveal
# reads them on access.
_DEFERRED_ENCRYPTED_FIELDS = (
    "birth_month",
    "birth_year",
    "gender_division",
    "first_name",
    "last_name",
)


@admin.register(Player)
class PlayerAdmin(admin.ModelAdmin[Player]):
    """Read-only Players, except the under-13 removal (ADR 0059).

    Personal data only through the audited reveal.
    """

    list_display = ("public_code", "display_name")
    search_fields = ("public_code",)
    ordering = ("pk",)
    fields = (
        "public_code",
        "display_name",
        "account",
        "city",
        "region",
        "hidden_first_name",
        "hidden_last_name",
        "hidden_birth_year",
        "hidden_birth_month",
        "hidden_gender_division",
        "has_picture",
        "picture_upload_blocked",
        # So support can see why a player gets no recorded match email, or
        # no rating change email.
        "recorded_match_emails",
        "rating_change_emails",
    )
    readonly_fields = fields

    def get_queryset(self, request: HttpRequest) -> QuerySet[Player]:
        # Never load the encrypted fields for the list or the detail page,
        # which show none of them: a row no configured key decrypts must
        # not break the page. The reveal reads them on access.
        return super().get_queryset(request).defer(*_DEFERRED_ENCRYPTED_FIELDS)

    def _shown_fields(self, request: HttpRequest) -> tuple[str, ...]:
        # The Account renders as its email (User.__str__): only an Account
        # that may reveal personal data sees it (ADR 0059).
        if request.user.has_perm(VIEW_PERSONAL_DATA_PERMISSION):
            return tuple(self.fields)
        return tuple(
            "hidden_account" if name == "account" else name for name in self.fields
        )

    def get_fields(self, request: HttpRequest, obj: Any = None) -> Any:
        return self._shown_fields(request)

    def get_readonly_fields(self, request: HttpRequest, obj: Any = None) -> Any:
        return self._shown_fields(request)

    def lookup_allowed(self, lookup: str, value: str, request: HttpRequest) -> bool:
        """Refuse every query-string lookup (Django answers 400).

        The list has no filters and searches the OPEN Code only, so a
        lookup on a name, a place, or an encrypted field (``isnull``) never
        lists Players.
        """
        return False

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    @admin.display(boolean=True, description="Has a profile picture")
    def has_picture(self, player: Player) -> bool:
        # Never the picture itself, its key, or its URL: a moderator sees
        # a reported picture only in its Picture Report (ADR 0107).
        return bool(player.picture_key)

    @admin.display(description="Account")
    def hidden_account(self, player: Player) -> str:
        return HIDDEN

    @admin.display(description="First name")
    def hidden_first_name(self, player: Player) -> str:
        return HIDDEN

    @admin.display(description="Last name")
    def hidden_last_name(self, player: Player) -> str:
        return HIDDEN

    @admin.display(description="Birth year")
    def hidden_birth_year(self, player: Player) -> str:
        return HIDDEN

    @admin.display(description="Birth month")
    def hidden_birth_month(self, player: Player) -> str:
        return HIDDEN

    @admin.display(description="Gender division")
    def hidden_gender_division(self, player: Player) -> str:
        return HIDDEN

    def may_reveal(self, request: HttpRequest, player: Player | None = None) -> bool:
        return self.has_view_permission(request, player) and request.user.has_perm(
            VIEW_PERSONAL_DATA_PERMISSION
        )

    def change_view(
        self,
        request: HttpRequest,
        object_id: str,
        form_url: str = "",
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        context = {
            **(extra_context or {}),
            "may_reveal": self.may_reveal(request),
            "may_remove": self.may_remove(request),
        }
        return super().change_view(request, object_id, form_url, context)

    def may_remove(self, request: HttpRequest, player: Player | None = None) -> bool:
        return self.has_view_permission(request, player) and request.user.has_perm(
            REMOVE_UNDERAGE_PERMISSION
        )

    def get_urls(self) -> list[URLPattern]:
        name = f"{self.opts.app_label}_{self.opts.model_name}"
        reveal = path(
            "<path:object_id>/personal-data/",
            self.admin_site.admin_view(self.personal_data_view),
            name=f"{name}_personal_data",
        )
        remove = path(
            "<path:object_id>/remove-under-13/",
            self.admin_site.admin_view(self.remove_underage_view),
            name=f"{name}_remove_underage",
        )
        return [reveal, remove, *super().get_urls()]

    def remove_underage_view(
        self, request: HttpRequest, object_id: str
    ) -> HttpResponse:
        """GET confirms; POST removes the Player's personal data (ADR 0059).

        The service checks the permission again on the stored Account and
        records the one Audit Event. Every message names the OPEN Code only.
        """
        if request.method not in ("GET", "POST"):
            return HttpResponseNotAllowed(["GET", "POST"])
        if not self.may_remove(request):
            raise PermissionDenied
        player = self.get_object(request, unquote(object_id))
        if player is None:
            raise Http404
        if not self.may_remove(request, player):
            raise PermissionDenied
        change_url = reverse(
            f"admin:{self.opts.app_label}_{self.opts.model_name}_change",
            args=[player.pk],
            current_app=self.admin_site.name,
        )
        changelist_url = reverse(
            f"admin:{self.opts.app_label}_{self.opts.model_name}_changelist",
            current_app=self.admin_site.name,
        )
        if request.method == "GET":
            context = {
                **self.admin_site.each_context(request),
                "title": "Remove personal data (under 13)",
                "subtitle": player.public_code,
                "opts": self.opts,
                "original": player,
            }
            return TemplateResponse(
                request, "admin/players/player/remove_underage.html", context
            )
        code = player.public_code
        try:
            result = remove_underage_player(player, moderator=request.user)
        except (UnderageRemovalRefused, AccountAlreadyDeleted):
            self.message_user(
                request,
                f"The personal data of player {code} was not removed: "
                "this removal is not allowed or was already done.",
                messages.ERROR,
            )
            # Another removal may have deleted the Player meanwhile.
            if not Player.objects.filter(pk=player.pk).exists():
                return HttpResponseRedirect(changelist_url)
            return HttpResponseRedirect(change_url)
        self.message_user(
            request,
            f"The personal data of player {code} was removed.",
            messages.SUCCESS,
        )
        if result.player_kept:
            return HttpResponseRedirect(change_url)
        return HttpResponseRedirect(changelist_url)

    def personal_data_view(self, request: HttpRequest, object_id: str) -> HttpResponse:
        """Record one Audit Event, then show the five values in this response."""
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        if not self.may_reveal(request):
            raise PermissionDenied
        player = self.get_object(request, unquote(object_id))
        if player is None:
            raise Http404
        if not self.may_reveal(request, player):
            raise PermissionDenied
        with transaction.atomic():
            record_event(
                action=AuditAction.PLAYER_PERSONAL_DATA_VIEW,
                actor=request.user,
                target=player,
                after={"fields": list(REVEALED_FIELDS)},
            )
        context = {
            **self.admin_site.each_context(request),
            "title": "Personal data",
            "subtitle": player.public_code,
            "opts": self.opts,
            "original": player,
            "values": [
                ("First name", player.first_name),
                ("Last name", player.last_name),
                ("Birth year", player.birth_year),
                ("Birth month", player.birth_month),
                ("Gender division", player.get_gender_division_display()),
            ],
        }
        return TemplateResponse(
            request, "admin/players/player/personal_data.html", context
        )


class OpenPictureReportFilter(admin.SimpleListFilter):
    """Open (not closed) or closed Picture Reports."""

    title = "open"
    parameter_name = "open"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return [("yes", "Open"), ("no", "Closed")]

    def queryset(
        self, request: HttpRequest, queryset: QuerySet[PictureReport]
    ) -> QuerySet[PictureReport]:
        if self.value() == "yes":
            return queryset.filter(closed_at__isnull=True)
        if self.value() == "no":
            return queryset.filter(closed_at__isnull=False)
        return queryset


class PictureReportActionForm(ActionForm):
    """Django's action form, plus the reason a close needs."""

    reason = forms.CharField(
        required=False,
        label="Reason (to close without removal):",
        widget=forms.TextInput(attrs={"size": 40}),
    )


BLANK_CLOSE_REASON = "Give a reason to close reports."


@admin.register(PictureReport)
class PictureReportAdmin(admin.ModelAdmin[PictureReport]):
    """Reports of profile pictures to moderators (#169, ADR 0107).

    Read-only, with three actions for an Account with
    ``players.remove_picture`` (the Moderator group): remove the reported
    pictures, remove them and block further uploads, and close reports
    without a removal (with a reason). Each runs a service in
    ``apps.players.pictures`` or ``apps.players.picture_reports``, which
    records the Audit Events. The change page shows the reported picture
    only while the report is open and names the player's current picture.
    The reporter shows only as their Player's OPEN Code, never the
    Account's email; reports on the viewer's own Player are left out, and
    no lookup on the reporter is allowed.
    """

    list_display = ("player_code", "reason", "created_at", "is_open")
    list_filter = (OpenPictureReportFilter, "reason")
    list_select_related = ("player",)
    search_fields = ("player__public_code",)
    ordering = ("-created_at", "-pk")
    actions = ("remove_selected", "remove_and_block_selected", "close_selected")
    action_form = PictureReportActionForm
    fields = (
        "player_code",
        "reporter_player",
        "reason",
        "created_at",
        "closed_at",
        "reported_picture",
    )
    readonly_fields = fields

    def get_queryset(self, request: HttpRequest) -> QuerySet[PictureReport]:
        # Nobody reviews reports on their own picture.
        return super().get_queryset(request).exclude(player__account_id=request.user.pk)

    def lookup_allowed(self, lookup: str, value: str, request: HttpRequest) -> bool:
        if lookup.startswith("reporter"):
            return False
        return super().lookup_allowed(lookup, value, request)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(
        self, request: HttpRequest, obj: PictureReport | None = None
    ) -> bool:
        return False

    def has_delete_permission(
        self, request: HttpRequest, obj: PictureReport | None = None
    ) -> bool:
        return False

    def has_remove_permission(self, request: HttpRequest) -> bool:
        """Django shows an action marked ``permissions=["remove"]`` only
        when this is True."""
        return request.user.has_perm(REMOVE_PICTURE_PERMISSION)

    @admin.display(description="Player", ordering="player__public_code")
    def player_code(self, report: PictureReport) -> str:
        return report.player.public_code

    @admin.display(boolean=True, description="Open")
    def is_open(self, report: PictureReport) -> bool:
        return report.is_open

    @admin.display(description="Reporter's player")
    def reporter_player(self, report: PictureReport) -> str:
        """The reporter's Player's OPEN Code, never the Account's email."""
        code = (
            Player.objects.filter(account_id=report.reporter_id)
            .values_list("public_code", flat=True)
            .first()
        )
        return code or "-"

    @admin.display(description="Reported picture")
    def reported_picture(self, report: PictureReport) -> str:
        if not _shows_picture(report):
            return "Not shown: the report is closed or there is no picture."
        url = reverse(
            "admin:players_picturereport_picture",
            args=[report.pk],
            current_app=self.admin_site.name,
        )
        return format_html(
            '<img src="{}" width="256" height="256" alt="Reported picture">', url
        )

    def get_urls(self) -> list[URLPattern]:
        picture = path(
            "<path:object_id>/picture/",
            self.admin_site.admin_view(self.picture_view),
            name="players_picturereport_picture",
        )
        return [picture, *super().get_urls()]

    def picture_view(self, request: HttpRequest, object_id: str) -> HttpResponse:
        """The 512 pixel picture an open report names, to a moderator."""
        if request.method != "GET":
            return HttpResponseNotAllowed(["GET"])
        if not self.has_remove_permission(request):
            raise PermissionDenied
        report = self.get_object(request, unquote(object_id))
        if report is None or not _shows_picture(report):
            raise Http404
        try:
            data = pictures.read_object(report.player.picture_key, pictures.SIZES[1])
        except FileNotFoundError:
            raise Http404 from None
        except pictures.PictureStorageError:
            return HttpResponse(
                pictures.STORAGE_FAILED_MESSAGE,
                status=503,
                content_type="text/plain; charset=utf-8",
            )
        response = HttpResponse(data, content_type=pictures.CONTENT_TYPE)
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response

    def _remove(
        self, request: HttpRequest, queryset: QuerySet[PictureReport], *, block: bool
    ) -> None:
        count = 0
        blocked_only = 0
        # Only an open report removes a picture.
        closed = queryset.filter(closed_at__isnull=False).count()
        if closed:
            self.message_user(
                request,
                f"{closed} closed report(s) skipped: a closed report removes nothing.",
                level=messages.WARNING,
            )
        open_reports = queryset.filter(closed_at__isnull=True)
        for report in open_reports.select_related("player").order_by("pk"):
            label = f"Report on {report.player.public_code}"
            try:
                if pictures.moderator_remove_picture(
                    report=report, moderator=request.user, block_uploads=block
                ):
                    count += 1
                else:
                    blocked_only += 1
            except pictures.NotAllowedToRemove:
                self.message_user(
                    request,
                    f"{label}: the picture was not removed: you may not remove it.",
                    level=messages.WARNING,
                )
            except pictures.ReportClosed:
                self.message_user(
                    request,
                    f"{label}: the picture was not removed: the report was "
                    "closed meanwhile.",
                    level=messages.WARNING,
                )
            except PictureReport.DoesNotExist:
                self.message_user(
                    request,
                    f"{label}: the picture was not removed: the report no "
                    "longer exists.",
                    level=messages.WARNING,
                )
            except pictures.PictureChanged:
                self.message_user(
                    request,
                    f"{label}: the picture was not removed: the player has no "
                    "picture now. Remove and block, or close the report.",
                    level=messages.WARNING,
                )
        if count:
            self.message_user(request, f"{count} picture(s) removed.")
        if blocked_only:
            self.message_user(
                request,
                f"{blocked_only} player(s) with no picture now: uploads blocked "
                "and reports closed.",
            )

    @audited_by_service
    @admin.action(permissions=["remove"], description="Remove the reported pictures")
    def remove_selected(
        self, request: HttpRequest, queryset: QuerySet[PictureReport]
    ) -> None:
        self._remove(request, queryset, block=False)

    @audited_by_service
    @admin.action(
        permissions=["remove"],
        description="Remove the reported pictures and block further uploads",
    )
    def remove_and_block_selected(
        self, request: HttpRequest, queryset: QuerySet[PictureReport]
    ) -> None:
        self._remove(request, queryset, block=True)

    @audited_by_service
    @admin.action(
        permissions=["remove"], description="Close selected reports without removal"
    )
    def close_selected(
        self, request: HttpRequest, queryset: QuerySet[PictureReport]
    ) -> None:
        reason = action_reason(request)
        problem = reason_problem(reason, BLANK_CLOSE_REASON)
        if problem is not None:
            self.message_user(request, problem, level=messages.WARNING)
            return
        count = 0
        for report in queryset.select_related("player").order_by("pk"):
            try:
                if close_report(report, actor=request.user, reason=reason):
                    count += 1
            except pictures.NotAllowedToRemove:
                self.message_user(
                    request,
                    f"Report on {report.player.public_code} was not closed: "
                    "you may not close it.",
                    level=messages.WARNING,
                )
            except PictureReport.DoesNotExist:
                continue
        if count:
            self.message_user(request, f"{count} report(s) closed.")


def _shows_picture(report: PictureReport) -> bool:
    """Whether a moderator may see the player's picture from ``report``.

    While the report is open the current picture shows, whatever its
    version, so a replace never hides it from review (ADR 0107).
    """
    return report.is_open and bool(report.player.picture_key)
