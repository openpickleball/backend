"""The picture storage with DEBUG off and no bucket (#169, ADR 0107).

The app starts without a bucket (ADR 0174), and this storage refuses every
call with the fixed ``PictureStorageError``: an upload answers 503 and keeps
nothing. There may have been a bucket before, with objects in it and
``PictureDeletion`` rows still waiting. Local files would let each deletion
"succeed" against an empty folder and drop its row, so the faces in the
bucket would never be deleted. Here the rows stay for a retry once the
bucket variables are set again.
"""

from typing import Any, NoReturn

from django.core.files.storage import Storage
from django.utils.deconstruct import deconstructible


@deconstructible(path="apps.players.storage.UnavailableStorage")
class UnavailableStorage(Storage):
    """Refuses every call with ``PictureStorageError``."""

    def _refuse(self, *args: Any, **kwargs: Any) -> NoReturn:
        # Imported here: the pictures module imports the models, and
        # settings name this class before the apps load.
        from apps.players.pictures import PictureStorageError

        raise PictureStorageError

    _open = _refuse
    _save = _refuse
    delete = _refuse
    exists = _refuse
    listdir = _refuse
    size = _refuse
    url = _refuse
    path = _refuse
    get_accessed_time = _refuse
    get_created_time = _refuse
    get_modified_time = _refuse
