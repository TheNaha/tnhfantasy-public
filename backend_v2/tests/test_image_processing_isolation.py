"""One malformed image payload must not cost the rest of the batch.

`build_job_outputs` is the single place provider images become files plus job
outputs. `base64.b64decode(img["data"])` sat outside any `try`, so a worker that
returned a dict, a truncated payload or a non-string raised straight out of the
loop — every other image in the batch was lost with it and the job failed.
"""

import base64
import io
from datetime import datetime, timezone
from types import SimpleNamespace

from PIL import Image

from services import image_processing


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), (10, 20, 30)).save(buf, format="PNG")
    return buf.getvalue()


def _job() -> SimpleNamespace:
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
        id="job-1",
        created_at=now,
        started_at=now,
        metadata_={"workspace": "main"},
    )


def test_a_corrupt_payload_is_skipped_and_the_others_are_saved(tmp_path, monkeypatch):
    monkeypatch.setattr(
        image_processing,
        "settings",
        SimpleNamespace(output_dir=str(tmp_path)),
    )
    good = base64.b64encode(_png_bytes()).decode()

    outputs = image_processing.build_job_outputs(
        _job(),
        [
            {"filename": "first.png", "data": good},
            {"filename": "broken.png", "data": "not-base64!!!"},
            {"filename": "wrong-type.png", "data": {"nested": "object"}},
            {"filename": "third.png", "data": good},
        ],
        provider_id="provider-1",
    )

    assert [output["filename"] for output in outputs] == ["first.png", "third.png"]
    for output in outputs:
        assert (tmp_path / output["relative_path"]).exists()
    assert not any(path.name == "broken.png" for path in tmp_path.rglob("*"))


def test_all_corrupt_payloads_raise_rather_than_reporting_an_empty_success(tmp_path, monkeypatch):
    """Skipping a bad image keeps the rest of a batch; skipping ALL of them must
    not mark the job COMPLETED with nothing in it and no error."""
    import pytest

    monkeypatch.setattr(
        image_processing,
        "settings",
        SimpleNamespace(output_dir=str(tmp_path)),
    )

    with pytest.raises(ValueError, match="could be decoded"):
        image_processing.build_job_outputs(
            _job(),
            [
                {"filename": "a.png", "data": "not-base64!!!"},
                {"filename": "b.png", "data": {"nested": "object"}},
            ],
            provider_id="provider-1",
        )
