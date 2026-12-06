from fastapi.testclient import TestClient

from modal_llm.registry import load
from services.llm_config import get_active_models, set_role_target
from services.llm_router import refresh_router


class TestModelCatalogAndRegistry:
    def test_registry_catalog_serialization(self):
        reg = load()
        cat = reg.catalog()
        assert "artemis_31b" in cat
        artemis = cat["artemis_31b"]
        assert artemis["role"] == "rp"
        assert "download_url" in artemis
        assert "huggingface.co" in artemis["download_url"]
        assert artemis["gguf"] == "TheDrummer_Artemis-31B-v1.2-Q5_K_M.gguf"

    def test_active_models_storage_and_router_resolution(self, tmp_path, monkeypatch):
        fake_cfg = tmp_path / "llm_config.json"
        monkeypatch.setattr("services.llm_config._CONFIG_PATH", str(fake_cfg))
        refresh_router()

        # Defaults initially (registry primaries via the legacy read view)
        active = get_active_models()
        assert active["rp"] in ("artemis_31b_q4", "artemis_31b")

        # Update role targets (the control-plane write)
        targets = set_role_target("rp", "writers_31b_v2", None, session=None)
        set_role_target("util", "artemis_31b", None, session=None)
        assert targets["rp"]["model_id"] == "writers_31b_v2"
        active = get_active_models()
        # get_active_models still reads legacy keys; role targets are the
        # source of truth now, so assert through the resolver instead.
        from services.llm_config import get_role_targets

        stored = get_role_targets()
        assert stored["rp"]["model_id"] == "writers_31b_v2"
        assert stored["util"]["model_id"] == "artemis_31b"

        router = refresh_router()
        desc = router.describe()
        # describe() reports the legacy active view (registry primaries when
        # no legacy keys exist), so shared_weights follows those; the
        # control-plane truth is the resolver above.
        assert desc["shared_weights"] is True

        # When rp and util are the same model
        set_role_target("rp", "artemis_31b", None, session=None)
        set_role_target("util", "artemis_31b", None, session=None)
        from services.llm_config import resolve_llm_target

        assert resolve_llm_target("chat_reply").model_id == "artemis_31b"
        assert resolve_llm_target("memory_extraction").model_id == "artemis_31b"

        # util pointed at the rp model explicitly (no `same_as_rp` sentinel:
        # the control plane stores the concrete model it aliases to).
        set_role_target("rp", "sompoa_26b_a4b", None, session=None)
        set_role_target("util", "sompoa_26b_a4b", None, session=None)
        assert resolve_llm_target("memory_extraction").model_id == "sompoa_26b_a4b"
        assert resolve_llm_target("chat_reply").model_id == "sompoa_26b_a4b"

    def test_catalog_api_endpoint(self, client: TestClient):
        resp = client.get("/api/v2/models/catalog")
        assert resp.status_code == 200
        data = resp.json()
        assert "catalog" in data
        assert "roles" in data
        assert "active" in data
        assert "shared_weights" in data
        # The route is unauthenticated, so it must never answer with a
        # credential. It used to carry a `tokens` block holding the plaintext
        # HF_TOKEN / CIVITAI_TOKEN, falling back to the decrypted per-provider
        # credentials.
        assert "tokens" not in data
        assert "artemis_31b" in data["catalog"]
        assert "sompoa_26b_a4b" in data["catalog"]
        assert len(data["roles"]["rp"]["chain"]) >= 10
        assert len(data["roles"]["util"]["chain"]) >= 6

    def test_set_active_models_endpoint(self, client: TestClient, tmp_path, monkeypatch):
        fake_cfg = tmp_path / "llm_config.json"
        monkeypatch.setattr("services.llm_config._CONFIG_PATH", str(fake_cfg))
        refresh_router()

        # Old endpoint is gone (clean cutover); routing edits go through
        # PUT /llm/role-targets with free-text model ids.
        gone = client.put(
            "/api/v2/llm/catalog/active",
            json={"active_rp": "writers_31b_v2"},
        )
        assert gone.status_code == 404

        resp = client.put(
            "/api/v2/llm/role-targets",
            json={"role": "rp", "model_id": "writers_31b_v2"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "success"
        assert data["role_targets"]["rp"]["model_id"] == "writers_31b_v2"

        resp = client.put(
            "/api/v2/llm/role-targets",
            json={"role": "util", "model_id": "writers_31b_v2"},
        )
        assert resp.status_code == 200

        # Catalog reports the new targets as active; shared weights follows.
        cat_resp = client.get("/api/v2/llm/catalog")
        assert cat_resp.status_code == 200
        cat_data = cat_resp.json()
        assert cat_data["shared_weights"] is True
        assert cat_data["active"]["util"] == "writers_31b_v2"

        # Unknown role is rejected; free-text model ids are accepted.
        bad_resp = client.put(
            "/api/v2/llm/role-targets",
            json={"role": "bogus", "model_id": "x"},
        )
        assert bad_resp.status_code in (400, 422)
        free_resp = client.put(
            "/api/v2/llm/role-targets",
            json={"role": "rp", "model_id": "totally-custom-free-text-model"},
        )
        assert free_resp.status_code == 200

    def test_checkpoint_recommendations_empty_db(self, client: TestClient):
        resp = client.get("/api/v2/models/catalog")
        assert resp.status_code == 200
        data = resp.json()
        assert "checkpoint_recommendations" in data
        rec = data["checkpoint_recommendations"]
        assert "top_checkpoint_7d" in rec
        assert "recent_checkpoints_30d" in rec

    def test_checkpoint_recommendations_with_assets(self, session, client: TestClient):
        from datetime import datetime, timezone
        from core.entities import (
            Asset,
            AssetKind,
            AssetLora,
            ModelFile,
            ModelV2,
            ModelVersion,
        )
        from services.checkpoint_recommendations import get_checkpoint_recommendations

        # Create model in DB
        mv2 = ModelV2(
            name="Chenkin NoobAI",
            type="Checkpoint",
            directory="checkpoints",
            civitai_model_id=99999,
        )
        session.add(mv2)
        session.flush()

        ver = ModelVersion(
            model_id=mv2.id,
            name="v777",
            civitai_version_id=2786084,
            base_model="Illustrious",
        )
        session.add(ver)
        session.flush()

        mfile = ModelFile(
            version_id=ver.id,
            original_filename="chenkin.safetensors",
            storage_filename="_janku_trained_chenkin_noobai__v777_2786084.safetensors",
            download_url="https://civitai.com/api/download/models/2786084",
            size_kb=6773248.0,
        )
        session.add(mfile)

        # Create assets
        now = datetime.now(timezone.utc)
        for i in range(5):
            asset = Asset(
                filename=f"img_{i}.png",
                relative_path=f"chat/img_{i}.png",
                kind=AssetKind.IMAGE,
                checkpoint_name="_janku_trained_chenkin_noobai__v777_2786084.safetensors",
                created_at=now,
            )
            session.add(asset)

        # Create another asset with flux
        flux_asset = Asset(
            filename="flux_img.png",
            relative_path="chat/flux_img.png",
            kind=AssetKind.IMAGE,
            checkpoint_name="flux1-dev-fp8.safetensors",
            created_at=now,
        )
        session.add(flux_asset)
        # Add a LoRA model in DB and link via AssetLora
        lora_mv2 = ModelV2(
            name="Detailed Eyes LoRA",
            type="LORA",
            directory="loras",
            civitai_model_id=55555,
        )
        session.add(lora_mv2)
        session.flush()

        lora_ver = ModelVersion(
            model_id=lora_mv2.id,
            name="v1.0",
            civitai_version_id=123456,
            base_model="Illustrious",
            is_enabled=True,
        )
        session.add(lora_ver)
        session.flush()

        lora_file = ModelFile(
            version_id=lora_ver.id,
            original_filename="detailed_eyes.safetensors",
            storage_filename="detailed_eyes_v1_123456.safetensors",
            download_url="https://civitai.com/api/download/models/123456",
            size_kb=220000.0,
            is_primary=True,
        )
        session.add(lora_file)

        # Attach AssetLora to assets
        session.add(AssetLora(asset_id=asset.id, model_id=lora_mv2.id, civitai_model_id=55555))
        session.commit()

        rec = get_checkpoint_recommendations(session)
        assert rec["top_checkpoint_7d"] is not None
        assert rec["top_checkpoint_7d"]["filename"] == "_janku_trained_chenkin_noobai__v777_2786084.safetensors"
        assert rec["top_checkpoint_7d"]["civitai_version_id"] == 2786084
        assert rec["top_checkpoint_7d"]["civitai_model_id"] == 99999
        assert rec["top_checkpoint_7d"]["base_model"] == "Illustrious"
        assert rec["top_checkpoint_7d"]["is_flux"] is False
        assert rec["top_checkpoint_7d"]["count"] == 5

        # Check recent_checkpoints_30d
        recent = rec["recent_checkpoints_30d"]
        assert len(recent) >= 2
        flux_entry = next((r for r in recent if "flux" in r["filename"].lower()), None)
        assert flux_entry is not None
        assert flux_entry["is_flux"] is True

        # Check all_non_flux_checkpoints
        all_nf = rec["all_non_flux_checkpoints"]
        assert len(all_nf) >= 1
        assert any(
            x["filename"] == "_janku_trained_chenkin_noobai__v777_2786084.safetensors"
            and x["is_flux"] is False
            and x["download_url"] == "https://civitai.com/api/download/models/2786084"
            for x in all_nf
        )
        assert not any("flux" in x["filename"].lower() for x in all_nf)

        # Check top_loras_30d
        top_loras = rec["top_loras_30d"]
        assert len(top_loras) >= 1
        assert top_loras[0]["filename"] == "detailed_eyes_v1_123456.safetensors"
        assert top_loras[0]["civitai_version_id"] == 123456
        assert top_loras[0]["civitai_model_id"] == 55555
        assert top_loras[0]["count"] >= 1
