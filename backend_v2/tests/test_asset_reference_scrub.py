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
        (sandbox_dirs["output"] / rel).parent.mkdir(parents=True, exist_ok=True)
        (sandbox_dirs["output"] / rel).write_bytes(b"png")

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

        _soft_delete_assets(rel)
        session.expire_all()

        assert session.get(type(message), message.id).image_path is None

    def test_collection_membership_is_removed(self, session, sandbox_dirs):
        from api.routes.files import _soft_delete_assets
        from core.entities import Collection, CollectionImage

        rel = "default/2026/01/01/tile.png"
        _asset(session, rel, "tile.png")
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

        _soft_delete_assets(deleted_rel)
        session.expire_all()

        chapter = session.get(type(chapter), chapter.id)
        assert chapter.image_paths == [live_rel]

    def test_nothing_matches_is_a_no_op(self, session, sandbox_dirs):
        from api.routes.files import _soft_delete_assets

        _asset(session, "default/unrelated.png", "unrelated.png")
        chapter = _chapter_with_image(session, ["default/unrelated.png"], "st_3")

        _soft_delete_assets("does-not-exist.png")
        session.expire_all()

        assert session.get(type(chapter), chapter.id).image_paths == [
            "default/unrelated.png"
        ]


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

    assert "scrub_deleted_asset_paths" in inspect.getsource(
        files_module._soft_delete_assets
    )
    assert "_soft_delete_assets" in inspect.getsource(files_module._batch_delete_sync)
