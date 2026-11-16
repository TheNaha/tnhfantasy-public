import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.repo_paths import require_repo_root

# Ensure remote_agent is on sys.path. `parents[2]` is only the checkout root when
# pytest runs from a checkout; compose mounts backend_v2 at /app and the repo at
# /comfyui, where it is `/` — so this module used to die at collection inside
# the documented container runner.
REMOTE_AGENT_DIR = require_repo_root("remote_agent/ram_manager.py") / "remote_agent"
if str(REMOTE_AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(REMOTE_AGENT_DIR))

from ram_manager import RamModelManager


@pytest.fixture
def temp_env(tmp_path):
    ram_dir = tmp_path / "shm"
    ram_dir.mkdir()
    source_dir = tmp_path / "models"
    source_dir.mkdir()
    return ram_dir, source_dir


def test_ram_manager_init_and_cache(temp_env):
    ram_dir, source_dir = temp_env
    # 10 MB budget
    mgr = RamModelManager(ram_dir=str(ram_dir), budget_gb=0.01, min_system_reserve_gb=0.0)
    assert mgr.budget_bytes == int(0.01 * 1024 * 1024 * 1024)

    # Create dummy model file (1MB)
    m1 = source_dir / "artemis.gguf"
    m1.write_bytes(b"A" * (1024 * 1024))

    # Pre-warm into RAM
    ram_path = mgr.ensure_in_ram(str(m1), model_id="artemis", role="rp", is_anchor=True)
    assert ram_path.exists()
    assert ram_path.stat().st_size == 1024 * 1024
    assert mgr.is_cached("artemis")
    assert "artemis" in mgr.entries
    entry = mgr.entries["artemis"]
    assert entry.is_anchor is True
    assert entry.role == "rp"

    # Cache hit returns immediately
    mtime_before = entry.last_used
    time.sleep(0.01)
    ram_path2 = mgr.ensure_in_ram(str(m1), model_id="artemis")
    assert ram_path2 == ram_path
    assert mgr.entries["artemis"].last_used >= mtime_before


def test_ram_manager_anchor_protection_and_lru_eviction(temp_env):
    ram_dir, source_dir = temp_env
    # Small budget: 3 MB
    mgr = RamModelManager(ram_dir=str(ram_dir), budget_gb=3 / 1024, min_system_reserve_gb=0.0)

    # 1. Anchor model (1MB)
    m_anchor = source_dir / "anchor_rp.gguf"
    m_anchor.write_bytes(b"R" * (1024 * 1024))
    mgr.set_anchors(["anchor_rp"])
    mgr.ensure_in_ram(str(m_anchor), model_id="anchor_rp", role="rp", is_anchor=True)

    # 2. Secondary model 1 (1MB)
    m_sec1 = source_dir / "illustrious.safetensors"
    m_sec1.write_bytes(b"I" * (1024 * 1024))
    mgr.ensure_in_ram(str(m_sec1), model_id="illustrious", role="image", is_anchor=False)

    # 3. Secondary model 2 (1MB)
    time.sleep(0.01)
    m_sec2 = source_dir / "lora_detail.safetensors"
    m_sec2.write_bytes(b"L" * (1024 * 1024))
    mgr.ensure_in_ram(str(m_sec2), model_id="lora_detail", role="lora", is_anchor=False)

    # Currently 3MB used (anchor_rp, illustrious, lora_detail)
    assert mgr.current_usage_bytes == 3 * 1024 * 1024
    assert mgr.is_cached("anchor_rp")
    assert mgr.is_cached("illustrious")
    assert mgr.is_cached("lora_detail")

    # 4. Add Secondary model 3 (1MB) -> exceeds 3MB budget!
    # LRU should evict illustrious (oldest secondary), but NOT anchor_rp!
    time.sleep(0.01)
    m_sec3 = source_dir / "lora_style.safetensors"
    m_sec3.write_bytes(b"S" * (1024 * 1024))
    mgr.ensure_in_ram(str(m_sec3), model_id="lora_style", role="lora", is_anchor=False)

    # Anchor must still be cached!
    assert mgr.is_cached("anchor_rp")
    # Oldest secondary (illustrious) should have been evicted
    assert not mgr.is_cached("illustrious")
    # Newest models remain
    assert mgr.is_cached("lora_detail")
    assert mgr.is_cached("lora_style")


