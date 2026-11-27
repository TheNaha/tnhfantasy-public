"""Reverse Vision's `image_path` may not name any file on the host.

The route hands the path straight to `_read_file_bytes`, which used to
`open().read()` it inline on the event loop: `{"image_path": "/dev/zero"}`
allocated without end, a FIFO blocked the loop in `open()`, and any readable
local image was accepted as "the chat's image" for the vision model.
"""

from __future__ import annotations

import os

from core.entities import Chat


def _make_chat(session) -> Chat:
    chat = Chat(name="Reverse vision guard")
    session.add(chat)
    session.commit()
    session.refresh(chat)
    return chat


def test_reverse_vision_refuses_a_path_outside_the_allowed_dirs(client, session):
    chat = _make_chat(session)

    resp = client.post(
        f"/api/v2/world-vault/onboarding/reverse-vision/{chat.id}",
        json={"image_path": "/etc/passwd"},
    )

    assert resp.status_code == 400
    assert "outside" in resp.text.lower()


def test_reverse_vision_refuses_a_fifo_even_inside_output_dir(client, session, tmp_path, monkeypatch):
    from config import settings

    monkeypatch.setattr(settings, "output_dir", str(tmp_path), raising=False)
    fifo = tmp_path / "pipe.png"
    os.mkfifo(fifo)
    chat = _make_chat(session)

    resp = client.post(
        f"/api/v2/world-vault/onboarding/reverse-vision/{chat.id}",
        json={"image_path": str(fifo)},
    )

    # The path resolves inside OUTPUT_DIR, so the containment guard passes; the
    # regular-file guard turns the read into `None`, which the service reports
    # as a validation error rather than a hang.
    assert resp.status_code in (400, 422), resp.text
