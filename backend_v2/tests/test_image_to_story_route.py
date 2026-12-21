"""`POST /api/v2/stories/image-to-story` must leave a story behind.

The route's own docstring and the page that calls it both promise a new Story
with a first chapter ("Story generation started — check your stories"). The
route used to queue an LLM job and return, and *nothing consumed that job*:
`_classify_llm_job_type` has no `image_to_story` branch, so the completion fell
through to `chat_reply`, looked for a `chat_id` in metadata that never had one,
and stored the prose as a job output no reader polls. The user got a queued job
and no story, and the page's `/story/<id>` button was unreachable because no id
was ever set.

These tests pin the contract the page relies on.
"""
import io
import json

from PIL import Image as PILImage
from sqlmodel import select

from core.entities import Story, StoryChapter


PNG = io.BytesIO()
PILImage.new("RGB", (8, 8), (10, 20, 30)).save(PNG, format="PNG")
PNG_BYTES = PNG.getvalue()


def _post(client, **data):
    return client.post(
        "/api/v2/stories/image-to-story",
        files={"image": ("seed.png", PNG_BYTES, "image/png")},
        data={k: v for k, v in data.items() if v},
    )


def test_image_to_story_creates_the_story_and_first_chapter(client, session):
    resp = _post(client, title="From an image", genre="fantasy")
    assert resp.status_code == 200, resp.text
    body = resp.json()

    story_id = body["story_id"]
    assert story_id, "the page navigates to /story/<id>; it needs one back"

    story = session.get(Story, story_id)
    assert story is not None
    assert story.title == "From an image"
    assert story.genre == "fantasy"

    chapters = session.exec(
        select(StoryChapter).where(StoryChapter.story_id == story_id)
    ).all()
    assert len(chapters) == 1, "a story always starts with one writable chapter"
    assert chapters[0].chapter_number == 1

    # The LLM job is still queued — the route's promise is "a story exists now",
    # not "the opening is already written".
    assert body["status"] == "queued"
    assert body["job_id"]


def test_image_to_story_does_not_store_the_upload_on_the_job(client, session):
    """`Job.metadata_` rides every websocket event for the job.

    The original route put a base64 copy of the whole upload in it, so a 10 MB
    image was re-serialised onto every `job.progress` / `job.completed` frame —
    and nothing ever read it back. The job carries the filename, not the bytes.
    """
    from core.entities import Job

    resp = _post(client, title="Big upload")
    assert resp.status_code == 200, resp.text

    job = session.get(Job, resp.json()["job_id"])
    assert job is not None
    blob = job.metadata_ or {}
    assert "image_b64" not in blob
    # And the whole metadata stays small enough to sit on a websocket frame.
    assert len(json.dumps(blob)) < 4096, blob.keys()


def test_image_to_story_titles_an_untitled_story(client, session):
    resp = _post(client)
    assert resp.status_code == 200, resp.text
    story = session.get(Story, resp.json()["story_id"])
    assert story.title == "Untitled Story"


def test_image_to_story_rejects_an_oversized_upload(client):
    # `read_upload_bounded` answers 413 for a body past `MAX_INPUT_SIZE_MB`
    # before any image header is parsed, so the payload does not need to be a
    # real PNG for this assertion.
    oversized = b"x" * (60 * 1024 * 1024)
    resp = client.post(
        "/api/v2/stories/image-to-story",
        files={"image": ("big.png", oversized, "image/png")},
    )
    assert resp.status_code == 400, resp.text
    assert resp.json()["code"] == "UPLOAD_TOO_LARGE"


