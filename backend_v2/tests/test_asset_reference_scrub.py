"""Deleting a gallery file must not leave three other tables naming it.

Deleting an image from the gallery soft-deletes its `Asset` row and unlinks the
file, but `StoryChapter.image_paths`, `Message.image_path` and
`CollectionImage.image_filename` also name the same file and nothing touched
them. The chapter's illustration tab, the picture in the chat thread and the
tile in every album kept rendering a broken `<img>` for as long as the row
survived — and the row survives forever, because the soft delete is the delete.

Reported as a carried item in `docs/maintenance/audit-2026-11-29.md` §6.5 and
fixed here.
"""

from datetime import datetime, timezone

import uuid

import pytest


@pytest.fixture(name="sandbox_dirs")
def sandbox_dirs_fixture(tmp_path, monkeypatch):
    """Point the file routes at a temp output/input tree."""
    from api.routes import files as files_module

    output_dir = tmp_path / "output"
    input_dir = tmp_path / "input"
    output_dir.mkdir()
    input_dir.mkdir()
    monkeypatch.setattr(files_module, "OUTPUT_DIR", str(output_dir))
    monkeypatch.setattr(files_module, "INPUT_DIR", str(input_dir))
    return {"output": output_dir, "input": input_dir}


def _write_file(sandbox_dirs, rel: str) -> None:
    """Put real bytes on disk, so "is the file gone?" means what it says."""
    path = sandbox_dirs["output"] / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"png")


def _unlink(sandbox_dirs, rel: str) -> None:
    (sandbox_dirs["output"] / rel).unlink()


def _asset(session, rel: str, filename: str):
    from core.entities import Asset

    asset = Asset(
        relative_path=rel,
        filename=filename,
        workspace="story",
        generated_at=datetime.now(timezone.utc),
    )
    session.add(asset)
    session.commit()
    session.refresh(asset)
    return asset


def _chapter_with_image(session, paths: list[str], story_id: str):
    from core.entities import Story, StoryChapter

    story = Story(id=story_id, title="A Story")
    session.add(story)
    session.commit()
    chapter = StoryChapter(
        id=str(uuid.uuid4()),
        story_id=story.id,
        chapter_number=1,
        title="Chapter One",
        content="",
        image_paths=list(paths),
    )
    session.add(chapter)
    session.commit()
    session.refresh(chapter)
    return chapter


def _message_with_image(session, image_path: str):
    from core.entities import Chat, Message, MessageKind, MessageRole

    chat = Chat(id=str(uuid.uuid4()), name="Scene")
    session.add(chat)
    session.commit()
    message = Message(
        id=str(uuid.uuid4()),
        chat_id=chat.id,
        role=MessageRole.CHAR,
        kind=MessageKind.CHAR,
        content="Look at this.",
        image_path=image_path,
    )
    session.add(message)
    session.commit()
    session.refresh(message)
    return message


