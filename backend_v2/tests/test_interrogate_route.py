import io
import os
from fastapi.testclient import TestClient
from PIL import Image
from PIL.PngImagePlugin import PngInfo
from api.main import app


def test_interrogate_with_embedded_metadata():
    client = TestClient(app)

    # Create an in-memory PNG with embedded Automatic1111/Civitai parameters
    img = Image.new("RGB", (100, 100), color="blue")
    png_info = PngInfo()
    png_info.add_text(
        "parameters",
        "1girl, solo, dark blue hair, smiling, masterpiece, best quality\n"
        "Negative prompt: worst quality, low quality, bad anatomy\n"
        "Steps: 20, Sampler: Euler a, CFG scale: 7, Seed: 12345, Size: 512x512",
    )

    buf = io.BytesIO()
    img.save(buf, format="PNG", pnginfo=png_info)
    buf.seek(0)

    response = client.post(
        "/api/generate/interrogate",
        files={"file": ("test.png", buf.getvalue(), "image/png")},
    )

    assert response.status_code == 200
    data = response.json()
    assert "1girl, solo, dark blue hair, smiling" in data["prompt"]
    assert "worst quality, low quality, bad anatomy" in data["negative_prompt"]
    assert "1girl" in data["tags"]
    assert data["source"] == "embedded_metadata"


def test_interrogate_fallback_heuristics():
    client = TestClient(app)

    # Create an image without metadata
    img = Image.new("RGB", (120, 80), color="green")
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    buf.seek(0)

    response = client.post(
        "/api/generate/interrogate",
        files={"file": ("test.jpg", buf.getvalue(), "image/jpeg")},
    )

    assert response.status_code == 200
    data = response.json()
    assert "landscape" in data["prompt"]
    assert data["source"] == "heuristics"


def test_interrogate_refuses_an_image_path_outside_the_output_dir():
    """`image_path` is a request-body path, so it may not name any host file.

    Before the guard this route read whatever path it was given and returned the
    image's embedded prompt, i.e. a read-any-file oracle.
    """
    client = TestClient(app)

    response = client.post(
        "/api/generate/interrogate",
        data={"image_path": "/etc/passwd"},
    )

    assert response.status_code == 400
    assert "outside" in response.text.lower()


def test_interrogate_refuses_a_device_path_inside_the_output_dir(monkeypatch, tmp_path):
    """Containment alone is not enough: the read must be a bounded regular file."""
    from config import settings

    monkeypatch.setattr(settings, "output_dir", str(tmp_path), raising=False)
    fifo = tmp_path / "pipe.png"
    os.mkfifo(fifo)

    client = TestClient(app)
    response = client.post(
        "/api/generate/interrogate",
        data={"image_path": "pipe.png"},
    )

    assert response.status_code == 400
    assert "regular file" in response.text.lower()