def test_ram_manager_explicit_eviction(temp_env):
    ram_dir, source_dir = temp_env
    mgr = RamModelManager(ram_dir=str(ram_dir), budget_gb=0.05, min_system_reserve_gb=0.0)

    m = source_dir / "temp_model.safetensors"
    m.write_bytes(b"T" * (512 * 1024))
    mgr.ensure_in_ram(str(m), model_id="temp_model", role="image", is_anchor=True)

    # Attempt evicting anchor without force -> False
    assert mgr.evict_model("temp_model", force=False) is False
    assert mgr.is_cached("temp_model")

    # Evict with force -> True
    assert mgr.evict_model("temp_model", force=True) is True
    assert not mgr.is_cached("temp_model")


def test_ram_manager_opportunistic_prewarming(temp_env):
    ram_dir, source_dir = temp_env
    # 5 MB budget
    mgr = RamModelManager(ram_dir=str(ram_dir), budget_gb=5 / 1024, min_system_reserve_gb=0.0)

    m1 = source_dir / "rp.gguf"
    m1.write_bytes(b"1" * (1024 * 1024))
    m2 = source_dir / "util.gguf"
    m2.write_bytes(b"2" * (1024 * 1024))
    m3 = source_dir / "image.safetensors"
    m3.write_bytes(b"3" * (1024 * 1024))
    m4 = source_dir / "lora1.safetensors"
    m4.write_bytes(b"4" * (1024 * 1024))
    m5 = source_dir / "lora2.safetensors"
    m5.write_bytes(b"5" * (2 * 1024 * 1024))  # 2MB -> would exceed remaining budget

    specs = [
        {"id": "rp", "source_path": str(m1), "role": "rp", "is_anchor": True},
        {"id": "util", "source_path": str(m2), "role": "util", "is_anchor": True},
        {"id": "image", "source_path": str(m3), "role": "image", "is_anchor": True},
        {"id": "lora1", "source_path": str(m4), "role": "lora", "is_anchor": False},
        {"id": "lora2", "source_path": str(m5), "role": "lora", "is_anchor": False},
    ]

    prewarmed = mgr.prewarm_models(specs)
    # All 3 anchors should be prewarmed (total 3MB)
    assert "rp" in prewarmed
    assert "util" in prewarmed
    assert "image" in prewarmed
    # lora1 (1MB) fits within remaining 2MB spare limit
    assert "lora1" in prewarmed
    # lora2 (2MB) does not fit (only 1MB left)
    assert "lora2" not in prewarmed

    status = mgr.get_status()
    assert status["models_count"] == 4
    assert len(status["anchor_models"]) == 3
    assert len(status["spare_cached_models"]) == 1
    assert status["used_bytes"] == 4 * 1024 * 1024


def test_server_ram_cache_api(monkeypatch, tmp_path):
    # `monkeypatch.setenv`, not `os.environ[...]`: a direct assignment is NOT
    # undone at the end of the test, so `RAM_CACHE_DIR` kept pointing at a
    # tmp_path that was deleted with the test — and every later test that
    # resolved a model path saw a cache directory that no longer existed.
    # That surfaced as three order-dependent failures in
    # `test_vram_manager_and_arbiter.py`, which passes in isolation.
    monkeypatch.setenv("REMOTE_AGENT_TOKEN", "test-token")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("RAM_CACHE_DIR", str(tmp_path / "shm"))

    # Import server
    import server

    monkeypatch.setattr(server, "TOKEN", "test-token")
    client = TestClient(server.app)
    headers = {"Authorization": "Bearer test-token"}

    # 1. GET /ram-cache/status
    res = client.get("/ram-cache/status", headers=headers)
    assert res.status_code == 200
    data = res.json()
    assert "budget_gb" in data
    assert "percent_used" in data

    # 2. POST /ram-cache/prewarm
    m_file = tmp_path / "test_model.gguf"
    m_file.write_bytes(b"X" * (1024 * 1024))

    prewarm_payload = {
        "anchors": ["test_anchor"],
        "models": [
            {
                "id": "test_anchor",
                "source_path": str(m_file),
                "role": "rp",
                "is_anchor": True,
            }
        ],
    }
    res_pw = client.post("/ram-cache/prewarm", json=prewarm_payload, headers=headers)
    assert res_pw.status_code == 200
    pw_data = res_pw.json()
    assert pw_data["ok"] is True
    assert "test_anchor" in pw_data["prewarmed"]
    assert pw_data["status"]["models_count"] >= 1

    # 3. POST /ram-cache/evict (force=True)
    res_ev = client.post("/ram-cache/evict", json={"model_id": "test_anchor", "force": True}, headers=headers)
    assert res_ev.status_code == 200
    assert res_ev.json()["ok"] is True


