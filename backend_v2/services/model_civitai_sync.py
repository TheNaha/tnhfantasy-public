from typing import Any

from sqlmodel import Session

from core.entities import ModelFile, ModelVersion
from infrastructure.db_executor import run_db
from infrastructure.logging import get_logger
from infrastructure.repositories.model_repo_v2 import ModelRepositoryV2
from services.model_downloader import ModelDownloader

logger = get_logger("model_civitai_sync")


class ModelCivitaiSyncService:
    """
    Handles CivitAI metadata importing/parsing logic for the model service.
    """

    def __init__(
        self,
        session: Session,
        repo: ModelRepositoryV2 | None = None,
        downloader: ModelDownloader | None = None,
    ):
        self.session = session
        self.repo = repo or ModelRepositoryV2(session)
        self.downloader = downloader or ModelDownloader(session, self.repo)

    async def add_model_from_civitai(
        self,
        civitai_data: dict[str, Any],
        selected_version_ids: list[int]
    ) -> dict[str, Any]:
        """
        Add a model from CivitAI with selected versions.

        Args:
            civitai_data: Full CivitAI API response
            selected_version_ids: List of CivitAI version IDs to include

        Returns:
            Created model as dict
        """
        # Check if model already exists
        civitai_id = civitai_data.get("id")
        if civitai_id:
            try:
                from services.external_model_service import ExternalModelService
                external = ExternalModelService()
                for version_data in civitai_data.get("modelVersions", []):
                    vid = version_data.get("id")
                    if vid in selected_version_ids and len(version_data.get("images", [])) < 5:
                        comm_images = await external.get_civitai_community_images(civitai_id, vid, limit=10)
                        if comm_images:
                            existing_urls = {img.get("url") for img in version_data.get("images", [])}
                            for ci in comm_images:
                                if ci.get("url") and ci.get("url") not in existing_urls:
                                    version_data.setdefault("images", []).append({
                                        "url": ci["url"],
                                        "width": ci.get("width"),
                                        "height": ci.get("height"),
                                        "hash": ci.get("hash"),
                                        "type": ci.get("type", "image"),
                                        "nsfwLevel": ci.get("browsingLevel", 1),
                                        "hasMeta": bool(ci.get("meta")),
                                        "hasPositivePrompt": bool(ci.get("meta", {}).get("prompt") if ci.get("meta") else False),
                                    })
                                    existing_urls.add(ci["url"])
            except Exception as exc:
                logger.debug("community_images_enrich_failed", error=str(exc))

        existing = self.repo.get_model_by_civitai_id(civitai_id)
        if existing:
            # Add new versions to existing model
            added_versions = self.repo.add_versions_to_model(
                model=existing,
                civitai_data=civitai_data,
                selected_version_ids=selected_version_ids
            )

            if added_versions:
                # Trigger download for only the new versions (not all versions)
                new_version_ids = [v.id for v in added_versions]
                await self.downloader.trigger_download_to_providers(
                    existing.id, version_ids=new_version_ids
                )

            result = self.repo.model_to_dict(existing)
            result["added_versions"] = len(added_versions)
            return result

        model = self.repo.create_model_with_versions(
            civitai_data=civitai_data,
            selected_version_ids=selected_version_ids
        )

        # Trigger immediate download to all enabled providers
        await self.downloader.trigger_download_to_providers(model.id)

        # Auto-download Flux dependencies if this is a Flux model
        await self.downloader.check_and_trigger_dependencies(civitai_data=civitai_data)

        return self.repo.model_to_dict(model)

    async def autopopulate_model(self, model_id: str, target_civitai_id: int | None = None) -> dict[str, Any]:
        import json

        from sqlmodel import select

        from core.entities import ModelImage, ModelTag
        from services.external_model_service import ExternalModelService

        # Leading read offloaded (2026-12-10 B-40a). The merge loop below
        # interleaves DB writes with awaited community-image fetches on the
        # same session, so it stays inline — splitting it is a restructure
        # (audit §6, same class as N-2).
        model = await run_db(self.repo.get_model, model_id)
        if not model:
            raise ValueError("Model not found")

        civitai_data = None
        # One service instance for every CivitAI lookup below. It used to be
        # constructed inside each `if`, so the community-images call at the end
        # of this function (reached whenever `model.civitai_model_id` is set by
        # the scored-search fallback) dereferenced an unbound local and raised
        # UnboundLocalError, swallowed at debug — community images never enriched.
        external = ExternalModelService()

        if target_civitai_id:
            try:
                civitai_data = await external.get_civitai_model(target_civitai_id)
            except Exception as exc:
                logger.warning("civitai_fetch_failed", civitai_id=target_civitai_id, error=str(exc))

        if not civitai_data and model.civitai_model_id:
            try:
                civitai_data = await external.get_civitai_model(model.civitai_model_id)
            except Exception as exc:
                logger.warning("civitai_fetch_failed", civitai_id=model.civitai_model_id, error=str(exc))

        if not civitai_data:
            scored = await self._search_civitai_scored(model)
            if not scored:
                raise ValueError(f"No match found on CivitAI for '{model.name}'")
            civitai_data = scored[0][1]

        # Update model-level fields
        model.civitai_model_id = civitai_data.get("id")
        model.nsfw = civitai_data.get("nsfw", False)
        model.nsfw_level = civitai_data.get("nsfwLevel", 3 if model.nsfw else 1)
        model.source = civitai_data.get("source", "civitai")
        model.type = civitai_data.get("type", model.type)
        
        if civitai_data.get("name"):
            model.name = civitai_data.get("name")

        # Update description (always replace "Auto-discovered" stubs)
        new_desc = civitai_data.get("description", "")
        if new_desc and (not model.description or "Auto-discovered" in model.description):
            model.description = new_desc

        # Update creator
        creator = civitai_data.get("creator", {})
        if creator:
            model.creator_username = creator.get("username", model.creator_username)
            model.creator_image = creator.get("image", model.creator_image)

        # Update stats
        stats = civitai_data.get("stats", {})
        if stats:
            model.stats_downloads = stats.get("downloadCount", model.stats_downloads)
            model.stats_thumbs_up = stats.get("thumbsUpCount", model.stats_thumbs_up)
            model.stats_thumbs_down = stats.get("thumbsDownCount", model.stats_thumbs_down)
            model.stats_comments = stats.get("commentCount", model.stats_comments)

        # Update tags
        civitai_tags = civitai_data.get("tags", [])
        if civitai_tags:
            existing_tags = self.session.exec(
                select(ModelTag).where(ModelTag.model_id == model.id)
            ).all()
            existing_tag_set = {t.tag for t in existing_tags}
            for tag_name in civitai_tags:
                if tag_name and tag_name not in existing_tag_set:
                    existing_tag_set.add(tag_name)
                    self.session.add(ModelTag(model_id=model.id, tag=tag_name))

        # Update versions — match by civitai_id or name, create new versions for unmatched
        if civitai_data.get("modelVersions"):
            local_versions = self.repo.get_versions_for_model(model.id)
            civitai_versions = civitai_data["modelVersions"]

            # Pre-fetch existing files and images to avoid N+1 queries
            local_version_ids = [lv.id for lv in local_versions]
            existing_files_by_version = {}
            existing_images_by_version = {}
            if local_version_ids:
                all_existing_files = self.session.exec(
                    select(ModelFile).where(ModelFile.version_id.in_(local_version_ids))
                ).all()
                for ef in all_existing_files:
                    existing_files_by_version.setdefault(ef.version_id, []).append(ef)
                    
                all_existing_images = self.session.exec(
                    select(ModelImage).where(ModelImage.version_id.in_(local_version_ids))
                ).all()
                for img in all_existing_images:
                    existing_images_by_version.setdefault(img.version_id, []).append(img)


            civitai_by_id = {lv.civitai_version_id: lv for lv in local_versions if lv.civitai_version_id}
            civitai_by_name = {lv.name.lower(): lv for lv in local_versions}
            # The auto-discovered placeholder version. It is *adopted* by the
            # first CivitAI version that has no other match, so its ModelFiles
            # stay attached to a version that is actually linked — creating a
            # second version instead left the files stranded on an unlinked
            # "v1.0" next to an identical, empty, linked one.
            unlinked_v1 = next((lv for lv in local_versions if lv.name == "v1.0" and not lv.civitai_version_id), None)

            for civitai_version in civitai_versions:
                civ_id = civitai_version.get("id")
                civ_name = civitai_version.get("name", "").lower()

                matched_version = civitai_by_id.get(civ_id) or civitai_by_name.get(civ_name)
                if matched_version is None and unlinked_v1 is not None:
                    matched_version = unlinked_v1
                    unlinked_v1 = None

                if matched_version is None:
                    new_version = ModelVersion(
                        model_id=model.id,
                        name=civitai_version.get("name", "v1.0"),
                        civitai_version_id=civitai_version.get("id"),
                        base_model=civitai_version.get("baseModel", "Unknown"),
                        base_model_type="Standard",
                        description=civitai_version.get("description", ""),
                        trained_words=json.dumps(civitai_version.get("trainedWords", [])),
                        is_enabled=True,
                        is_default=len(local_versions) == 0,
                    )
                    self.session.add(new_version)
                    self.session.flush()
                    matched_version = new_version
                    local_versions.append(new_version)

                matched_version.civitai_version_id = civitai_version.get("id")

                # Update file metadata from CivitAI data (size, download_url)
                civitai_files = civitai_version.get("files", [])
                if civitai_files:
                    primary_civitai = next((f for f in civitai_files if f.get("primary")), civitai_files[0])
                    civitai_size_kb = primary_civitai.get("sizeKB")
                    civitai_download_url = primary_civitai.get("downloadUrl")
                    existing_files = existing_files_by_version.get(matched_version.id, [])
                    for ef in existing_files:
                        changed = False
                        if civitai_size_kb is not None and (not ef.size_kb or ef.size_kb == 0):
                            ef.size_kb = float(civitai_size_kb)
                            changed = True
                        if civitai_download_url and not ef.download_url:
                            ef.download_url = civitai_download_url
                            changed = True
                        if changed:
                            self.session.add(ef)

                if "Auto-discovered" in (matched_version.description or ""):
                    matched_version.description = civitai_version.get("description", matched_version.description)

                matched_version.base_model = civitai_version.get("baseModel", matched_version.base_model)

                trained = civitai_version.get("trainedWords", [])
                if trained:
                    matched_version.trained_words = json.dumps(trained)

                images = civitai_version.get("images", [])
                existing_images = existing_images_by_version.get(matched_version.id, [])

                if len(images) < 5 and model.civitai_model_id:
                    try:
                        comm_images = await external.get_civitai_community_images(model.civitai_model_id, civ_id, limit=12)
                        if comm_images:
                            known_urls = {img.get("url") for img in images}
                            for ci in comm_images:
                                if ci.get("url") and ci.get("url") not in known_urls:
                                    images.append({
                                        "url": ci["url"],
                                        "width": ci.get("width"),
                                        "height": ci.get("height"),
                                        "hash": ci.get("hash"),
                                        "type": ci.get("type", "image"),
                                        "nsfwLevel": ci.get("browsingLevel", 1),
                                        "hasMeta": bool(ci.get("meta")),
                                        "hasPositivePrompt": bool(ci.get("meta", {}).get("prompt") if ci.get("meta") else False),
                                    })
                                    known_urls.add(ci["url"])
                    except Exception as exc:
                        logger.debug("autopopulate_community_images_failed", error=str(exc))

                if images:
                    existing_urls = {img.url for img in existing_images}
                    for i, image_data in enumerate(images[:20]):
                        img_url = image_data.get("url")
                        if not img_url or img_url in existing_urls:
                            continue
                        img_nsfw = image_data.get("nsfw", "None")
                        img_nsfw_level = image_data.get("nsfwLevel")
                        if img_nsfw_level is not None:
                            resolved_nsfw_level = img_nsfw_level
                        else:
                            resolved_nsfw_level = 3 if img_nsfw else 1
                        img = ModelImage(
                            version_id=matched_version.id,
                            url=img_url,
                            width=image_data.get("width"),
                            height=image_data.get("height"),
                            blurhash=image_data.get("hash"),
                            type=image_data.get("type", "image"),
                            nsfw_level=resolved_nsfw_level,
                            has_meta=image_data.get("hasMeta", False),
                            has_positive_prompt=image_data.get("hasPositivePrompt", False),
                            sort_order=i,
                        )
                        self.session.add(img)
                        existing_urls.add(img_url)

        self.session.commit()
        return self.repo.model_to_dict(model)

    def _extract_civitai_id_from_files(self, model) -> int | None:
        """Extract a CivitAI model ID from model version file names.
        
        Many auto-discovered models have filenames ending with _<civitai_id>
        (e.g. my_model_v1_413394.safetensors). This extracts that ID.
        """
        import re

        from sqlmodel import select

        files = self.session.exec(
            select(ModelFile).where(
                ModelFile.version_id.in_(
                    select(ModelVersion.id).where(ModelVersion.model_id == model.id)
                )
            )
        ).all()

        for f in files:
            name = f.original_filename or f.storage_filename or ""
            base = name.rsplit(".", 1)[0]
            m = re.search(r'_(\d{6,})$', base)
            if m:
                return int(m.group(1))
        return None

    def _compute_token_overlap_score(self, a: str, b: str) -> int:
        """Compute a 0-100 score based on token overlap ratio, 
        giving higher weight to matching tokens.
        """
        if not a or not b:
            return 0
            
        import re
        a_clean = re.sub(r'[_\-.]', ' ', a.lower())
        b_clean = re.sub(r'[_\-.]', ' ', b.lower())
        
        a_tokens = set(a_clean.split())
        b_tokens = set(b_clean.split())
        if not a_tokens or not b_tokens:
            return 0
        intersection = a_tokens & b_tokens
        union = a_tokens | b_tokens
        jaccard = len(intersection) / len(union)
        return int(jaccard * 100)

    async def _search_civitai_scored(self, model) -> list:
        """Search CivitAI for a model and return scored candidates.
        
        Returns a list of (score, item_dict) tuples sorted by score descending.
        Uses 4-stage search with token-overlap scoring.
        Stage 1: Direct CivitAI ID lookup from filename embedded IDs
        Stage 2: Filtered search (by type + query)
        Stage 3: Unfiltered search
        Stage 4: Raw filename-based search
        """

        from services.external_model_service import ExternalModelService
        external = ExternalModelService()

        search_query = self._clean_search_query(model.name)
        all_items = []
        seen_ids = set()
        exact_match_id = None

        # Stage 0: Hash lookup. The query is a pure read chunk inside an
        # async method whose awaits are HTTP — offloaded so a slow hash
        # scan doesn't block the event loop (2026-12-10 B-40a).
        file_hashes = await run_db(self._model_file_hashes, model.id)

        for file_hash in file_hashes:
            if not file_hash:
                continue
            try:
                version_data = await external.get_civitai_model_version_by_hash(file_hash)
                if version_data:
                    model_id = version_data.get("modelId")
                    if model_id:
                        model_data = await external.get_civitai_model(model_id)
                        if model_data and model_data.get("id") not in seen_ids:
                            all_items.append(model_data)
                            seen_ids.add(model_data.get("id"))
                            exact_match_id = model_data.get("id")
                            break # Found exact hash match, stop hashing!
            except Exception as exc:
                logger.debug("civitai_hash_lookup_failed", error=str(exc))

        # Stage 1: Direct ID lookup from filenames (fastest path)
        # Note: Users often name files with CivitAI Version IDs, not Model IDs
        extracted_id = await run_db(self._extract_civitai_id_from_files, model)
        if extracted_id:
            # First try as a version ID
            try:
                version_data = await external.get_civitai_model_version(extracted_id)
                model_id = version_data.get("modelId")
                if model_id:
                    model_data = await external.get_civitai_model(model_id)
                    if model_data and model_data.get("id") not in seen_ids:
                        all_items.append(model_data)
                        seen_ids.add(model_data.get("id"))
                        exact_match_id = model_data.get("id")
            except Exception as exc:
                logger.debug("civitai_version_lookup_failed", extracted_id=extracted_id, error=str(exc))
            
            # Fallback: Try as a model ID if version lookup failed
            if not exact_match_id:
                try:
                    model_data = await external.get_civitai_model(extracted_id)
                    if model_data and model_data.get("id") not in seen_ids:
                        all_items.append(model_data)
                        seen_ids.add(model_data.get("id"))
                        exact_match_id = model_data.get("id")
                except Exception as exc:
                    logger.debug("civitai_model_id_lookup_failed", extracted_id=extracted_id, error=str(exc))

        import asyncio

        # Stage 2: Filtered search (by type + cleaned query)
        search_kwargs = {"query": search_query, "limit": 10}
        if model.type and model.type.lower() not in ("other", "unknown"):
            search_kwargs["types"] = model.type
        elif model.directory and model.directory not in ("other", "unknown"):
            from services.model_reconciliation import _DIRECTORY_TO_MODEL_TYPE
            mapped_type = _DIRECTORY_TO_MODEL_TYPE.get(model.directory, "Checkpoint")
            if mapped_type != "Other":
                search_kwargs["types"] = mapped_type

        if exact_match_id:
            await asyncio.sleep(0.5)

        try:
            result = await external.search_civitai(**search_kwargs)
            for item in result.get("items", []):
                if item.get("id") not in seen_ids:
                    all_items.append(item)
                    seen_ids.add(item.get("id"))
        except Exception as exc:
            logger.debug("civitai_search_failed", query=search_query, error=str(exc))

        # Stop early if we have enough candidates (5+)
        if len(all_items) < 5:
            await asyncio.sleep(0.5)
            # Stage 3: Unfiltered search (broader)
            try:
                result = await external.search_civitai(query=search_query, limit=10)
                for item in result.get("items", []):
                    if item.get("id") not in seen_ids:
                        all_items.append(item)
                        seen_ids.add(item.get("id"))
            except Exception as exc:
                logger.debug("civitai_search_failed", query=search_query, error=str(exc))

        if len(all_items) < 5:
            await asyncio.sleep(0.5)
            # Stage 4: Progressive fallback - first 3 words
            tokens = search_query.split()
            if len(tokens) > 3:
                progressive_query = " ".join(tokens[:3])
                try:
                    result = await external.search_civitai(query=progressive_query, limit=10)
                    for item in result.get("items", []):
                        if item.get("id") not in seen_ids:
                            all_items.append(item)
                            seen_ids.add(item.get("id"))
                except Exception as exc:
                    logger.debug("civitai_search_failed", query=progressive_query, error=str(exc))

        if len(all_items) < 5:
            await asyncio.sleep(0.5)
            # Stage 5: Progressive fallback - first 2 words
            tokens = search_query.split()
            if len(tokens) > 2:
                progressive_query = " ".join(tokens[:2])
                try:
                    result = await external.search_civitai(query=progressive_query, limit=10)
                    for item in result.get("items", []):
                        if item.get("id") not in seen_ids:
                            all_items.append(item)
                            seen_ids.add(item.get("id"))
                except Exception as exc:
                    logger.debug("civitai_search_failed", query=progressive_query, error=str(exc))

        if not all_items:
            return []

        # Score all candidates using token overlap
        lower_name = model.name.lower()
        scored = []
        for item in all_items:
            item_id = item.get("id")
            if exact_match_id and item_id == exact_match_id:
                scored.append((100, item))
                continue
                
            item_name = (item.get("name") or "").lower()
            score = self._compute_token_overlap_score(lower_name, item_name)
            if score == 0:
                continue
            scored.append((score, item))

        scored.sort(key=lambda x: -x[0])
        return scored

    def _model_file_hashes(self, model_id: int) -> list:
        """Sync read chunk for `_search_civitai_scored` stage 0 (via run_db)."""
        from sqlmodel import select

        return self.session.exec(
            select(ModelFile.hash_sha256).where(
                ModelFile.version_id.in_(select(ModelVersion.id).where(ModelVersion.model_id == model_id)),
                ModelFile.hash_sha256 != None
            )
        ).all()

    def _model_filenames(self, model_id: int) -> list[str]:
        """Sync read chunk for `search_civitai_candidates` (via run_db)."""
        from sqlmodel import select

        files = self.session.exec(
            select(ModelFile).where(
                ModelFile.version_id.in_(select(ModelVersion.id).where(ModelVersion.model_id == model_id))
            )
        ).all()
        return [f.original_filename or f.storage_filename or "" for f in files]

    async def search_civitai_candidates(self, model_id: str) -> dict:
        """Search CivitAI for candidates matching an auto-discovered model.
        
        Returns model info and scored candidates without enriching the model.
        This is used by the frontend AutopopulateSelector to let users pick.
        """
        # Read chunks offloaded (2026-12-10 B-40a): repo.get_model and the
        # filename gather are sync DB work inside an async method.
        model = await run_db(self.repo.get_model, model_id)
        if not model:
            raise ValueError("Model not found")
        raw_filenames = await run_db(self._model_filenames, model.id)

        scored = await self._search_civitai_scored(model)

        def match_label(score: int) -> str:
            if score >= 100:
                return "Exact match"
            elif score >= 60:
                return "Close match"
            elif score >= 30:
                return "Partial match"
            elif score > 0:
                return "Weak match"
            return "No match"

        candidates = []
        for score, item in scored:
            candidates.append({
                "score": score,
                "score_percent": score,
                "match_label": match_label(score),
                "civitai_model": item,
            })

        return {
            "model_id": str(model.id),
            "model_name": model.name,
            "model_type": model.type,
            "model_directory": model.directory,
            "model_description": model.description,
            "raw_filenames": raw_filenames,
            "search_query": self._clean_search_query(model.name),
            "candidates": candidates,
            "total_candidates": len(candidates),
            "source": "civitai",
        }

    @staticmethod
    def _clean_search_query(name: str) -> str:
        """Clean a display name for CivitAI search by removing noise tokens."""
        import re
        q = name
        
        # 1. Strip known file extensions
        q = re.sub(r'\.(safetensors|ckpt|pt|bin|yaml|json|txt)$', '', q, flags=re.IGNORECASE)
        
        # 2. Strip CivitAI IDs at the end (e.g. _123456 or -123456)
        q = re.sub(r'[_\-]\d{4,8}$', '', q)
        
        # 3. Strip stuff in parentheses or brackets
        q = re.sub(r'\([^)]*\)', '', q)
        q = re.sub(r'\[[^]]*\]', '', q)
        
        # 4. Strip version numbers (e.g. v1.5, v2)
        q = re.sub(r'[_\-\s]*v\d+(\.\d+)*[\w]*', ' ', q, flags=re.IGNORECASE)
        
        # 5. Strip common noise words
        q = re.sub(r'\b(pruned|fp16|fp32|safetensors|ckpt|emaonly|fix|lora|lycoris)\b', ' ', q, flags=re.IGNORECASE)
        
        # 6. Replace underscores and hyphens with spaces
        q = re.sub(r'[_\-.]', ' ', q)
        
        # 7. Collapse spaces
        q = re.sub(r'\s+', ' ', q).strip()
        
        return q
