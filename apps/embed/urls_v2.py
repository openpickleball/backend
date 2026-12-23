"""The embed routes mounted at ``/embed/v2/`` (issue #717, ADR 0149)."""

from django.urls import path

from apps.embed.views import linked_rating_card

urlpatterns = [
    path("cards/<str:token>", linked_rating_card, name="linked_rating_card"),
]