def test_ram_manager_truncated_file_cleanup(temp_env):
    ram_dir, source_dir = temp_env
    mgr = RamModelManager(ram_dir=str(ram_dir), budget_gb=0.05, min_system_reserve_gb=0.0)

    # Full source model (2MB)
    m_src = source_dir / "artemis.gguf"
    m_src.write_bytes(b"A" * (2 * 1024 * 1024))

    # Simulate an incomplete/truncated file in RAM cache (1MB instead of 2MB)
    trunc = ram_dir / "artemis_artemis.gguf"
    trunc.write_bytes(b"A" * (1024 * 1024))

    assert trunc.exists()
    assert trunc.stat().st_size == 1024 * 1024

    # ensure_in_ram should detect size mismatch, remove the truncated file, and copy the full file
    res_path = mgr.ensure_in_ram(str(m_src), model_id="artemis", role="rp", is_anchor=True)
    assert res_path.exists()
    assert res_path.stat().st_size == 2 * 1024 * 1024
    assert mgr.is_cached("artemis")
    assert mgr.entries["artemis"].size_bytes == 2 * 1024 * 1024


def test_ram_manager_insufficient_space(temp_env, monkeypatch):
    import shutil
    ram_dir, source_dir = temp_env
    mgr = RamModelManager(ram_dir=str(ram_dir), budget_gb=0.1, min_system_reserve_gb=0.0)

    m_src = source_dir / "huge_model.gguf"
    m_src.write_bytes(b"H" * (5 * 1024 * 1024))

    # Monkeypatch shutil.disk_usage to simulate a full /dev/shm (only 1MB free)
    from collections import namedtuple
    Usage = namedtuple("Usage", ["total", "used", "free"])
    monkeypatch.setattr(shutil, "disk_usage", lambda path: Usage(total=10 * 1024 * 1024, used=9 * 1024 * 1024, free=1024 * 1024))

    with pytest.raises(RuntimeError) as exc_info:
        mgr.ensure_in_ram(str(m_src), model_id="huge_model", role="rp", is_anchor=True)
    assert "Insufficient RAM cache space" in str(exc_info.value)


def test_ram_manager_nvme_backing_and_in_place_registration(tmp_path):
    nvme_dir = tmp_path / "nvme_cache"
    nvme_dir.mkdir()

    mgr = RamModelManager(ram_dir=str(nvme_dir))
    assert mgr.is_shm is False
    assert mgr.budget_bytes > 0

    # Create file directly inside nvme_dir (e.g. downloaded directly from CivitAI)
    direct_file = nvme_dir / "checkpoints" / "illustrious_v1.safetensors"
    direct_file.parent.mkdir(parents=True, exist_ok=True)
    direct_file.write_bytes(b"I" * (2 * 1024 * 1024))

    # ensure_in_ram on file already in ram_dir should register in-place
    res_path = mgr.ensure_in_ram(str(direct_file), model_id="illustrious_v1", role="image", is_anchor=True)
    assert res_path == direct_file
    assert mgr.is_cached("illustrious_v1")
    assert mgr.entries["illustrious_v1"].ram_path == str(direct_file)
    assert mgr.entries["illustrious_v1"].is_anchor is True


def test_ram_manager_rejects_unsafe_model_id_traversal(temp_env):
    ram_dir, source_dir = temp_env
    mgr = RamModelManager(ram_dir=str(ram_dir))
    src = source_dir / "model.gguf"
    src.write_bytes(b"X" * 1024)

    with pytest.raises(ValueError, match="Unsafe model_id"):
        mgr.ensure_in_ram(str(src), model_id="../escape", role="rp")

    sub = source_dir / "laya_dir"
    sub.mkdir()
    (sub / "weights.bin").write_bytes(b"Y" * 1024)
    with pytest.raises(ValueError, match="Unsafe model_id"):
        mgr.ensure_dir_in_ram(str(sub), model_id="../../escape", role="decisions")


