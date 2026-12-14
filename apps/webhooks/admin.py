"""The delivery log: each try to send a webhook event, read-only (#87,
ADR 0137).

For a moderator who helps a partner whose events do not arrive. It shows
the event's ID, type, and status, the endpoint's OPEN Code, the
application's ``client_id``, and what came back. It never loads or shows a
URL, a secret, a body, a player, a match, or an application's name:
``get_queryset`` names every column it reads, and the filters read OPEN
Codes and ``client_id``s as plain values.

Viewing needs ``webhooks.view_webhookdelivery``, which the Moderator group
holds. Nobody adds, changes, or deletes a try here, superusers included.
Endpoints and events have no admin page.
"""

from collections.abc import Iterable
from typing import Any
from uuid import UUID

from django.contrib import admin
from django.db.models import Q, QuerySet
from django.http import HttpRequest
from django.utils import timezone

from apps.partners.models import PartnerApplication
from apps.public_ids.codes import CodeType, normalize
from apps.webhooks.models import WebhookDelivery, WebhookEndpoint, WebhookEventStatus

# The check before sending deleted the event, and the try stayed.
_DROPPED = "dropped"
_SUCCESS = Q(status_code__gte=200, status_code__lt=300)


class _ValueFilter(admin.SimpleListFilter):
    """A filter whose unknown value finds nothing."""

    def queryset(
        self, request: HttpRequest, queryset: QuerySet[WebhookDelivery]
    ) -> QuerySet[WebhookDelivery]:
        value = self.value()
        if value is None:
            return queryset
        if value not in {str(choice) for choice, _ in self.lookup_choices}:
            return queryset.none()
        return self.matching(queryset, value)

    def matching(
        self, queryset: QuerySet[WebhookDelivery], value: str
    ) -> QuerySet[WebhookDelivery]:
        raise NotImplementedError


def _as_choices(values: Iterable[str]) -> list[tuple[str, str]]:
    return [(value, value) for value in values]


class ApplicationFilter(_ValueFilter):
    """The Partner Applications that have an endpoint, by ``client_id``."""

    title = "application"
    parameter_name = "application"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return _as_choices(
            PartnerApplication.objects.filter(webhook_endpoints__isnull=False)
            .order_by("client_id")
            .values_list("client_id", flat=True)
            .distinct()
        )

    def matching(
        self, queryset: QuerySet[WebhookDelivery], value: str
    ) -> QuerySet[WebhookDelivery]:
        return queryset.filter(endpoint__application__client_id=value)


class EndpointFilter(_ValueFilter):
    """The endpoints, by OPEN Code."""

    title = "endpoint"
    parameter_name = "endpoint"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return _as_choices(
            WebhookEndpoint.objects.order_by("public_code").values_list(
                "public_code", flat=True
            )
        )

    def matching(
        self, queryset: QuerySet[WebhookDelivery], value: str
    ) -> QuerySet[WebhookDelivery]:
        return queryset.filter(endpoint__public_code=value)


class EventStatusFilter(_ValueFilter):
    """Where the event stands now, or that it was dropped."""

    title = "event status"
    parameter_name = "status"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return [
            *((status.value, str(status.label)) for status in WebhookEventStatus),
            (_DROPPED, "Dropped"),
        ]

    def matching(
        self, queryset: QuerySet[WebhookDelivery], value: str
    ) -> QuerySet[WebhookDelivery]:
        if value == _DROPPED:
            return queryset.filter(webhook_event__isnull=True)
        return queryset.filter(webhook_event__status=value)


class ResultFilter(_ValueFilter):
    """What came back from the try."""

    title = "result"
    parameter_name = "result"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return [
            ("success", "2xx"),
            ("answer", "Another answer"),
            ("no_answer", "No answer"),
            ("none", "No result yet"),
        ]

    def matching(
        self, queryset: QuerySet[WebhookDelivery], value: str
    ) -> QuerySet[WebhookDelivery]:
        match value:
            case "success":
                return queryset.filter(_SUCCESS)
            case "answer":
                return queryset.filter(~_SUCCESS, status_code__isnull=False)
            case "no_answer":
                return queryset.filter(status_code__isnull=True).exclude(error="")
            case _:
                return queryset.filter(status_code__isnull=True, error="")


