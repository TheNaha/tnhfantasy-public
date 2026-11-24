"""Delete corrupted preview images from the model-preview cache.

Run inside the backend container (or wherever the backend's environment lives):
the cache directory is resolved exactly as `services/model_preview_service.py`
resolves it, since a hardcoded `backend_v2/data/preview_cache` matched no
directory the app has ever written and the script reported "does not exist"
while a full cache sat untouched.
"""

import io
import os

from PIL import Image

# The metadata sidecar `model_preview_service` writes beside each cache file.
# (`.fail` / `.404` markers live on the width-less base name, not on a
# width-suffixed `.img`, so they are deliberately not touched here: deleting one
# size must not clear the failure state of the others.)
_MARKER_SUFFIXES = (".meta",)


def _resolve_preview_cache_dir() -> str:
    """The same rule as `model_preview_service._resolve_preview_cache_dir`."""
    configured_dir = os.getenv("COMFY_PREVIEW_CACHE_DIR")
    if configured_dir:
        return configured_dir
    output_dir = os.getenv("OUTPUT_DIR")
    if output_dir:
        return os.path.join(output_dir, "cache", "previews")
    # `services/model_preview_service.py` resolves `__file__/../../cache/previews`
    # from the services directory, i.e. `<repo>/cache/previews`. This script sits
    # one level deeper (scripts/), so it needs three parents to reach the repo.
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(repo_root, "cache", "previews")


def validate_and_clean_cache(cache_dir: str) -> int:
    """Scan `cache_dir` for unreadable `.img` files and delete them.

    Returns the number of deleted files so the exit path can tell "clean" from
    "cleaned something".
    """
    if not os.path.exists(cache_dir):
        print(f"Cache directory {cache_dir} does not exist.")
        return 0

    deleted_count = 0
    scanned_count = 0

    for filename in os.listdir(cache_dir):
        if not filename.endswith(".img"):
            continue

        file_path = os.path.join(cache_dir, filename)
        scanned_count += 1
        is_corrupted = False

        try:
            with open(file_path, "rb") as f:
                data = f.read()

            if not data:
                is_corrupted = True
            else:
                try:
                    img = Image.open(io.BytesIO(data))
                    img.verify()
                    # verify() doesn't catch all truncation errors, so we also need to load it
                    img = Image.open(io.BytesIO(data))
                    img.load()
                except Exception:
                    is_corrupted = True
        except Exception as e:
            print(f"Failed to read {filename}: {e}")
            is_corrupted = True

        if is_corrupted:
            print(f"Corrupted image detected, deleting: {filename}")
            try:
                os.remove(file_path)
                for suffix in _MARKER_SUFFIXES:
                    marker = file_path + suffix
                    if os.path.exists(marker):
                        os.remove(marker)
                deleted_count += 1
            except Exception as e:
                print(f"Failed to delete {filename}: {e}")

    print(f"Scan complete. Scanned {scanned_count} files, deleted {deleted_count} corrupted files.")
    return deleted_count


if __name__ == "__main__":
    validate_and_clean_cache(_resolve_preview_cache_dir())
