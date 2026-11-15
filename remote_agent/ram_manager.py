"""Tiered Models-in-RAM Manager with Anchor Protection and LRU Eviction.

Provides high-speed System RAM caching (/dev/shm or memory buffer) for models
stored on persistent storage (Google Drive / local disk), enabling sub-second
model loading and hot-switching on GPUs (such as NVIDIA L4).
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set

logger = logging.getLogger("ram_manager")


def evict_file_from_page_cache(path: Any) -> None:
    """Evict a file's read pages from Linux kernel page cache without root or CAP_SYS_ADMIN.

    Works inside standard Docker containers and Google Colab using POSIX fadvise.
    """
    if not hasattr(os, "posix_fadvise") or not hasattr(os, "POSIX_FADV_DONTNEED"):
        return
    try:
        if isinstance(path, (str, Path)):
            p = str(path)
            if not os.path.exists(p) or os.path.isdir(p):
                return
            fd = os.open(p, os.O_RDONLY)
            try:
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
            finally:
                os.close(fd)
        elif isinstance(path, int):
            os.posix_fadvise(path, 0, 0, os.POSIX_FADV_DONTNEED)
    except Exception:
        pass


def drop_page_cache(paths: Iterable[Any] | None = None) -> None:
    """Flush and drop kernel page cache after large I/O to restore available system RAM.

    Tries /proc/sys/vm/drop_caches (works when privileged), and uses POSIX fadvise
    on given or tracked file paths (works in unprivileged containers / Google Colab).
    """
    try:
        subprocess.run(["sync"], check=False)
    except Exception:
        pass
    try:
        with open("/proc/sys/vm/drop_caches", "w") as f:
            f.write("3\n")
    except Exception:
        pass
    if paths:
        for p in paths:
            evict_file_from_page_cache(p)

def ensure_shm_capacity(needed_bytes: int = 0) -> None:
    """Expand /dev/shm filesystem capacity beyond Linux 50% default if running with privileges."""
    try:
        if not os.path.exists("/dev/shm"):
            return
        usage = shutil.disk_usage("/dev/shm")
        if usage.free < needed_bytes or usage.free < (10 * 1024 * 1024 * 1024):
            total_ram, _ = _get_system_ram_info()
            max_shm_gb = min(64, int((total_ram * 0.82) / (1024**3)))
            current_total_gb = int(usage.total / (1024**3))
            if max_shm_gb > current_total_gb:
                res = subprocess.run(["mount", "-o", f"remount,size={max_shm_gb}G", "/dev/shm"], capture_output=True, text=True, check=False)
                if res.returncode == 0:
                    logger.info("shm_capacity_expanded", extra={"new_size_gb": max_shm_gb})
                else:
                    res_sudo = subprocess.run(["sudo", "-n", "mount", "-o", f"remount,size={max_shm_gb}G", "/dev/shm"], capture_output=True, text=True, check=False)
                    if res_sudo.returncode == 0:
                        logger.info("shm_capacity_expanded_sudo", extra={"new_size_gb": max_shm_gb})
    except Exception as exc:
        logger.debug(f"Could not expand /dev/shm: {exc}")


def _get_system_ram_info() -> tuple[int, int]:
    """Return (total_bytes, available_bytes) from system."""
    try:
        import psutil

        vm = psutil.virtual_memory()
        return vm.total, vm.available
    except Exception:
        # Fallback reading /proc/meminfo
        total = 0
        available = 0
        try:
            with open("/proc/meminfo", "r") as f:
                for line in f:
                    if line.startswith("MemTotal:"):
                        total = int(line.split()[1]) * 1024
                    elif line.startswith("MemAvailable:"):
                        available = int(line.split()[1]) * 1024
        except Exception:
            pass
        return total or (50 * 1024 * 1024 * 1024), available or (40 * 1024 * 1024 * 1024)


def _norm_name(value: str) -> str:
    """Lowercase alphanumerics only, so an id and a filename can be compared.

    `ACTIVE_UTIL_MODEL` is a model id (`gemma3_12b_heretic_util`) while the file
    it refers to is a published GGUF name (`gemma-3-12b-it-heretic-Q5_K_M.gguf`).
    A plain substring test could never match those, so role inference fell
    through and `/resolve` returned the rp weights for `util`.
    """
    return re.sub(r"[^a-z0-9]", "", (value or "").lower())


def _active_model_basenames(model_id: str) -> set[str]:
    """Normalised GGUF basenames the registry maps to `model_id`.

    The exact id→file mapping lives in `models.json`; name heuristics cannot
    recover it (`gemma3_12b_heretic_util` vs `gemma-3-12b-it-heretic-…`). The
    registry is the same one `llama_server` serves from, and it is optional here:
    an agent fronting an external upstream has none, and then only the
    filename/parent heuristics apply.

    Cached per id: a rescan runs on every resolution miss, and re-parsing the
    registry each time is wasted work for an answer that does not change.
    """
    if not model_id:
        return set()
    cached = _ACTIVE_MODEL_FILES_CACHE.get(model_id)
    if cached is not None:
        return set(cached)
    try:
        from llama_server import load as load_registry, resolve_registry_path

        path = resolve_registry_path()
        if path is None:
            return set()
        registry = load_registry(path)
        if registry is None:
            return set()
        model = registry.get(model_id)
    except Exception:
        return set()
    gguf = getattr(model, "gguf", None)
    names = frozenset({_norm_name(Path(gguf).name)}) if gguf else frozenset()
    _ACTIVE_MODEL_FILES_CACHE[model_id] = names
    return set(names)


#: `model_id -> `{normalised gguf basename}``; see `_active_model_basenames`.
_ACTIVE_MODEL_FILES_CACHE: Dict[str, frozenset[str]] = {}


@dataclass
class CacheEntry:
    model_id: str
    role: str
    source_path: str
    ram_path: str
    size_bytes: int
    is_anchor: bool
    last_used: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "model_id": self.model_id,
            "role": self.role,
            "source_path": self.source_path,
            "ram_path": self.ram_path,
            "size_bytes": self.size_bytes,
            "size_mb": round(self.size_bytes / (1024 * 1024), 2),
            "is_anchor": self.is_anchor,
            "last_used": self.last_used,
            "last_used_ago_s": round(time.time() - self.last_used, 1),
        }


class RamModelManager:
    """Manages high-speed RAM caching of model files with LRU eviction and anchor protection."""

    def __init__(
        self,
        ram_dir: Optional[str] = None,
        budget_gb: Optional[float] = None,
        min_system_reserve_gb: float = 8.0,
    ) -> None:
        # 1. Resolve RAM Directory
        candidate_ram = ram_dir or os.getenv("RAM_CACHE_DIR", "/dev/shm/tnh_ram_cache")
        try:
            p = Path(candidate_ram)
            p.mkdir(parents=True, exist_ok=True)
            # Test write access
            test_f = p / ".ram_test"
            test_f.write_text("ok")
            test_f.unlink()
            self.ram_dir = p
        except Exception as exc:
            logger.warning(f"Could not use {candidate_ram} for RAM cache: {exc}. Falling back to /tmp/tnh_ram_cache")
            fallback = Path("/tmp/tnh_ram_cache")
            fallback.mkdir(parents=True, exist_ok=True)
            self.ram_dir = fallback

        # Detect whether cache directory is in /dev/shm (tmpfs RAM) or disk/NVMe
        self.is_shm = str(self.ram_dir).startswith("/dev/shm")

        # 2. Resolve Budget
        sys_total, sys_avail = _get_system_ram_info()
        self.min_reserve_bytes = int(min_system_reserve_gb * 1024 * 1024 * 1024)

        # A budget of ZERO means "caching is off", not "the cache holds
        # nothing". It used to be read as a zero-byte budget, so every
        # `ensure_in_ram` raised "Insufficient RAM cache space" and every
        # caller logged a warning and carried on — which is exactly the
        # behaviour the operator asked for when they set the budget to 0
        # ("cache off"), except it was reported as a failure.
        self.enabled = True
        if budget_gb is not None and budget_gb <= 0:
            self.enabled = False
            self.budget_bytes = 0
        elif budget_gb is not None and budget_gb > 0:
            self.budget_bytes = int(budget_gb * 1024 * 1024 * 1024)
        else:
            env_budget = os.getenv("RAM_CACHE_BUDGET_GB")
            if env_budget is not None and env_budget.strip() != "":
                env_value = float(env_budget)
                if env_value <= 0:
                    self.enabled = False
                    self.budget_bytes = 0
                else:
                    self.budget_bytes = int(env_value * 1024 * 1024 * 1024)
            else:
                if self.is_shm:
                    # Default for RAM: 75% of total system RAM, but leave at least min_reserve_bytes
                    default_target = int(sys_total * 0.75)
                    self.budget_bytes = min(
                        default_target, max(sys_total - self.min_reserve_bytes, 1024 * 1024 * 1024)
                    )
                else:
                    # Disk/NVMe cache: budget against filesystem capacity leaving 15 GB reserve
                    try:
                        disk_usage = shutil.disk_usage(self.ram_dir)
                        self.budget_bytes = max(
                            1024 * 1024 * 1024,
                            int(disk_usage.total) - int(15.0 * 1024 * 1024 * 1024),
                        )
                    except Exception:
                        self.budget_bytes = 100 * 1024 * 1024 * 1024
        self.entries: Dict[str, CacheEntry] = {}
        self.aliases: Dict[str, str] = {}
        self.anchors: Set[str] = set()
        self._lock = threading.RLock()

        # Seed aliases from environment defaults
        active_rp = os.getenv("ACTIVE_RP_MODEL") or os.getenv("DEFAULT_RP_MODEL", "")
        active_util = os.getenv("ACTIVE_UTIL_MODEL") or os.getenv("DEFAULT_UTIL_MODEL", "")
        if active_rp:
            self.aliases["rp"] = active_rp
            self.aliases["default"] = active_rp
        if active_util:
            self.aliases["util"] = active_util

        # Rescan ram_dir if files already exist
        self._rescan_ram_dir()

    def _rescan_ram_dir(self) -> None:
        """Discover any files already resident in ram_dir and its role subfolders."""
        with self._lock:
            if not self.ram_dir.exists():
                return
            self._rescan_ram_dir_unlocked()

    def _rescan_ram_dir_unlocked(self) -> None:
        seen_inodes = set()
        active_rp = os.getenv("ACTIVE_RP_MODEL") or os.getenv("DEFAULT_RP_MODEL", "")
        active_util = os.getenv("ACTIVE_UTIL_MODEL") or os.getenv("DEFAULT_UTIL_MODEL", "")
        # Normalised ids and the registry's own filenames for them, so role
        # inference works whether the env carries an id or a file name.
        active_util_norm = _norm_name(active_util)
        active_util_files = _active_model_basenames(active_util)
        active_rp_files = _active_model_basenames(active_rp)
        active_util_stem = (
            active_util_norm[:-4]
            if active_util_norm.endswith("util") and len(active_util_norm) > 8
            else active_util_norm
        )

        ram_root = self.ram_dir.resolve()
        for item in self.ram_dir.rglob("*"):
            # The cache keeps real copies in role subfolders and puts SYMLINKS
            # at the flat level (`ram_dir/<name>`) and beside the source name,
            # for ComfyUI's extra paths. `rglob` yields a link and its target as
            # two entries with one inode, and the link usually comes first — so
            # the cache used to register the LINK. Eviction then unlinked the
            # link, reported the bytes as freed and dropped the entry, while the
            # real copy stayed resident: `/dev/shm` filled up until the next
            # prewarm died with "Insufficient RAM cache space" on a cache that
            # reported itself empty. Register the target, never the alias.
            if item.is_symlink():
                try:
                    item = item.resolve(strict=True)
                except OSError:
                    continue  # dangling alias left by an earlier eviction
                try:
                    item.relative_to(ram_root)
                except ValueError:
                    continue  # alias pointing outside the cache
            if item.is_file() and not item.name.startswith(".") and not item.name.endswith(".tmp") and not item.name.endswith(".lock") and not item.name.endswith(".metadata"):
                try:
                    stat = item.stat()
                    if stat.st_ino in seen_inodes:
                        continue
                    seen_inodes.add(stat.st_ino)
                except Exception:
                    pass
                mid = item.name
                sz = item.stat().st_size
                mtime = item.stat().st_mtime

                # Infer model role from subfolder layout and filename
                parent_names = [p.name.lower() for p in item.parents]
                name_lower = item.name.lower()
                role = "cached"
                if "checkpoints" in parent_names or name_lower.endswith((".safetensors", ".ckpt")):
                    role = "image"
                elif "loras" in parent_names:
                    role = "lora"
                elif "vae" in parent_names:
                    role = "vae"
                elif "decisions" in parent_names or "laya" in name_lower:
                    role = "decisions"
                elif "llm" in parent_names or name_lower.endswith(".gguf"):
                    name_norm = _norm_name(name_lower)
                    # Registry matches are exact and win over every heuristic: a
                    # same-family pair (`qwen3_14b_util` / `qwen3_14b_rp`) cannot
                    # be told apart by substring, and the stem rule used to label
                    # the rp file as util.
                    in_rp_files = name_norm in active_rp_files
                    in_util_files = name_norm in active_util_files
                    util_match = bool(
                        in_util_files
                        or "util" in name_lower
                        or any("util" in p for p in parent_names)
                        or (active_util_norm and active_util_norm in name_norm)
                        # The stem is a fallback for when the registry had no
                        # filename for the util id; with an exact map it only
                        # adds false positives.
                        or (not active_util_files and active_util_stem and len(active_util_stem) >= 8 and active_util_stem in name_norm)
                    )
                    if in_rp_files and not in_util_files:
                        role = "rp"
                    elif util_match:
                        role = "util"
                    elif (
                        in_rp_files
                        or "artemis" in name_lower
                        or "rp" in name_lower
                        or any("rp" in p for p in parent_names)
                        or (active_rp and _norm_name(active_rp) in name_norm)
                    ):
                        role = "rp"
                    else:
                        role = "llm"

                # The anchor flag is PRESERVED across a rescan.
                #
                # It used to be hard-coded to False here, and a rescan
                # overwrites the entry — so every rescan silently unpinned
                # every pinned model. A rescan happens on every model-path
                # resolution miss, i.e. routinely, exactly when a model is
                # being loaded. The LRU evictor filters on `is_anchor`, so
                # after one rescan the "Pinned Anchors (Protected)" list was
                # empty and the pinned prose model could be evicted — which
                # meant the next reload had to come off disk.
                previously_anchored = self.entries.get(mid)
                entry = CacheEntry(
                    model_id=mid,
                    role=role,
                    source_path=str(item),
                    ram_path=str(item),
                    size_bytes=sz,
                    is_anchor=bool(previously_anchored.is_anchor) if previously_anchored else False,
                    last_used=mtime,
                )
                self.entries[mid] = entry
                if item.parent != self.ram_dir and item.parent.name not in ("checkpoints", "loras", "vae", "llm", "decisions"):
                    self.aliases[item.parent.name] = mid
                if "_" in mid:
                    prefix = mid.split("_", 1)[0]
                    orig = mid.split("_", 1)[1]
                    self.aliases[prefix] = mid
                    self.aliases[orig] = mid

                # Explicitly wire active role aliases if matching
                mid_norm = _norm_name(mid)
                is_rp_file = mid_norm in active_rp_files
                is_util_file = mid_norm in active_util_files
                if active_rp and (
                    is_rp_file
                    or (not is_util_file and _norm_name(active_rp) in mid_norm)
                    or (item.parent and _norm_name(active_rp) in _norm_name(item.parent.name))
                ):
                    self.aliases["rp"] = mid
                    self.aliases["default"] = mid
                    entry.role = "rp"
                if active_util_norm and (
                    is_util_file
                    or (
                        not is_rp_file
                        and (
                            active_util_norm in mid_norm
                            or (
                                not active_util_files
                                and active_util_stem
                                and len(active_util_stem) >= 8
                                and active_util_stem in mid_norm
                            )
                        )
                    )
                    or (item.parent and active_util_norm in _norm_name(item.parent.name))
                ):
                    self.aliases["util"] = mid
                    entry.role = "util"

    @property
    def current_usage_bytes(self) -> int:
        total = 0
        seen_inodes = set()
        with self._lock:
            entries_snapshot = list(self.entries.values())
        for e in entries_snapshot:
            try:
                p = Path(e.ram_path)
                if p.exists() and p.is_file():
                    stat = p.stat()
                    if stat.st_ino not in seen_inodes:
                        seen_inodes.add(stat.st_ino)
                        total += stat.st_size
            except Exception:
                pass
        return total

    @property
    def free_budget_bytes(self) -> int:
        return max(0, self.budget_bytes - self.current_usage_bytes)

    def set_anchors(self, anchor_ids: Iterable[str]) -> None:
        """Mark given model IDs as protected anchors (immune to LRU eviction)."""
        with self._lock:
            self.anchors = {str(a).strip() for a in anchor_ids if a and str(a).strip()}
            for mid, entry in self.entries.items():
                entry.is_anchor = (
                    mid in self.anchors
                    or any(a in mid for a in self.anchors)
                    or any(mid in a for a in self.anchors)
                    or any(self.aliases.get(a) == mid for a in self.anchors)
                )

    def resolve_entry(self, model_id: str) -> Optional[CacheEntry]:
        """Find the cache entry for a model id — by alias first.

        `is_cached` could answer True for an entry that is NOT keyed by the
        requested id (its substring fallback), and the caller then did
        `mgr.entries[model.id]` — a KeyError, which the caller swallowed, so
        the prewarm was skipped and the model loaded from the slow volume
        while the cache claimed it was cached. Resolving through the alias
        map and returning the ENTRY removes the mismatch between "is it
        cached?" and "where is it?".
        """
        with self._lock:
            target_id = self.aliases.get(model_id, model_id)
            entry = self.entries.get(target_id)
            if entry is not None:
                return entry
            for e in self.entries.values():
                if model_id in e.model_id or Path(e.ram_path).name == model_id:
                    return e
            return None

    def is_cached(self, model_id: str) -> bool:
        entry = self.resolve_entry(model_id)
        if entry is None:
            return False
        p = Path(entry.ram_path)
        return p.exists() and p.is_file() and (entry.size_bytes <= 0 or p.stat().st_size == entry.size_bytes)

    def _remove_cache_file(self, entry: "CacheEntry") -> Optional[int]:
        """Delete an entry's copy and every alias symlink pointing at it.

        Returns the bytes actually freed, 0 when the copy was already gone, and
        `None` when it could not be removed. Removing only `ram_path` is not
        enough: the cache also exposes `ram_dir/<dest name>` and
        `ram_dir/<subfolder>/<source name>` symlinks, and a dangling symlink makes
        `Path.exists()` false, so `ensure_in_ram`'s "create the alias if it is
        missing" guard cannot re-create it — the model would be cached but
        invisible to ComfyUI.
        """
        path = Path(entry.ram_path)
        link = path if path.is_symlink() else None
        target = path.resolve() if link is not None else path
        # Registration may have come from a rescan, where the source name is not
        # recoverable, so aliases are found by their target rather than guessed.
        removed_paths = {target}
        if link is not None:
            removed_paths.add(link)

        removed = 0
        try:
            if target.exists() and target.is_file():
                removed = target.stat().st_size
                target.unlink()
        except OSError as exc:
            logger.warning(f"Could not evict {entry.ram_path}: {exc}")
            return None

        # The cache also exposes `ram_dir/<dest name>` and
        # `ram_dir/<subfolder>/<source name>` symlinks. A dangling one makes
        # `Path.exists()` false, so `ensure_in_ram`'s "create the alias if it is
        # missing" guard cannot re-create it and the model becomes invisible to
        # ComfyUI while still cached. One iterdir per directory, and only on the
        # eviction path, is cheaper than tracking every alias name.
        for directory in (self.ram_dir, target.parent):
            try:
                candidates = list(directory.iterdir())
            except OSError:
                continue
            for alias in candidates:
                try:
                    if alias.is_symlink() and alias.resolve() in removed_paths:
                        alias.unlink()
                except OSError:
                    pass
        return removed

    def evict_lru(self, needed_bytes: int) -> int:
        """Evict least-recently-used non-anchor models to free up needed_bytes."""
        with self._lock:
            freed = 0
            unpinned = [e for e in self.entries.values() if not e.is_anchor]
            unpinned.sort(key=lambda x: x.last_used)

            # `current_usage_bytes` stats every cached file, so calling it in
            # the loop condition was O(N) per eviction (O(N^2) overall) — and it
            # ran inside the lock, on a path that already unlinks gigabytes.
            # Measure once, then track the running total as files go away.
            usage = self.current_usage_bytes

            for entry in unpinned:
                if usage + needed_bytes <= self.budget_bytes:
                    break
                try:
                    removed_bytes = self._remove_cache_file(entry)
                    if removed_bytes is None:
                        # The copy is still on disk. Dropping the entry here
                        # would report a freed cache that is still resident —
                        # the exact failure this change set out to fix.
                        continue
                    usage = max(0, usage - removed_bytes)
                    freed += removed_bytes
                    sz = entry.size_bytes
                    del self.entries[entry.model_id]
                    # Clean up aliases pointing to this model
                    self.aliases = {k: v for k, v in self.aliases.items() if v != entry.model_id}
                    logger.info(
                        "ram_cache_lru_evicted",
                        extra={"model_id": entry.model_id, "size_mb": round(sz / (1024 * 1024), 1)},
                    )
                except Exception as exc:
                    logger.warning(f"Could not evict {entry.ram_path}: {exc}")

            return freed

    def evict_model(self, model_id: str, force: bool = False) -> bool:
        """Explicitly evict a single model from RAM."""
        with self._lock:
            target_id = self.aliases.get(model_id, model_id)
            entry = self.entries.get(target_id)
            if not entry:
                return False
            if entry.is_anchor and not force:
                logger.warning(f"Refusing to evict anchor model {model_id} without force=True")
                return False
            try:
                # Same helper as the LRU path: `ram_path` may itself be one of the
                # alias symlinks (an in-session entry recorded whichever candidate
                # matched), and unlinking the link would free nothing.
                removed_bytes = self._remove_cache_file(entry)
                if removed_bytes is None:
                    return False
                del self.entries[target_id]
                self.aliases = {k: v for k, v in self.aliases.items() if v != target_id}
                logger.info("ram_cache_model_evicted", extra={"model_id": model_id})
                return True
            except Exception as exc:
                logger.warning(f"Failed to evict {model_id}: {exc}")
                return False

    def ensure_in_ram(
        self,
        source_path: str,
        model_id: Optional[str] = None,
        role: str = "general",
        is_anchor: bool = False,
    ) -> Path:
        """Ensure the model at source_path is pre-warmed and resident in high-speed RAM.

        Returns the Path inside RAM cache.
        """
        src = Path(source_path).resolve()
        if not src.exists():
            raise FileNotFoundError(f"Source model file does not exist: {source_path}")

        mid = model_id or src.name
        is_anchor = is_anchor or (mid in self.anchors)
        size_bytes = src.stat().st_size

        # Caching disabled: the caller gets the source path and nothing is
        # copied. A zero budget means "off", not "hold nothing" — see
        # `__init__`.
        if not self.enabled:
            return src

        # 1-3. Cache check, discovery, and headroom reservation under lock
        with self._lock:
            # 1. Fast Cache Hit: check in-memory dictionary first
            if mid in self.entries:
                entry = self.entries[mid]
                ram_p = Path(entry.ram_path)
                if ram_p.exists() and ram_p.stat().st_size == size_bytes:
                    entry.last_used = time.time()
                    entry.is_anchor = entry.is_anchor or is_anchor
                    return ram_p

            target_id = self.aliases.get(mid) or self.aliases.get(src.name)
            if target_id and target_id in self.entries:
                entry = self.entries[target_id]
                ram_p = Path(entry.ram_path)
                if ram_p.exists() and ram_p.stat().st_size == size_bytes:
                    entry.last_used = time.time()
                    entry.is_anchor = entry.is_anchor or is_anchor
                    return ram_p

            # Determine subfolder according to role (ComfyUI extra paths & LLM layout)
            subfolder = (
                "checkpoints"
                if role in ("image", "image_secondary", "checkpoint", "checkpoints")
                else (
                    "loras"
                    if role in ("lora", "loras")
                    else (
                        "vae"
                        if role in ("vae", "vaes")
                        else (
                            "llm"
                            if role in ("rp", "util", "llm")
                            else ("decisions" if role == "decisions" else "")
                        )
                    )
                )
            )
            subfolder_dir = self.ram_dir / subfolder if subfolder else self.ram_dir
            subfolder_dir.mkdir(parents=True, exist_ok=True)

            safe_mid = Path(mid).name
            if not safe_mid or safe_mid in (".", "..") or safe_mid != mid:
                raise ValueError(f"Unsafe model_id path component: {mid!r}")
            dest_filename = f"{safe_mid}_{src.name}" if not src.name.startswith(safe_mid) else src.name
            dest_path = (subfolder_dir / dest_filename).resolve()
            dest_path.relative_to(self.ram_dir.resolve())
            flat_dest_path = (self.ram_dir / dest_filename).resolve()
            flat_dest_path.relative_to(self.ram_dir.resolve())

            # 2. Check if file already exists on disk in subfolder, flat ram_dir, or if src itself is already in RAM cache
            is_src_in_ram = False
            try:
                src.relative_to(self.ram_dir)
                is_src_in_ram = True
            except ValueError:
                if (self.is_shm and str(src).startswith("/dev/shm")) or str(src).startswith(str(self.ram_dir)):
                    is_src_in_ram = True

            candidates_to_check = [dest_path, flat_dest_path, subfolder_dir / src.name, self.ram_dir / src.name]
            if is_src_in_ram:
                candidates_to_check.insert(0, src)

            for existing in candidates_to_check:
                if existing and existing.exists() and existing.is_file():
                    if existing.stat().st_size == size_bytes:
                        existing_entry = CacheEntry(
                            model_id=mid,
                            role=role,
                            source_path=str(src),
                            ram_path=str(existing),
                            size_bytes=size_bytes,
                            is_anchor=is_anchor,
                            last_used=time.time(),
                        )
                        self.entries[mid] = existing_entry
                        self.aliases[src.name] = mid
                        self.aliases[existing.name] = mid
                        if "_" in existing.name:
                            self.aliases[existing.name.split("_", 1)[0]] = mid
                        try:
                            if subfolder and existing.parent == subfolder_dir and not flat_dest_path.exists():
                                flat_dest_path.symlink_to(existing)
                            elif subfolder and existing.parent == self.ram_dir and not dest_path.exists():
                                dest_path.symlink_to(existing)
                        except Exception:
                            pass
                        return existing
                    else:
                        # Stale or truncated file from an interrupted copy. Delete to free space.
                        logger.warning(
                            "ram_cache_removing_truncated",
                            extra={"path": str(existing), "actual_bytes": existing.stat().st_size, "expected_bytes": size_bytes},
                        )
                        try:
                            existing.unlink()
                        except Exception:
                            pass
                        if mid in self.entries and self.entries[mid].ram_path == str(existing):
                            del self.entries[mid]

            # 3. Determine headroom and free up space if needed
            needed = size_bytes

            # Check system available memory to prevent kernel OOM
            _, sys_avail = _get_system_ram_info()
            if sys_avail - needed < self.min_reserve_bytes:
                self.evict_lru(needed + self.min_reserve_bytes)

            if self.current_usage_bytes + needed > self.budget_bytes:
                self.evict_lru(needed)

            # Ensure physical filesystem mount (/dev/shm) has capacity
            ensure_shm_capacity(needed)
            try:
                while shutil.disk_usage(self.ram_dir).free < needed:
                    freed = self.evict_lru(needed)
                    if freed == 0:
                        break
            except Exception:
                pass

            # Abort if physical filesystem space is strictly less than needed to prevent Errno 28
            free_shm = shutil.disk_usage(self.ram_dir).free
            if free_shm < needed:
                raise RuntimeError(
                    f"Insufficient RAM cache space on {self.ram_dir}: needed {needed / (1024**3):.2f} GB, "
                    f"available {free_shm / (1024**3):.2f} GB after evictions."
                )

        # 4. Stream / Copy into RAM cache atomically (OUTSIDE lock so other models can stream concurrently)
        #
        # The temp name is PER-ATTEMPT, not derived from the destination.
        # It used to be `.{dest_filename}.tmp`, which is deterministic — so two
        # callers resolving to the same model (the notebook prewarms with the
        # basename, the agent's /download-model prewarms with the basename)
        # wrote the SAME file concurrently, and the second one's `open(...,
        # "wb")` truncated the file the first was still writing. The published
        # result was an interleaved mess that looked like a valid model.
        tmp_path = subfolder_dir / f".{dest_filename}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"

        start_time = time.time()
        logger.info(
            "ram_cache_prewarming_start",
            extra={
                "model_id": mid,
                "size_mb": round(size_bytes / (1024 * 1024), 1),
                "is_anchor": is_anchor,
            },
        )

        try:
            # Stream with 16MB chunks with live progress tracking (tqdm or interval logger)
            chunk_size = 16 * 1024 * 1024
            copied_bytes = 0
            last_log_time = start_time

            # Try interactive tqdm if available and not explicitly disabled
            pbar = None
            try:
                from tqdm.auto import tqdm
                # In Jupyter/Colab tqdm.auto provides an interactive HTML/widget or clean terminal bar
                pbar = tqdm(
                    total=size_bytes,
                    unit="B",
                    unit_scale=True,
                    unit_divisor=1024,
                    desc=f"🚀 [RAM Cache] {mid[:24]}",
                    dynamic_ncols=True,
                    mininterval=0.4,
                )
            except Exception:
                pbar = None

            with open(src, "rb") as fsrc, open(tmp_path, "wb") as fdst:
                while True:
                    chunk = fsrc.read(chunk_size)
                    if not chunk:
                        break
                    fdst.write(chunk)
                    copied_bytes += len(chunk)
                    if pbar is not None:
                        pbar.update(len(chunk))
                    else:
                        now = time.time()
                        if now - last_log_time >= 3.0 or copied_bytes == size_bytes:
                            pct = (copied_bytes / size_bytes) * 100 if size_bytes else 100
                            cur_elapsed = max(now - start_time, 0.001)
                            speed_mb = (copied_bytes / (1024 * 1024)) / cur_elapsed
                            remaining_bytes = max(size_bytes - copied_bytes, 0)
                            eta_s = (remaining_bytes / (1024 * 1024)) / speed_mb if speed_mb > 0 else 0
                            eta_str = f"{int(eta_s // 60)}m {int(eta_s % 60):02d}s"
                            print(
                                f"  ⚡ [RAM Cache] Pre-warming {mid[:24]}: "
                                f"{copied_bytes / (1024**3):.2f}/{size_bytes / (1024**3):.2f} GB "
                                f"({pct:.1f}%) @ {speed_mb:.1f} MB/s (ETA: {eta_str})",
                                flush=True,
                            )
                            last_log_time = now

            if pbar is not None:
                pbar.close()

            # Evict source model file from Linux page cache immediately
            evict_file_from_page_cache(src)
            import gc
            gc.collect()

            os.replace(tmp_path, dest_path)
        except Exception as exc:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except Exception:
                    pass
            raise RuntimeError(f"Failed to copy {src} to RAM cache {dest_path}: {exc}") from exc

        # Also create symlinks so it's accessible both in subfolder and flat ram_dir
        try:
            if subfolder:
                if not flat_dest_path.exists():
                    flat_dest_path.symlink_to(dest_path)
                clean_sub = subfolder_dir / src.name
                if not clean_sub.exists():
                    clean_sub.symlink_to(dest_path)
        except Exception:
            pass

        elapsed = max(time.time() - start_time, 0.01)
        mb = size_bytes / (1024 * 1024)
        avg_speed = mb / elapsed
        logger.info(
            "ram_cache_prewarmed",
            extra={
                "model_id": mid,
                "size_mb": round(mb, 1),
                "elapsed_s": round(elapsed, 2),
                "speed_mb_s": round(avg_speed, 1),
                "is_anchor": is_anchor,
            },
        )
        print(
            f"  ✅ [RAM Cache] Pre-warmed {mid} ({mb / 1024:.2f} GB) in {elapsed:.1f}s "
            f"({avg_speed:.1f} MB/s)",
            flush=True,
        )

        # 5. Record cache entry under lock
        with self._lock:
            entry = CacheEntry(
                model_id=mid,
                role=role,
                source_path=str(src),
                ram_path=str(dest_path),
                size_bytes=size_bytes,
                is_anchor=is_anchor,
                last_used=time.time(),
            )
            self.entries[mid] = entry
            self.aliases[src.name] = mid
            self.aliases[dest_path.name] = mid
            if "_" in dest_path.name:
                self.aliases[dest_path.name.split("_", 1)[0]] = mid

        drop_page_cache()

        return dest_path

    def ensure_dir_in_ram(
        self,
        source_dir: str,
        model_id: str,
        role: str = "decisions",
        is_anchor: bool = True,
    ) -> Path:
        """Ensure an entire HuggingFace / Laya model directory is synced into RAM (/dev/shm)."""
        src = Path(source_dir).resolve()
        if not src.exists() or not src.is_dir():
            raise FileNotFoundError(f"Source model directory does not exist: {source_dir}")

        subfolder = "decisions" if role == "decisions" else role
        safe_model_id = Path(model_id).name
        if not safe_model_id or safe_model_id in (".", "..") or safe_model_id != model_id:
            raise ValueError(f"Unsafe model_id path component: {model_id!r}")
        dest_dir = (self.ram_dir / subfolder / safe_model_id).resolve()
        dest_dir.relative_to(self.ram_dir.resolve())
        dest_dir.parent.mkdir(parents=True, exist_ok=True)

        total_bytes = sum(f.stat().st_size for f in src.rglob("*") if f.is_file())
        with self._lock:
            if model_id in self.entries and dest_dir.exists():
                cached_bytes = sum(f.stat().st_size for f in dest_dir.rglob("*") if f.is_file())
                if cached_bytes == total_bytes and total_bytes > 0:
                    self.entries[model_id].last_used = time.time()
                    self.entries[model_id].is_anchor = self.entries[model_id].is_anchor or is_anchor
                    return dest_dir

            ensure_shm_capacity(total_bytes)
            if self.current_usage_bytes + total_bytes > self.budget_bytes:
                self.evict_lru(total_bytes)

        # The copy is ATOMIC and VERIFIED.
        #
        # It used to be `shutil.copytree(src, dest_dir, dirs_exist_ok=True)`,
        # which writes IN PLACE and is never checked afterwards. A copy that
        # died halfway (ENOSPC on a 64 MB /dev/shm, EIO on a FUSE source, the
        # process killed) left a partial directory on disk — and the Laya
        # loader's acceptance test was "the directory exists and is
        # non-empty", so the NEXT request loaded the truncated model. It
        # produced either a hard load failure or, worse, confident garbage
        # decisions.
        #
        # So: copy to a sibling temp directory, verify the byte count, then
        # `os.replace` it into place. A reader only ever sees a complete
        # directory.
        staging = dest_dir.parent / f".{dest_dir.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.staging"
        try:
            shutil.copytree(src, staging)
            staged_bytes = sum(f.stat().st_size for f in staging.rglob("*") if f.is_file())
            if staged_bytes != total_bytes:
                raise RuntimeError(
                    f"RAM cache copy of {model_id} is incomplete: "
                    f"{staged_bytes} of {total_bytes} bytes"
                )
            # Replace any previous copy wholesale. `dirs_exist_ok=True` MERGED
            # into the old directory, so files that existed in the cache but
            # not in the source survived — an updated model was served with a
            # mixture of new and old weights.
            if dest_dir.exists():
                stale = dest_dir.parent / f".{dest_dir.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.stale"
                os.replace(dest_dir, stale)
                shutil.rmtree(stale, ignore_errors=True)
            os.replace(staging, dest_dir)
            # Evict source directory files from Linux page cache
            for sf in src.rglob("*"):
                if sf.is_file():
                    evict_file_from_page_cache(sf)
            import gc
            gc.collect()
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise

        with self._lock:
            self.entries[model_id] = CacheEntry(
                model_id=model_id,
                role=role,
                source_path=str(src),
                ram_path=str(dest_dir),
                size_bytes=total_bytes,
                is_anchor=is_anchor,
                last_used=time.time(),
            )
        drop_page_cache()
        return dest_dir

    def prewarm_models(
        self,
        models: List[Dict[str, Any]],
        max_spare_gb: Optional[float] = None,
    ) -> List[str]:
        """Pre-warm anchor models first, then opportunistic secondary models if space permits.

        `models` is an ordered list of dicts:
        [{ "id": "...", "source_path": "...", "role": "rp", "is_anchor": True/False }, ...]
        """
        prewarmed: List[str] = []

        # 1. Anchors first (priority)
        anchors = [m for m in models if m.get("is_anchor")]
        for spec in anchors:
            mid = spec.get("id") or Path(spec["source_path"]).name
            try:
                self.ensure_in_ram(
                    source_path=spec["source_path"],
                    model_id=mid,
                    role=spec.get("role", "anchor"),
                    is_anchor=True,
                )
                prewarmed.append(mid)
            except Exception as exc:
                logger.warning(f"Could not prewarm anchor {mid}: {exc}")

        # 2. Secondary non-anchor models if space allows
        secondaries = [m for m in models if not m.get("is_anchor")]
        spare_limit_bytes = (
            int(max_spare_gb * 1024 * 1024 * 1024)
            if max_spare_gb is not None
            else self.free_budget_bytes
        )

        for spec in secondaries:
            src = Path(spec["source_path"])
            if not src.exists():
                continue
            sz = src.stat().st_size
            if sz <= self.free_budget_bytes and sz <= spare_limit_bytes:
                mid = spec.get("id") or src.name
                try:
                    self.ensure_in_ram(
                        source_path=str(src),
                        model_id=mid,
                        role=spec.get("role", "secondary"),
                        is_anchor=False,
                    )
                    prewarmed.append(mid)
                    spare_limit_bytes -= sz
                except Exception as exc:
                    logger.debug(f"Could not prewarm secondary model {mid}: {exc}")

        return prewarmed

    def get_status(self) -> Dict[str, Any]:
        """Return comprehensive status of RAM cache and system memory."""
        sys_total, sys_avail = _get_system_ram_info()
        with self._lock:
            used = self.current_usage_bytes
            budget = self.budget_bytes

            anchors_list = []
            spare_list = []
            for e in sorted(self.entries.values(), key=lambda x: x.last_used, reverse=True):
                if e.is_anchor:
                    anchors_list.append(e.to_dict())
                else:
                    spare_list.append(e.to_dict())
            anchors_set = list(self.anchors)
            models_cnt = len(self.entries)

        # The REAL capacity of the backing store.
        #
        # The "budget" is a policy number derived from system RAM. The
        # backing store is what the files actually live on, and it is often
        # far smaller: `/dev/shm` is 64 MB in a container with no
        # `shm_size`, and the agent cannot remount it. A budget of 24 GB over
        # a 64 MB filesystem means every model fails to stage, and the
        # failure is invisible without this number.
        try:
            store_total = shutil.disk_usage(self.ram_dir).total
            store_free = shutil.disk_usage(self.ram_dir).free
        except Exception:
            store_total = 0
            store_free = 0

        return {
            "ram_dir": str(self.ram_dir),
            "enabled": self.enabled,
            "budget_bytes": budget,
            "budget_gb": round(budget / (1024 * 1024 * 1024), 2),
            "used_bytes": used,
            "used_gb": round(used / (1024 * 1024 * 1024), 2),
            "free_budget_gb": round(max(0, budget - used) / (1024 * 1024 * 1024), 2),
            "percent_used": round((used / budget) * 100, 1) if budget else 0.0,
            "system_ram": {
                "total_gb": round(sys_total / (1024 * 1024 * 1024), 2),
                "available_gb": round(sys_avail / (1024 * 1024 * 1024), 2),
            },
            # The store the files actually live on, which is NOT the budget.
            "store": {
                "total_gb": round(store_total / (1024 * 1024 * 1024), 2),
                "free_gb": round(store_free / (1024 * 1024 * 1024), 2),
                "path": str(self.ram_dir),
                # A budget the store cannot satisfy is a configuration
                # problem the operator can fix, and it was invisible.
                "budget_exceeds_store": bool(store_total and budget > store_total),
            },
            "anchors": anchors_set,
            "models_count": models_cnt,
            "anchor_models": anchors_list,
            "spare_cached_models": spare_list,
        }


# Global singleton instance
_RAM_MANAGER: Optional[RamModelManager] = None


def get_ram_manager() -> RamModelManager:
    """The shared RAM cache manager.

    The manager is a singleton because the cache is a process-wide resource
    with an eviction policy, and two instances over one directory would
    evict each other's entries.

    It is REBUILT when `RAM_CACHE_DIR` changes. The directory is read from
    the environment, and the environment can change under a long-lived
    process - and it does under a test run, where each test points
    `RAM_CACHE_DIR` at its own temporary directory. With one instance built
    from the FIRST directory it ever saw, every later test looked in the
    wrong place and failed, and the failure depended on which tests had run
    first.
    """
    global _RAM_MANAGER
    wanted = os.environ.get("RAM_CACHE_DIR", "/dev/shm/tnh_ram_cache")
    # `ram_dir` is a Path and `wanted` is a str, so they must be compared as
    # strings: `Path("/tmp/x") != "/tmp/x"` is True, and the manager was
    # therefore rebuilt on EVERY call - which threw away the cache between
    # two requests of the same client (prewarm, then evict, and the evict
    # found nothing).
    if _RAM_MANAGER is None or str(_RAM_MANAGER.ram_dir) != str(wanted):
        _RAM_MANAGER = RamModelManager(ram_dir=wanted)
    return _RAM_MANAGER
