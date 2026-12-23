"""The first embed routes, mounted at ``/embed/v1/`` (issues #96 and #121, ADR
0140). The card shows no rating to anyone since ADR 0149."""

from django.urls import path

from apps.embed.views import card_script, rating_card

urlpatterns = [
    path("card.js", card_script, name="rating_card_script"),
    path("players/<str:code>/card", rating_card, name="rating_card"),
]