def test_batch_generate_builds_a_valid_workflow(client, session):
    """The sibling route had the same wrong-kwargs bug, so it 400'd every call.

    `BatchStory.jsx` then waited for a `variants` array that the response never
    carried. This pins the part that is checkable without an LLM: the route must
    reach job submission with a well-formed workflow and return its job id.
    """
    resp = client.post(
        "/api/v2/stories/batch-generate", json={"premise": "A quiet kingdom.", "count": 3}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "queued"
    assert body["count"] == 3

    from core.entities import Job

    job = session.get(Job, body["job_id"])
    assert job is not None
    # `build_llm_workflow` owns `messages`; a workflow without them is what the
    # engines reject.
    assert job.workflow["messages"][0]["role"] == "system"
    assert "3 distinct chapter openings" in job.workflow["messages"][1]["content"]


def test_batch_generate_rejects_an_oversized_count(client):
    resp = client.post(
        "/api/v2/stories/batch-generate", json={"premise": "x", "count": 99}
    )
    assert resp.status_code == 422, resp.text


def test_image_to_story_rejects_a_non_image(client):
    resp = client.post(
        "/api/v2/stories/image-to-story",
        files={"image": ("notes.txt", b"just text", "text/plain")},
    )
    assert resp.status_code == 400, resp.text

# ---------------------------------------------------------------------------
# The two defects a "the route returns 200 now" test would not catch
# ---------------------------------------------------------------------------

def test_the_uploaded_image_reaches_the_model(client, session):
    """Every engine reads only `workflow["messages"]`.

    The first draft of the fix sent two *text* messages and stored the base64 in
    job metadata, so the prose was written from "Describe this image…" with no
    image in it. The user turn must carry the image the way
    `world_onboarding_service` already does for vision.
    """
    from core.entities import Job

    resp = _post(client, prompt="A lighthouse at dusk.")
    assert resp.status_code == 200, resp.text

    job = session.get(Job, resp.json()["job_id"])
    user_turn = job.workflow["messages"][-1]
    assert user_turn["role"] == "user"
    blocks = user_turn["content"]
    assert isinstance(blocks, list), "a multimodal user turn is a list of blocks"
    kinds = [b.get("type") for b in blocks]
    assert "image_url" in kinds, f"no image block: {kinds}"
    assert blocks[kinds.index("image_url")]["image_url"]["url"].startswith("data:image/")
    assert "A lighthouse at dusk." in blocks[kinds.index("text")]["text"]


def test_the_opening_is_written_into_the_chapter_by_the_completion_handler(
    client, session
):
    """`_handle_image_to_story` is the single writer of the chapter prose.

    Without it the job's classification falls to `chat_reply`, which needs a
    `chat_id` this metadata never had, so the paid generation was stored as an
    output nothing reads and the first chapter stayed empty forever.
    """
    import asyncio

    from core.entities import Job, JobStatus, StoryChapter
    from services.job_processing import _classify_llm_job_type
    from services.world_integration_service import _handle_image_to_story

    resp = _post(client, title="From a photo")
    body = resp.json()
    job = session.get(Job, body["job_id"])

    # The classifier must route this to the handler, not to chat_reply.
    assert _classify_llm_job_type(job, {"type": "image_to_story"}) == "image_to_story"

    job.outputs = [{"role": "assistant", "content": "The light came on at six."}]
    job.status = JobStatus.COMPLETED
    session.add(job)
    session.commit()

    job_data = {
        "id": job.id,
        "status": "completed",
        "outputs": job.outputs,
        "metadata": job.metadata_,
    }
    asyncio.run(_handle_image_to_story(job_data, session=session))

    session.expire_all()
    chapter = session.get(StoryChapter, body["chapter_id"]) if "chapter_id" in body else None
    if chapter is None:
        from sqlmodel import select

        chapter = session.exec(
            select(StoryChapter).where(StoryChapter.story_id == body["story_id"])
        ).first()
    assert chapter is not None
    # Exactly once. `append_beat` re-renders `chapter.content` from the beats, so
    # also assigning `content` in the handler wrote the prose twice — a bug the
    # earlier version of this test missed because it only checked containment.
    assert (chapter.content or "").count("The light came on at six.") == 1, chapter.content
    assert len(chapter.beats) == 1, chapter.beats


def test_a_completed_but_unwritten_opening_is_recoverable(client, session):
    """The reconciler must be able to find a lost opening.

    `image_to_story` is in `_RECONCILABLE_EVENT_TYPES` and stamps `source_job_id`
    on the chapter beat, so a JOB_COMPLETED that never reached the handler is a
    hole the sweep can see and repair rather than a paid generation whose prose
    existed nowhere.
    """
    from core.entities import Job, JobStatus
    from services.world_integration_service import (
        _RECONCILABLE_EVENT_TYPES,
        find_lost_chat_artifacts,
    )

    assert "image_to_story" in _RECONCILABLE_EVENT_TYPES

    body = _post(client, title="Recoverable").json()
    job = session.get(Job, body["job_id"])
    job.status = JobStatus.COMPLETED
    job.outputs = [{"role": "assistant", "content": "Recovered prose."}]
    session.add(job)
    session.commit()

    found = find_lost_chat_artifacts(session)
    kinds = [kind for kind, _payload in found if _payload["id"] == job.id]
    assert kinds == ["image_to_story"], f"lost opening not found: {found}"


def test_a_redelivered_completion_does_not_double_the_opening(client, session):
    """The pre-completion path and the event-bus consumer both call the handler.

    Without the `source_job_id` stamp, the second delivery appends the same
    paragraph again — a paid generation appearing twice in the chapter.
    """
    import asyncio

    from core.entities import Job, JobStatus, StoryChapter
    from services.world_integration_service import _handle_image_to_story

    body = _post(client, title="Twice").json()
    job = session.get(Job, body["job_id"])
    job.status = JobStatus.COMPLETED
    job.outputs = [{"role": "assistant", "content": "Only once, please."}]
    session.add(job)
    session.commit()

    job_data = {
        "id": job.id,
        "status": "completed",
        "outputs": job.outputs,
        "metadata": job.metadata_,
    }
    asyncio.run(_handle_image_to_story(job_data, session=session))
    asyncio.run(_handle_image_to_story(job_data, session=session))

    session.expire_all()
    from sqlmodel import select

    chapter = session.exec(
        select(StoryChapter).where(StoryChapter.story_id == body["story_id"])
    ).first()
    assert chapter is not None
    assert (chapter.content or "").count("Only once, please.") == 1, chapter.content
    assert len(chapter.beats) == 1, chapter.beats


# ---------------------------------------------------------------------------
# The real completion path, not the handler in isolation
# ---------------------------------------------------------------------------

def test_finalize_successful_job_completes_an_image_to_story_job(client, session):
    """Drive `finalize_successful_job`, which is what the worker calls.

    Calling `_handle_image_to_story` directly (as the test above does) cannot
    catch the defect this test exists for: `_finalize_llm_job` builds its
    completion event inside a per-type `if/elif` chain, and a type with no
    branch reached the shared tail with `event_extra` unbound — an
    `UnboundLocalError` on a *completed* job, which the runner then marked
    FAILED. The Story was created; the chapter stayed empty; and the reconciler
    could not repair it, because it only looks at COMPLETED jobs.
    """
    import asyncio

    from core.entities import Job, JobStatus, StoryChapter
    from services.job_processing import finalize_successful_job
    from services.job_service import JobService

    body = _post(client, title="Real path").json()
    job = session.get(Job, body["job_id"])

    class _LB:
        async def report_success(self, _pid):
            return None

        async def release_job(self, _pid):
            return None

    # The exact shape a provider returns for an LLM job.
    final_result = {
        "outputs": [{"role": "assistant", "content": "The real opening prose."}],
        "type": "image_to_story",
    }
    asyncio.run(
        finalize_successful_job(
            job=job,
            job_id=job.id,
            job_service=JobService(session),
            load_balancer=_LB(),
            provider_id=None,
            final_result=final_result,
            process_image_background_fn=None,
        )
    )

    session.expire_all()
    refreshed = session.get(Job, job.id)
    assert refreshed.status == JobStatus.COMPLETED, (
        f"job ended {refreshed.status}: {refreshed.error}"
    )

    from sqlmodel import select

    chapter = session.exec(
        select(StoryChapter).where(StoryChapter.story_id == body["story_id"])
    ).first()
    assert chapter is not None
    assert "The real opening prose." in (chapter.content or ""), chapter.content


def test_every_classified_llm_job_type_has_a_completion_branch():
    """The classifier and the finalizer must agree, or a job dies as FAILED.

    `_finalize_llm_job` assigns `event_extra` inside one branch per type and then
    uses it unconditionally. A type the classifier can return but the finalizer
    has no branch for therefore raises `UnboundLocalError` at the end of a
    *successful* generation. That is exactly how `image_to_story` shipped.
    """
    from services.job_processing import (
        _LLM_JOB_TYPES_WITH_EVENT,
        _classify_llm_job_type,
    )

    class _Job:
        def __init__(self, workflow, metadata):
            self.workflow = workflow
            self.metadata_ = metadata

    class _Result(dict):
        pass

    # Every type the classifier can produce, driven through its own evidence.
    cases = {
        "chat_reply": _Job({"type": "chat_reply"}, {"chat_id": "c1"}),
        "story_continue": _Job({"type": "story_continue"}, {"story_id": "s1"}),
        "narrator": _Job({"type": "narrator"}, {"chat_id": "c1"}),
        "suggest_reply": _Job({"type": "suggest_reply"}, {"chat_id": "c1"}),
        "story_parse": _Job({"type": "story_parse"}, {"story_id": "s1"}),
        "story_action": _Job({"type": "story_action"}, {"chat_id": "c1", "source": "chronicle_expand"}),
        "story_compile": _Job({"type": "story_compile"}, {"chat_id": "c1", "source": "chronicle_novelize"}),
        "state_updater": _Job({"type": "state_updater"}, {"chat_id": "c1"}),
        "memory_extraction": _Job({"type": "memory_extraction"}, {"character_id": "x"}),
        "story_illustrate_prompt": _Job(
            {}, {"source": "story_illustrate_prompt"}
        ),
        "impersonation": _Job({}, {"is_impersonation": True}),
        "image_to_story": _Job({"type": "image_to_story"}, {"chapter_id": "ch1"}),
    }
    for expected, job in cases.items():
        actual = _classify_llm_job_type(job, _Result())
        assert actual == expected, f"{expected}: classified as {actual}"
        assert actual in _LLM_JOB_TYPES_WITH_EVENT, (
            f"{actual} has no completion branch; a completed job would raise"
        )


def test_the_event_payload_does_not_carry_the_uploaded_image(client, session):
    """`update_job` ships the whole job dict on every progress frame.

    The route keeps the image out of `metadata`, but the multimodal turn lives
    in `workflow["messages"]` — which `_job_to_dict` always included. A 10 MB
    photo therefore rode every `job.progress` and `job.completed` frame of the
    job it belonged to. `_job_to_dict` now drops `messages` when one of them
    contains a `data:` URI.
    """
    from core.entities import Job
    from services.job_service import JobService

    body = _post(client, title="Payload").json()
    job = session.get(Job, body["job_id"])

    payload = JobService(session)._job_to_dict(job)
    assert "messages" not in payload["workflow"], (
        "the event payload carries the base64 image"
    )
    # The rest of the workflow still travels: the consumers read `type` and
    # `story_id` from it.
    assert payload["workflow"]["type"] == "image_to_story"
    # And a single GET still returns the whole thing for debugging.
    full = JobService(session)._job_to_dict(job)
    assert "workflow" in full
