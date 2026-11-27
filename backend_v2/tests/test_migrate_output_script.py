"""`migrate_output.py --embed-metadata --delete-sidecar` may not delete unembedded sidecars.

The sidecar holds the only copy of a workflow's metadata once it is removed
from disk. The delete list used to be EVERY pair found, gated only on
`embedded > 0`, so one corrupt PNG among 500 good ones was enough to delete all
501 sidecars — including the one whose metadata had never been written into the
image.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

from PIL import Image

from repo_paths import require_repo_root

REPO_ROOT = require_repo_root("backend_v2/scripts/migrate_output.py")
SCRIPT = REPO_ROOT / "backend_v2" / "scripts" / "migrate_output.py"


def _write_good_pair(root):
    image = root / "good.png"
    Image.new("RGB", (8, 8), (10, 20, 30)).save(image, format="PNG")
    sidecar = root / "good.png.json"
    sidecar.write_text(json.dumps({"prompt": {"1": {"class_type": "KSampler"}}}))
    return image, sidecar


def _write_broken_pair(root):
    # A half-written PNG (the routine result of an interrupted save): Pillow
    # cannot open it, so embed_metadata_in_png returns False.
    image = root / "broken.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n_truncated")
    sidecar = root / "broken.png.json"
    sidecar.write_text(json.dumps({"prompt": {"2": {"class_type": "CheckpointLoader"}}}))
    return image, sidecar


def test_only_embedded_sidecars_are_deleted(tmp_path):
    good_image, good_sidecar = _write_good_pair(tmp_path)
    broken_image, broken_sidecar = _write_broken_pair(tmp_path)
    broken_before = broken_image.read_bytes()

    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--embed-metadata", "--delete-sidecar"],
        env={**os.environ, "OUTPUT_DIR": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stdout + result.stderr

    # The embedded pair lost its sidecar and gained the metadata.
    assert not good_sidecar.exists()
    with Image.open(good_image) as img:
        assert "comfy_metadata" in img.info

    # The pair that could not be embedded kept its sidecar AND its image bytes.
    assert broken_sidecar.exists()
    assert broken_image.read_bytes() == broken_before
    assert "Keeping 1 sidecar" in result.stdout


def test_a_dry_run_reports_without_deleting(tmp_path):
    _good_image, good_sidecar = _write_good_pair(tmp_path)
    _broken_image, broken_sidecar = _write_broken_pair(tmp_path)

    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--embed-metadata", "--delete-sidecar", "--dry-run"],
        env={**os.environ, "OUTPUT_DIR": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert good_sidecar.exists() and broken_sidecar.exists()
