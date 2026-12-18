"""The embed routes, mounted at ``/embed/v1/`` (issue #96, ADR 0140)."""

from django.urls import path

from apps.embed.views import rating_card

urlpatterns = [
    path("players/<str:code>/card", rating_card, name="rating_card"),
]
