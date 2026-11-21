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