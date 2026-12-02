"""Tests for helper functions in api/routes/files.py"""
import pytest

from core.exceptions import ValidationError


class TestGetSafePath:
    def test_simple_path(self, tmp_path):
        from api.routes.files import get_safe_path
        result = get_safe_path(str(tmp_path), "subdir/file.txt")
        assert result == str(tmp_path / "subdir" / "file.txt")

    def test_path_within_base(self, tmp_path):
        from api.routes.files import get_safe_path
        result = get_safe_path(str(tmp_path), "a/b/c.txt")
        assert str(tmp_path) in result

    def test_traversal_raises_403(self, tmp_path):
        from api.routes.files import get_safe_path
        with pytest.raises(ValidationError):
            get_safe_path(str(tmp_path), "../../etc/passwd")

    def test_leading_slash_stripped(self, tmp_path):
        from api.routes.files import get_safe_path
        result = get_safe_path(str(tmp_path), "/file.txt")
        assert result == str(tmp_path / "file.txt")

    def test_empty_path(self, tmp_path):
        from api.routes.files import get_safe_path
        with pytest.raises(ValidationError):
            get_safe_path(str(tmp_path), "")

        with pytest.raises(ValidationError):
            get_safe_path(str(tmp_path), "/")

        with pytest.raises(ValidationError):
            get_safe_path(str(tmp_path), "\\")

    def test_same_dir(self, tmp_path):
        from api.routes.files import get_safe_path
        result = get_safe_path(str(tmp_path), ".")
        # This is valid (same directory)
        assert str(tmp_path) in result


class TestEncodeFilenameForHeader:
    def test_ascii_filename(self):
        from api.routes.files import encode_filename_for_header
        result = encode_filename_for_header("model.safetensors")
        assert "model.safetensors" in result
        assert "UTF-8" in result

    def test_unicode_filename(self):
        from api.routes.files import encode_filename_for_header
        result = encode_filename_for_header("模型.safetensors")
        assert "UTF-8" in result

    def test_filename_with_spaces(self):
        from api.routes.files import encode_filename_for_header
        result = encode_filename_for_header("my model.safetensors")
        assert "UTF-8" in result

    def test_filename_with_special_chars(self):
        from api.routes.files import encode_filename_for_header
        result = encode_filename_for_header("my-model (v2).safetensors")
        assert "UTF-8" in result


class TestFilesRouteEndpoints:
    def test_list_files(self, client):
        response = client.get("/api/files")
        assert response.status_code == 200

    def test_list_files_with_params(self, client):
        response = client.get("/api/files?limit=10&offset=0")
        assert response.status_code == 200

    def test_view_nonexistent_file(self, client):
        response = client.get("/api/view/output/nonexistent_file.png")
        assert response.status_code in (200, 404)

    def test_batch_metadata_empty(self, client):
        response = client.post("/api/files/metadata/batch", json={"paths": []})
        assert response.status_code in (200, 422)


class TestAssetIndexFailureIsNotAnEmptyIndex:
    """A DB failure while resolving a name must not reach the recursive glob.

    `_resolve_asset_path` used to log and return `None` on a driver error, and
    both delete paths then fell through to
    `glob.glob(OUTPUT_DIR/**/<name>)` + `os.remove(matches[0])` — deleting the
    first same-named file anywhere under OUTPUT_DIR and answering
    `{"deleted": true}`. A transient index failure therefore destroyed an
    arbitrary file. It raises `ServiceUnavailableError` now, which the
    single-file route maps to 503 and the batch records as a failed entry.
    """

    def test_lookup_failure_raises_instead_of_returning_none(self, monkeypatch):
        from sqlmodel import Session

        import api.routes.files as files_route
        from core.exceptions import ServiceUnavailableError

        class BrokenSession:
            def exec(self, *_a, **_kw):
                raise RuntimeError("index is down")

            def close(self):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

        monkeypatch.setattr(files_route, "_sync_session", BrokenSession)
        # `Session` is only referenced for the type hint; the fake above stands in.
        assert Session is not None

        # Strict (the DELETE paths) raises, so the caller skips the recursive
        # basename glob that would remove an arbitrary same-named file.
        with pytest.raises(ServiceUnavailableError):
            files_route._resolve_asset_path("some-image.png", strict=True)
        # Lenient (read/export paths) still degrades to the basename join.
        assert files_route._resolve_asset_path("some-image.png") is None
