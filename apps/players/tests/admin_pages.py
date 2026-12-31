"""Look for a number in an admin page without meeting a row id by chance.

The admin's links hold row ids (``/players/player/1937/change/``), and a row
id can equal a made-up value a test looks for, such as a birth year.
"""

import re

from django.urls import reverse


def without_row_ids(page: str) -> str:
    """The page with the row id taken out of each link to an admin record.

    Only the id goes: ``href="<admin>/<app>/<model>/<id>/..."``, or the same
    in a form's ``action``. A number anywhere else stays, the rest of the
    link and its query string included.
    """
    admin = re.escape(reverse("admin:index"))
    return re.sub(rf'(\b(?:href|action)="{admin}\w+/\w+/)\d+(?=/)', r"\1", page)
