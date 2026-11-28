import os
import zipfile
from core.entities import StoryChapter
from services.comic_exporter import (
    _assemble_and_write_outputs,
    _write_html_reader,
    split_chapter_into_panels,
)


def test_write_html_reader_handles_empty_page_paths(tmp_path):
    out_dir = str(tmp_path)
    manifest = {"title": "Test Comic", "chapter_number": 1}
    html_path = _write_html_reader(out_dir, [], manifest)

    assert os.path.exists(html_path)
    with open(html_path, "r", encoding="utf-8") as f:
        content = f.read()
    assert "<span id=\"pageTotal\">0</span>" in content
    assert "<div id=\"reader\">" in content


def test_write_html_reader_with_pages(tmp_path):
    out_dir = str(tmp_path)
    page1 = os.path.join(out_dir, "page_001.png")
    with open(page1, "w") as f:
        f.write("mock")

    manifest = {"title": "Test Chapter", "chapter_number": 1}
    html_path = _write_html_reader(out_dir, [page1], manifest)

    assert os.path.exists(html_path)
    with open(html_path, "r", encoding="utf-8") as f:
        content = f.read()
    # The page is embedded, so the file renders after being saved on its own.
    assert "data:image/png;base64," in content
    assert "<span id=\"pageTotal\">1</span>" in content


def test_assemble_and_write_outputs(tmp_path):
    out_dir = str(tmp_path)
    chapter = StoryChapter(
        id="ch_1",
        story_id="st_1",
        title="Chapter One",
        chapter_number=1,
        content="Panel one text.\n\nPanel two text.",
    )
    panels = split_chapter_into_panels(chapter, {})
    assert len(panels) >= 1

    page_paths, manifest, cbz_path, html_path = _assemble_and_write_outputs(
        panels=panels,
        output_dir=out_dir,
        chapter=chapter,
        story_id="st_1",
        user_id="user_1",
    )

    assert len(page_paths) == len(panels)
    assert os.path.exists(cbz_path)
    assert os.path.exists(html_path)
    assert os.path.exists(os.path.join(out_dir, "comic.yaml"))

    # Verify CBZ archive contents
    with zipfile.ZipFile(cbz_path, "r") as zf:
        namelist = zf.namelist()
        assert "comic.yaml" in namelist
        assert len(namelist) >= 2  # At least comic.yaml and one page


def test_wait_for_image_job_treats_a_missing_job_as_a_failed_panel():
    """`JobService.get_job` raises; the panel wait must catch it.

    It used to guard with `if not job` against a function that never returns
    None, so a deleted or expired panel job propagated out of the gather and
    failed the entire chapter export instead of one placeholder page.
    """
    import asyncio

    from core.exceptions import NotFoundError
    from services.comic_exporter import _wait_for_image_job

    class _MissingJobs:
        async def get_job(self, job_id):
            raise NotFoundError("Job", job_id)

    assert asyncio.run(
        _wait_for_image_job(_MissingJobs(), "gone", timeout_seconds=1)
    ) is None


