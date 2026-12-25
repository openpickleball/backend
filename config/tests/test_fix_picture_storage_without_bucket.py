"""With DEBUG off and no bucket, the picture storage refuses every call
(#169 review).

Pictures may have been on before, with objects in the bucket and
``PictureDeletion`` rows waiting. If the bucket variables are later
removed, falling back to local files would make each deletion "succeed"
against an empty folder and drop its row, stranding the stored faces. A
storage that refuses every call with the fixed storage error keeps the
rows for a retry once the bucket is back. Made-up values only.
"""

import pytest

from config.tests.test_settings import PRODUCTION_LIKE, _run

PROBE = """
import django
django.setup()
from django.conf import settings
from apps.players import pictures
print(settings.STORAGES['profile_pictures']['BACKEND'])
for name, call in (
    ('save', lambda: pictures.save_objects('a' * 32, {128: b'x', 512: b'y'})),
    ('delete', lambda: pictures.delete_objects('a' * 32)),
    ('read', lambda: pictures.read_object('a' * 32, 512)),
):
    try:
        call()
    except pictures.PictureStorageError as error:
        print(name, 'refused', str(error))
    except FileNotFoundError:
        print(name, 'missing')
    else:
        print(name, 'done')
"""


@pytest.mark.parametrize("enabled", ["false", "true"])
def test_every_call_is_refused_without_a_bucket(enabled: str) -> None:
    values = {**PRODUCTION_LIKE, "PROFILE_PICTURES_BUCKET": ""}
    if enabled == "false":
        values["PROFILE_PICTURES_ENABLED"] = "false"
    else:
        # On with DEBUG off still stops startup without a bucket.
        values["PROFILE_PICTURES_ENABLED"] = "true"
        result = _run(["-c", PROBE], values)
        assert result.returncode != 0
        assert "ImproperlyConfigured" in result.stderr
        return

    result = _run(["-c", PROBE], values)

    assert result.returncode == 0, result.stderr
    lines = result.stdout.strip().splitlines()
    assert "FileSystemStorage" not in lines[0]
    assert [line.split(" ", 2)[:2] for line in lines[1:]] == [
        ["save", "refused"],
        ["delete", "refused"],
        ["read", "refused"],
    ]
