"""Path guards for routes that take a filesystem path instead of bytes.

`POST /api/generate/interrogate` and
`POST /api/v2/world-vault/onboarding/reverse-vision/{chat_id}` both accept an
`image_path` in the request body. Before these helpers the value was used
verbatim:

* any file on the host was readable (the interrogate route returns the embedded
  A1111/ComfyUI prompt, which turns it into a disclosure primitive), and
* the read was unbounded: `image_path: "/dev/zero"` read without end, and a
  FIFO blocked `open()` forever — on the event loop in the reverse-vision
  service, on a shared worker thread in interrogate.

The guard is two pieces: containment inside a trusted root, and a regular-file
check plus a byte cap before the read.
"""

from __future__ import annotations

import os

import pytest

from core.exceptions import ValidationError
from core.upload_validation import read_regular_file_bounded, resolve_path_within


class TestResolvePathWithin:
    def test_relative_path_resolves_under_the_root(self, tmp_path):
        root = tmp_path / "output"
        root.mkdir()
        target = root / "a.png"
        target.write_bytes(b"x")

        resolved = resolve_path_within(str(root), "a.png")

        assert resolved == os.path.realpath(target)

    def test_absolute_path_inside_the_root_is_accepted(self, tmp_path):
        root = tmp_path / "output"
        root.mkdir()
        target = root / "sub" / "a.png"
        target.parent.mkdir()
        target.write_bytes(b"x")

        assert resolve_path_within(str(root), str(target)) == os.path.realpath(target)

    @pytest.mark.parametrize(
        "candidate",
        [
            "../outside.png",
            "/etc/passwd",
            "sub/../../outside.png",
        ],
    )
    def test_escape_is_refused(self, tmp_path, candidate):
        root = tmp_path / "output"
        root.mkdir()
        (tmp_path / "outside.png").write_bytes(b"x")

        with pytest.raises(ValidationError):
            resolve_path_within(str(root), candidate)

    def test_symlink_out_of_the_root_is_refused(self, tmp_path):
        root = tmp_path / "output"
        root.mkdir()
        secret = tmp_path / "secret.png"
        secret.write_bytes(b"x")
        (root / "link.png").symlink_to(secret)

        with pytest.raises(ValidationError):
            resolve_path_within(str(root), "link.png")


class TestReadRegularFileBounded:
    def test_reads_a_small_file(self, tmp_path):
        target = tmp_path / "a.png"
        target.write_bytes(b"abc")

        assert read_regular_file_bounded(str(target), max_bytes=10) == b"abc"

    def test_refuses_an_oversized_file(self, tmp_path):
        target = tmp_path / "a.png"
        target.write_bytes(b"x" * 11)

        with pytest.raises(ValidationError) as excinfo:
            read_regular_file_bounded(str(target), max_bytes=10)
        assert "limit" in str(excinfo.value)

    def test_refuses_a_missing_file(self, tmp_path):
        with pytest.raises(ValidationError):
            read_regular_file_bounded(str(tmp_path / "nope.png"), max_bytes=10)

    @pytest.mark.skipif(not os.path.exists("/dev/zero"), reason="no /dev/zero")
    def test_refuses_a_character_device(self):
        """`/dev/zero` is the read-forever case: size 0, infinite content."""
        with pytest.raises(ValidationError) as excinfo:
            read_regular_file_bounded("/dev/zero", max_bytes=10)
        assert "regular file" in str(excinfo.value)

    def test_refuses_a_fifo(self, tmp_path):
        fifo = tmp_path / "pipe"
        os.mkfifo(fifo)

        with pytest.raises(ValidationError) as excinfo:
            read_regular_file_bounded(str(fifo), max_bytes=10)
        assert "regular file" in str(excinfo.value)