def test_one_failing_panel_does_not_fail_the_export(monkeypatch):
    """A panel whose wait raises is skipped; the others still get their art."""
    import asyncio
    from types import SimpleNamespace

    import config as app_config
    from services import comic_exporter

    spec = SimpleNamespace(
        prompt="p",
        negative_prompt="n",
        composition=SimpleNamespace(width=832, height=1216),
        sampler=SimpleNamespace(steps=20, seed=0),
    )
    monkeypatch.setattr(comic_exporter, "_panel_spec", lambda *a, **k: spec)
    monkeypatch.setattr(comic_exporter, "validate_scene_spec", lambda s: [])
    monkeypatch.setattr(comic_exporter, "apply_scene_spec_limits", lambda s: s)

    created = []

    async def _submit(session, **kwargs):
        job_id = f"job-{len(created)}"
        created.append(job_id)
        return SimpleNamespace(id=job_id)

    async def _wait(job_service, job_id, timeout_seconds=0):
        if job_id == "job-0":
            raise RuntimeError("provider exploded")
        # `build_job_outputs` keeps `filename` bare and pairs it with a
        # `relative_path` under OUTPUT_DIR; the page path has to be the file.
        return [{"filename": f"{job_id}.png", "relative_path": f"u/main/{job_id}.png"}]

    monkeypatch.setattr(comic_exporter, "submit_image_job", _submit)
    monkeypatch.setattr(comic_exporter, "_wait_for_image_job", _wait)

    panels = [
        {"index": 1, "panel_type": "wide", "characters": [], "prompt": "a"},
        {"index": 2, "panel_type": "wide", "characters": [], "prompt": "b"},
    ]
    result = asyncio.run(
        comic_exporter._generate_panel_images(
            session=None,
            job_service=None,
            panels=panels,
            characters_by_id={},
            checkpoint="c",
            story_id="s",
            chapter_id="ch",
            user_id="u",
        )
    )

    assert result[0].get("image_path") is None
    assert result[1]["image_path"] == os.path.join(
        str(app_config.settings.output_dir), "u/main/job-1.png"
    )


def test_cancellation_propagates_out_of_the_panel_gather(monkeypatch):
    """A client disconnect must stop the export, not run page assembly.

    `return_exceptions=True` collected the child `CancelledError` as a result and
    the export carried on for a request nobody was waiting for.
    """
    import asyncio
    from types import SimpleNamespace

    from services import comic_exporter

    spec = SimpleNamespace(
        prompt="p",
        negative_prompt="n",
        composition=SimpleNamespace(width=832, height=1216),
        sampler=SimpleNamespace(steps=20, seed=0),
    )
    monkeypatch.setattr(comic_exporter, "_panel_spec", lambda *a, **k: spec)
    monkeypatch.setattr(comic_exporter, "validate_scene_spec", lambda s: [])
    monkeypatch.setattr(comic_exporter, "apply_scene_spec_limits", lambda s: s)

    async def _submit(session, **kwargs):
        return SimpleNamespace(id="job-0")

    async def _cancelled(job_service, job_id, timeout_seconds=0):
        raise asyncio.CancelledError()

    monkeypatch.setattr(comic_exporter, "submit_image_job", _submit)
    monkeypatch.setattr(comic_exporter, "_wait_for_image_job", _cancelled)

    import pytest

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            comic_exporter._generate_panel_images(
                session=None,
                job_service=None,
                panels=[{"index": 1, "panel_type": "wide", "characters": [], "prompt": "a"}],
                characters_by_id={},
                checkpoint="c",
                story_id="s",
                chapter_id="ch",
                user_id="u",
            )
        )


def test_register_comic_assets_uses_the_sync_reconciler(tmp_path, monkeypatch):
    """`reconcile_asset` is a plain `def` with no `chapter_id` parameter.

    The export used to `await` it with that keyword, so every comic export
    generated all of its panels and then failed at the last step with a
    `TypeError`, after the image jobs had been billed.
    """
    from services import comic_exporter

    page = tmp_path / "page_0001.png"
    page.write_bytes(b"not a real png, only existence is checked")

    calls = []

    def _reconcile(session, path, **kwargs):
        calls.append((session, path, kwargs))

    monkeypatch.setattr(comic_exporter, "reconcile_asset", _reconcile)

    comic_exporter._register_comic_assets("sess", str(tmp_path), [str(page)], "u1", "st1")

    assert len(calls) == 1
    session, path, kwargs = calls[0]
    assert session == "sess"
    assert path == str(page)
    assert "chapter_id" not in kwargs, "Asset has no chapter_id; the call must not carry one"
    assert kwargs["story_id"] == "st1"
    assert kwargs["workspace"] == comic_exporter.COMICS_WORKSPACE
    assert kwargs["output_dir"] == str(tmp_path)