def test_evict_lru_stops_once_enough_is_freed(temp_env):
    """Evict only the LRU prefix that makes room — no extra victims.

    `evict_lru` used to re-stat every cached file on each loop iteration
    (`current_usage_bytes` is a stat sweep), so evicting one victim cost a
    full directory walk. The measurement is now taken once and decremented;
    this pins the resulting eviction set so the optimisation cannot quietly
    over- or under-evict.
    """
    ram_dir, source_dir = temp_env
    # 3 MB budget.
    mgr = RamModelManager(ram_dir=str(ram_dir), budget_gb=3 / 1024, min_system_reserve_gb=0.0)

    for name in ("oldest", "middle", "newest"):
        src = source_dir / f"{name}.safetensors"
        src.write_bytes(b"M" * (1024 * 1024))
        time.sleep(0.01)
        mgr.ensure_in_ram(str(src), model_id=name, role="image", is_anchor=False)

    assert mgr.current_usage_bytes == 3 * 1024 * 1024

    # 1 MB needed: 3 MB used + 1 MB needed > 3 MB budget, so exactly one
    # victim (the oldest) has to go.
    freed = mgr.evict_lru(1024 * 1024)

    assert freed == 1024 * 1024
    assert not mgr.is_cached("oldest")
    assert mgr.is_cached("middle")
    assert mgr.is_cached("newest")
    assert mgr.current_usage_bytes == 2 * 1024 * 1024


def test_rescan_registers_the_real_file_not_its_alias_symlink(temp_env):
    """Eviction must delete the copy, not just the name pointing at it.

    The cache keeps the real file in the role subfolder and exposes it through
    a flat symlink (`ram_dir/<name>`) and one beside the source name. A rescan
    dedupes by inode, so whichever path it met first won — and `rglob` usually
    meets the link first. Evicting then unlinked the link, reported the bytes,
    and left the real copy resident: `/dev/shm` filled up while the manager
    reported an empty cache.
    """
    ram_dir, source_dir = temp_env
    real = ram_dir / "checkpoints" / "illustrious_v1.safetensors"
    real.parent.mkdir(parents=True)
    real.write_bytes(b"I" * (1024 * 1024))
    flat_alias = ram_dir / "illustrious_v1.safetensors"
    flat_alias.symlink_to(real)
    sub_alias = real.parent / "illustrious.safetensors"
    sub_alias.symlink_to(real)

    mgr = RamModelManager(ram_dir=str(ram_dir), budget_gb=4 / 1024, min_system_reserve_gb=0.0)
    mgr._rescan_ram_dir()

    entry = mgr.entries["illustrious_v1.safetensors"]
    assert not Path(entry.ram_path).is_symlink(), "the cache registered the alias, not the copy"
    assert Path(entry.ram_path) == real

    # Ask for more than the budget so the single entry has to go.
    freed = mgr.evict_lru(4096 * 1024 * 1024)

    assert freed == 1024 * 1024
    assert not real.exists(), "the real copy is still resident"
    assert mgr.current_usage_bytes == 0
    # The aliases are gone too: a dangling symlink would block `ensure_in_ram`
    # from recreating it, leaving a cached model that ComfyUI cannot see.
    assert not flat_alias.is_symlink()
    assert not sub_alias.is_symlink()


def test_rescan_maps_active_ids_to_the_registrys_filenames(tmp_path, monkeypatch):
    """`ACTIVE_UTIL_MODEL` is a model id; the file is its registry GGUF name.

    Role inference compared the raw id against the filename, which never matches
    (`gemma3_12b_heretic_util` vs `gemma-3-12b-it-heretic-Q5_K_M.gguf`), so the
    util entry stayed `llm` and `/resolve?role=util` fell through to the rp
    weights. The registry is the id->filename map.
    """
    ram_dir = tmp_path / "shm_roles"
    ram_dir.mkdir()
    util_file = "gemma-3-12b-it-heretic-Q5_K_M.gguf"
    rp_file = "TheDrummer_Artemis-31B-v1.2-Q4_K_M.gguf"
    (ram_dir / util_file).write_bytes(b"u")
    (ram_dir / rp_file).write_bytes(b"r")
    monkeypatch.setenv("ACTIVE_RP_MODEL", "artemis_31b_q4")
    monkeypatch.setenv("ACTIVE_UTIL_MODEL", "gemma3_12b_heretic_util")

    mgr = RamModelManager(ram_dir=str(ram_dir), budget_gb=1.0, min_system_reserve_gb=0.0)

    assert mgr.entries[util_file].role == "util"
    assert mgr.entries[rp_file].role == "rp"
    assert mgr.aliases.get("util") == util_file
    assert mgr.aliases.get("rp") == rp_file