class TestDeletingAGalleryFileScrubsItsReferences:
    def test_chapter_illustration_is_dropped_and_others_survive(
        self, session, sandbox_dirs
    ):
        """The gallery deletes by basename; chapters hold the indexed path."""
        from api.routes.files import _soft_delete_assets

        rel = "story/st_1/shot.png"
        kept = "story/st_1/other.png"
        chapter = _chapter_with_image(session, [rel, kept], "st_1")
        _asset(session, rel, "shot.png")
        _write_file(sandbox_dirs, rel)
        # The gallery unlinks the file before it soft-deletes the row; the
        # scrub only runs for rows whose bytes are really gone.
        _unlink(sandbox_dirs, rel)

        # Exactly what the dashboard sends: the bare filename.
        assert _soft_delete_assets("shot.png") == 1
        session.expire_all()

        chapter = session.get(type(chapter), chapter.id)
        assert chapter.image_paths == [kept]

    def test_message_image_is_cleared(self, session, sandbox_dirs):
        from api.routes.files import _soft_delete_assets

        rel = "chat/c_1/reply.png"
        message = _message_with_image(session, rel)
        _asset(session, rel, "reply.png")
        _write_file(sandbox_dirs, rel)
        _unlink(sandbox_dirs, rel)

        _soft_delete_assets(rel)
        session.expire_all()

        assert session.get(type(message), message.id).image_path is None

    def test_collection_membership_is_removed(self, session, sandbox_dirs):
        from api.routes.files import _soft_delete_assets
        from core.entities import Collection, CollectionImage

        rel = "default/2026/01/01/tile.png"
        _asset(session, rel, "tile.png")
        _write_file(sandbox_dirs, rel)
        _unlink(sandbox_dirs, rel)
        album = Collection(id=str(uuid.uuid4()), name="Favourites")
        session.add(album)
        session.commit()
        session.add(CollectionImage(collection_id=album.id, image_filename="tile.png"))
        session.commit()

        _soft_delete_assets(rel)
        session.expire_all()

        remaining = session.exec(
            __import__("sqlmodel").select(CollectionImage).where(
                CollectionImage.collection_id == album.id
            )
        ).all()
        assert remaining == []

    def test_identical_basename_in_another_directory_is_untouched(
        self, session, sandbox_dirs
    ):
        """No `endswith` matching: a same-named file elsewhere keeps its ref."""
        from api.routes.files import _soft_delete_assets

        deleted_rel = "gallery/a/dup.png"
        live_rel = "gallery/b/dup.png"
        chapter = _chapter_with_image(session, [deleted_rel, live_rel], "st_2")
        _asset(session, deleted_rel, "dup.png")
        _write_file(sandbox_dirs, deleted_rel)
        _unlink(sandbox_dirs, deleted_rel)

        _soft_delete_assets(deleted_rel)
        session.expire_all()

        chapter = session.get(type(chapter), chapter.id)
        assert chapter.image_paths == [live_rel]

    def test_nothing_matches_is_a_no_op(self, session, sandbox_dirs):
        from api.routes.files import _soft_delete_assets

        _asset(session, "default/unrelated.png", "unrelated.png")
        chapter = _chapter_with_image(session, ["default/unrelated.png"], "st_3")

        _soft_delete_assets("does-not-exist.png", scrub=False)
        session.expire_all()

        assert session.get(type(chapter), chapter.id).image_paths == [
            "default/unrelated.png"
        ]


    def test_a_surviving_copy_of_the_same_file_keeps_its_references(
        self, session, sandbox_dirs
    ):
        """Deleting one copy must not scrub the copy that is still on disk.

        The gallery deletes by bare basename, and the basename fallback matches
        every row with that `filename` — including the second row the dashboard's
        "Copy Asset" writes under another workspace. Scrubbing those rows'
        references is irreversible and destroys a reference to a live file.
        """
        from api.routes.files import _soft_delete_assets

        gone_rel = "workspace-a/shot.png"
        live_rel = "workspace-b/shot.png"
        chapter = _chapter_with_image(session, [gone_rel, live_rel], "st_4")
        _asset(session, gone_rel, "shot.png")
        _asset(session, live_rel, "shot.png")
        _write_file(sandbox_dirs, gone_rel)
        _write_file(sandbox_dirs, live_rel)
        _unlink(sandbox_dirs, gone_rel)

        # Bare basename: matches both rows.
        _soft_delete_assets("shot.png")
        session.expire_all()

        chapter = session.get(type(chapter), chapter.id)
        assert chapter.image_paths == [live_rel]

    def test_the_album_key_may_be_the_relative_path(self, session, sandbox_dirs):
        """`world_integration_service` writes the relative path, not the name."""
        from api.routes.files import _soft_delete_assets
        from core.entities import Collection, CollectionImage

        rel = "chats/c1/2026/01/01/panel.png"
        _asset(session, rel, "panel.png")
        _write_file(sandbox_dirs, rel)
        _unlink(sandbox_dirs, rel)
        album = Collection(id=str(uuid.uuid4()), name="Aria's Gallery")
        session.add(album)
        session.commit()
        session.add(CollectionImage(collection_id=album.id, image_filename=rel))
        session.commit()

        _soft_delete_assets(rel)
        session.expire_all()

        from sqlmodel import select

        assert session.exec(
            select(CollectionImage).where(CollectionImage.collection_id == album.id)
        ).all() == []

    def test_the_generation_session_count_and_cover_are_recomputed(
        self, session, sandbox_dirs
    ):
        """`SessionRepository` denormalises the count and the cover."""
        from datetime import timedelta

        from api.routes.files import _soft_delete_assets
        from core.entities import Session as GenerationSession, SessionAsset
        from infrastructure.repositories.session_repo import SessionRepository

        base = datetime(2026, 1, 1, tzinfo=timezone.utc)
        first_rel = "gallery/a/first.png"
        second_rel = "gallery/a/second.png"
        first = _asset(session, first_rel, "first.png")
        second = _asset(session, second_rel, "second.png")
        first.generated_at = base
        second.generated_at = base + timedelta(minutes=1)
        session.add(first)
        session.add(second)

        row = GenerationSession(
            id=str(uuid.uuid4()), name="Session", workspace="gallery"
        )
        session.add(row)
        session.commit()
        session.add(SessionAsset(session_id=row.id, asset_id=first.id))
        session.add(SessionAsset(session_id=row.id, asset_id=second.id))
        session.commit()
        SessionRepository(session).recompute_bounds(row)
        session.commit()
        session.refresh(row)
        assert row.image_count == 2
        assert row.thumbnail == first_rel

        _write_file(sandbox_dirs, first_rel)
        _unlink(sandbox_dirs, first_rel)
        _soft_delete_assets(first_rel)
        session.expire_all()

        row = session.get(GenerationSession, row.id)
        assert row.image_count == 1
        # The cover moved off the deleted earliest member.
        assert row.thumbnail == second_rel

    def test_a_non_ascii_filename_matches_through_the_json_encoding(
        self, session, sandbox_dirs
    ):
        """`json.dumps` escapes non-ASCII, so the LIKE prefilter needs both forms."""
        from api.routes.files import _soft_delete_assets

        rel = "gallery/a/café.png"
        chapter = _chapter_with_image(session, [rel], "st_5")
        _asset(session, rel, "café.png")
        _write_file(sandbox_dirs, rel)
        _unlink(sandbox_dirs, rel)

        _soft_delete_assets(rel)
        session.expire_all()

        assert session.get(type(chapter), chapter.id).image_paths == []