def test_export_comic_chapter_registers_assets_and_reports_relative_paths(
    session, tmp_path, monkeypatch
):
    """The whole export must survive its last step and index against OUTPUT_DIR.

    Regression for two defects: the `await reconcile_asset(...)` TypeError that
    failed every export after all panels were generated, and the asset index
    being written relative to the chapter folder (so every page's gallery URL
    pointed inside `pages/` instead of the output tree).
    """
    import asyncio

    import config as app_config
    from sqlmodel import select

    from core.entities import Asset, Story, StoryChapter
    from services import comic_exporter

    monkeypatch.setattr(app_config.settings, "output_dir", str(tmp_path))

    story = Story(title="Comic Source")
    session.add(story)
    session.commit()
    session.refresh(story)

    chapter = StoryChapter(
        story_id=story.id,
        chapter_number=1,
        title="Chapter One",
        content="The gate opens.\n\nA rider waits beyond it.",
    )
    session.add(chapter)
    session.commit()
    session.refresh(chapter)

    async def _fake_panels(session, job_service, panels, characters_by_id, **kwargs):
        return panels

    monkeypatch.setattr(comic_exporter, "_generate_panel_images", _fake_panels)

    result = asyncio.run(
        comic_exporter.export_comic_chapter(
            session, story_id=story.id, chapter_id=chapter.id, user_id="u1"
        )
    )

    assert result["page_count"] >= 1
    assert result["cbz_relative_path"].startswith("u1/comics/")
    assert result["cbz_relative_path"].endswith("/story.cbz")
    assert result["html_relative_path"].endswith("/reader.html")

    assets = session.exec(select(Asset)).all()
    assert assets, "the comic pages were never indexed"
    assert all(a.relative_path.startswith("u1/comics/") for a in assets), (
        "assets were indexed relative to the chapter folder, not the output root"
    )
    assert all(a.story_id == story.id for a in assets)


class TestPanelImagePath:
    """A completed panel must resolve to a real file under OUTPUT_DIR.

    `build_job_outputs` stores `filename` as a bare basename, so using it as the
    page path made the CBZ contain only comic.yaml, the reader embed nothing and
    the asset index skip every page.
    """

    def test_relative_path_is_resolved_against_the_output_root(self, tmp_path):
        from services.comic_exporter import _panel_image_path

        output = {
            "type": "image",
            "filename": "panel_0001.png",
            "subfolder": "u1/main/2026/11/28",
            "relative_path": "u1/main/2026/11/28/panel_0001.png",
            "path": "/somewhere/else/panel_0001.png",
        }
        resolved = _panel_image_path(output, str(tmp_path))

        assert resolved == os.path.join(str(tmp_path), "u1/main/2026/11/28/panel_0001.png")
        assert os.path.isabs(resolved)

    def test_absolute_path_is_kept(self, tmp_path):
        from services.comic_exporter import _panel_image_path

        absolute = str(tmp_path / "a.png")
        assert _panel_image_path({"filename": "a.png", "path": absolute}, "/out") == absolute

    def test_bare_filename_still_resolves_under_the_root(self, tmp_path):
        from services.comic_exporter import _panel_image_path

        assert _panel_image_path({"filename": "a.png"}, str(tmp_path)) == os.path.join(
            str(tmp_path), "a.png"
        )

    def test_missing_path_is_none(self):
        from services.comic_exporter import _panel_image_path

        assert _panel_image_path({}, "/out") is None

    def test_relative_path_cannot_climb_out_of_the_output_root(self, tmp_path):
        """A worker-supplied relative path is untrusted input on a file we open.

        A plain `os.path.join` accepted `../../etc/passwd` and embedded it in the
        CBZ/reader.
        """
        from services.comic_exporter import _panel_image_path

        assert _panel_image_path({"relative_path": "../../etc/passwd"}, str(tmp_path)) is None


def test_panels_are_not_enqueued_twice():
    """`submit_image_job` already enqueues; a second enqueue duplicated the job.

    In SQLite/in-process mode the queue payload is the job id, so two workers
    could claim the same panel and both pass the PENDING guard.
    """
    from services import comic_exporter

    assert not hasattr(comic_exporter, "queue_manager"), (
        "comic panels are enqueued a second time after submit_image_job already "
        "created and enqueued the job"
    )