@admin.register(WebhookDelivery)
class WebhookDeliveryAdmin(admin.ModelAdmin[WebhookDelivery]):
    """See the module docstring."""

    list_display = (
        "started_at",
        "event_id",
        "attempt",
        "event_type",
        "endpoint_code",
        "client_id",
        "event_status",
        "status_code",
        "error",
        "duration_ms",
    )
    list_filter = (
        EventStatusFilter,
        ResultFilter,
        "event_type",
        ApplicationFilter,
        EndpointFilter,
    )
    # A count per choice would be one column for each endpoint.
    show_facets = admin.ShowFacets.NEVER
    # Shows the box. ``get_search_results`` does the search.
    search_fields = ("event_id", "endpoint__public_code")
    search_help_text = "An event ID or an endpoint's OPEN Code, in full."
    # In the order the tries started.
    ordering = ("-pk",)
    # No actions at all, so the bulk "delete selected" action is gone.
    actions = None
    fields = (
        "event_id",
        "event_type",
        "event_status",
        "endpoint_code",
        "client_id",
        "endpoint_state",
        "attempt",
        "started_at",
        "duration_ms",
        "status_code",
        "error",
    )
    readonly_fields = fields

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(
        self, request: HttpRequest, obj: WebhookDelivery | None = None
    ) -> bool:
        return False

    def has_delete_permission(
        self, request: HttpRequest, obj: WebhookDelivery | None = None
    ) -> bool:
        return False

    def get_queryset(self, request: HttpRequest) -> QuerySet[WebhookDelivery]:
        """Every column the pages read, and no other. A new one needs its
        name here, or each row loads it with a query of its own."""
        return (
            super()
            .get_queryset(request)
            .select_related("webhook_event", "endpoint__application")
            .only(
                "event_id",
                "event_type",
                "attempt",
                "started_at",
                "duration_ms",
                "status_code",
                "error",
                "webhook_event__status",
                "endpoint__public_code",
                "endpoint__disabled_at",
                "endpoint__disabled_by_open",
                "endpoint__resting_until",
                "endpoint__application__client_id",
            )
        )

    def get_search_results(
        self,
        request: HttpRequest,
        queryset: QuerySet[WebhookDelivery],
        search_term: str,
    ) -> tuple[QuerySet[WebhookDelivery], bool]:
        """An event ID or an endpoint's OPEN Code, matched as a whole.
        Anything else finds nothing."""
        term = search_term.strip()
        if not term:
            return queryset, False
        code = normalize(term, CodeType.WEBHOOK_ENDPOINT)
        if code is not None:
            return queryset.filter(endpoint__public_code=code), False
        try:
            event_id = UUID(term)
        except ValueError:
            return queryset.none(), False
        return queryset.filter(event_id=event_id), False

    @admin.display(description="endpoint")
    def endpoint_code(self, obj: WebhookDelivery) -> str:
        return obj.endpoint.public_code

    @admin.display(description="application")
    def client_id(self, obj: WebhookDelivery) -> str:
        return obj.endpoint.application.client_id

    @admin.display(description="event status")
    def event_status(self, obj: WebhookDelivery) -> str:
        """Where the event stands now, not at this try."""
        if obj.webhook_event is None:
            return "Dropped"
        return WebhookEventStatus(obj.webhook_event.status).label

    @admin.display(description="endpoint now")
    def endpoint_state(self, obj: WebhookDelivery) -> str:
        endpoint = obj.endpoint
        if endpoint.is_off_by_open:
            return "Turned off by OPEN"
        if not endpoint.is_active:
            return "Off"
        resting_until = endpoint.resting_until
        if resting_until is not None and resting_until > timezone.now():
            return "Resting"
        return "On"