class TestBudgetedBatch:
    def test_a_batch_scrubs_once_for_the_whole_batch(self, session, sandbox_dirs):
        """`messages.image_path` has no index: 1,000 items must not mean 1,000 scans."""
        from api.routes.files import _batch_delete_sync
        from unittest.mock import patch

        names = ["one.png", "two.png"]
        chapter = _chapter_with_image(session, names, "st_6")
        for name in names:
            # At the output root, which is where the batch route resolves a bare
            # filename before falling back to the index.
            _asset(session, name, name)
            _write_file(sandbox_dirs, name)

        calls = []
        real = __import__("services.reference_cleanup", fromlist=["scrub_deleted_asset_paths"])
        original = real.scrub_deleted_asset_paths

        def _counting(*args, **kwargs):
            calls.append(args)
            return original(*args, **kwargs)

        with patch.object(real, "scrub_deleted_asset_paths", side_effect=_counting):
            result = _batch_delete_sync("output", names)

        assert result["deleted"] == 2
        assert len(calls) == 1, calls
        session.expire_all()
        # And the collected scrub really ran for both files.
        assert session.get(type(chapter), chapter.id).image_paths == []


class TestSpellings:
    def test_includes_indexed_path_and_bare_name(self):
        from core.entities import Asset
        from services.reference_cleanup import asset_reference_spellings

        asset = Asset(relative_path="story/s/foo.png", filename="foo.png")
        paths, names = asset_reference_spellings("foo.png", [asset])
        assert "story/s/foo.png" in paths
        assert "/story/s/foo.png" in paths
        assert names == {"foo.png"}

    def test_cache_dirs_are_never_the_target(self):
        from services.reference_cleanup import asset_reference_spellings

        paths, names = asset_reference_spellings("", [])
        assert paths == set()
        assert names == set()


def test_every_delete_path_reaches_the_scrub():
    """The scrub lives in the choke point, not in either route.

    `_soft_delete_assets` is the single place that means "this output file is
    gone" — the single-file route, the batch route, the thumbnail self-heal and
    the move that found its source missing all call it. Pinning that keeps a
    future delete path from silently skipping the scrub.
    """
    import inspect

    from api.routes import files as files_module

    soft = inspect.getsource(files_module._soft_delete_assets)
    assert "_scrub_references_safely" in soft
    assert "scrub_deleted_asset_paths" in inspect.getsource(
        files_module._scrub_references_for_rows
    )
    batch = inspect.getsource(files_module._batch_delete_sync)
    # The batch collects and scrubs once, rather than per item.
    assert "scrubbed_into=pending_scrub" in batch
    assert "scrub_deleted_asset_paths" in batch
