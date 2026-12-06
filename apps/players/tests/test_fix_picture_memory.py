"""Processing a large upload stays well inside a web worker's memory
(#169 review). The pixels live in Pillow's C memory, which tracemalloc
does not see, so a fresh process reports its peak resident size.
Pillow makes the picture; no real photo."""

import io
import os
import subprocess
import sys
from pathlib import Path

import pytest
from django.conf import settings
from PIL import Image, ImageCms

CEILING_MB = 200

_MEASURE = """
import resource, sys
import django
django.setup()
from PIL import Image
from apps.players.pictures import process_upload
Image.init()
warm = Image.new("RGBA", (64, 64), (1, 2, 3, 4))
import io
buffer = io.BytesIO()
warm.save(buffer, "PNG")
buffer.seek(0)
process_upload(buffer)
before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
with open(sys.argv[1], "rb") as upload:
    process_upload(upload)
after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
print((after - before) // 1024)
"""


def _large_rgba_png() -> bytes:
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    image = Image.new("RGBA", (5000, 5000), (200, 30, 30, 128))
    buffer = io.BytesIO()
    image.save(buffer, "PNG", icc_profile=profile)
    return buffer.getvalue()


@pytest.mark.skipif(sys.platform != "linux", reason="ru_maxrss is in KiB on Linux")
def test_a_25_megapixel_rgba_png_stays_under_the_ceiling(tmp_path: Path) -> None:
    upload = tmp_path / "large.png"
    upload.write_bytes(_large_rgba_png())

    result = subprocess.run(
        [sys.executable, "-c", _MEASURE, str(upload)],
        cwd=settings.BASE_DIR,
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )

    rise_mb = int(result.stdout.strip().splitlines()[-1])
    assert rise_mb < CEILING_MB, rise_mb
