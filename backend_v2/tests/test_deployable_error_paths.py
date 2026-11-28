"""Error-path regressions in the deployables (audit-2026-10-30c, FP-1/FP-6).

These are AST/source checks on purpose: the deployable modules import
`beta9`/`modal` and cannot be imported inside the backend container, and
`test_deployable_contract.py` pins names and route paths but not behaviour.

FP-1: `_reject` in `deployables/beam/llm_tts_app.py` was a SYNC def whose
body called the async `websocket.send_text` without awaiting it. Every call
site does `await _reject(...)`, so the discarded coroutine made that
`await None` → TypeError: no `{"event":"failed"}` frame was ever delivered on
any error path (auth, cold-start retryable, upstream failure), and the
backend's receive loop — which waits for `completed|failed|cancelled` — lost
the retryable signal.

FP-6: `deployables/modal/tts/modal_app.py` built its `comfy launch` argv as
`--port <p> --cpu 0.0.0.0 --port <p>` in CPU mode: `--cpu` is a flag, so
`0.0.0.0` became an unexpected positional (argparse error → ComfyUI never
starts) and `--listen` was never passed. The sibling launch sites use
`--listen 0.0.0.0 --port <p>` with `--cpu` appended last.
"""
from __future__ import annotations

import ast
from pathlib import Path

from repo_paths import require_repo_root

ROOT = require_repo_root("deployables/beam/llm_tts_app.py")
BEAM_LLM_TTS = ROOT / "deployables/beam/llm_tts_app.py"
MODAL_TTS = ROOT / "deployables/modal/tts/modal_app.py"
MODAL_IMAGE = ROOT / "deployables/modal/image/modal_app.py"
MODAL_LLM = ROOT / "deployables/modal/llm/app.py"
BEAM_APP = ROOT / "deployables/beam/beam_app.py"
BEAM_WORKFLOW = ROOT / "deployables/beam/workflow_executor.py"
REMOTE_AGENT = ROOT / "remote_agent/server.py"


def _parse(path: Path) -> ast.AST:
    return ast.parse(path.read_text(encoding="utf-8"))


def _function(tree: ast.AST, name: str) -> ast.AST:
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    raise AssertionError(f"{name} not found")


def _parent_map(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    parent: dict[ast.AST, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parent[child] = node
    return parent


class TestBeamRejectFrameIsAwaited:
    def test_reject_is_a_coroutine(self):
        tree = _parse(BEAM_LLM_TTS)
        reject = _function(tree, "_reject")
        assert isinstance(reject, ast.AsyncFunctionDef), (
            "_reject must be async: as a sync def its send_text coroutine was "
            "discarded and every `await _reject(...)` raised TypeError, so no "
            "error frame was ever delivered"
        )

    def test_reject_awaits_the_send(self):
        tree = _parse(BEAM_LLM_TTS)
        reject = _function(tree, "_reject")
        awaits = [n for n in ast.walk(reject) if isinstance(n, ast.Await)]
        assert awaits, "_reject never awaits the websocket send"
        sent = [
            n for n in ast.walk(reject)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == "send_text"
        ]
        assert sent, "_reject does not call websocket.send_text"

    def test_every_call_site_awaits_reject(self):
        tree = _parse(BEAM_LLM_TTS)
        parent = _parent_map(tree)
        calls = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_reject"
        ]
        assert len(calls) >= 10, (
            f"only {len(calls)} _reject call sites found; the error paths "
            "moved — re-audit them"
        )
        unawaited = [
            node.lineno for node in calls
            if not isinstance(parent.get(node), ast.Await)
        ]
        assert not unawaited, (
            f"_reject called without await at lines {unawaited}; the frame "
            "would be built and dropped"
        )


class TestModalTtsLaunchArgv:
    def test_cpu_mode_keeps_listen_and_has_no_positional(self):
        source = MODAL_TTS.read_text(encoding="utf-8")
        tree = ast.parse(source)

        launches = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "Popen"
        ]
        assert launches, "comfy launch Popen call not found"
        # The argv is a list expression (+ conditional) inside the Popen call.
        joined = ast.unparse(launches[0])
        assert '"--listen"' in joined or "'--listen'" in joined, (
            "the launch argv no longer passes --listen; CPU mode used to drop "
            "it and hand 0.0.0.0 to --cpu as a positional (argparse error)"
        )
        assert '"--cpu" if GPU_TYPE == "cpu" else "--listen"' not in joined, (
            "the malformed conditional argv is back: --cpu is a flag, so "
            "`--cpu 0.0.0.0` errors and ComfyUI never starts"
        )

class TestStorageRootDeleteGuards:
    """No delete handler may rmtree the storage root.

    `get_safe_path` only proves containment, and the root contains itself: `.`,
    `./` and `models/..` all resolve to the base directory and pass the check.
    `/delete-model` then rmtree()s whatever it was given, so one authenticated
    call could delete every checkpoint and output on the volume. Beam's storage
    app already refused this in `_safe_storage_path`; the Modal image twin and
    the Beam LLM/TTS twin did not.
    """

    def _realpath_guard_lines(self, func: ast.AST) -> list[int]:
        """Line numbers of `realpath(x) == realpath(<...>)` comparisons."""
        lines = []
        for node in ast.walk(func):
            if not isinstance(node, ast.Compare):
                continue
            calls = [
                part
                for part in [node.left, *node.comparators]
                if isinstance(part, ast.Call)
                and (
                    (isinstance(part.func, ast.Name) and part.func.id == "realpath")
                    or (
                        isinstance(part.func, ast.Attribute)
                        and part.func.attr == "realpath"
                    )
                )
            ]
            if len(calls) >= 2:
                lines.append(node.lineno)
        return lines

    def test_modal_image_delete_file_refuses_the_data_root(self):
        tree = _parse(MODAL_IMAGE)
        func = _function(tree, "delete_file")
        assert self._realpath_guard_lines(func), (
            "modal image FileStorage.delete_file has no realpath guard against "
            "/mnt/data; `path: '.'` reaches shutil.rmtree on the whole volume"
        )

    def test_beam_llm_tts_delete_model_refuses_the_models_root(self):
        tree = _parse(BEAM_LLM_TTS)
        func = _function(tree, "delete_model")
        assert self._realpath_guard_lines(func), (
            "beam llm_tts delete_model has no realpath guard against "
            "MODELS_ROOT; `path: '.'` reaches shutil.rmtree on every GGUF"
        )

    def test_beam_storage_reference_guard_still_present(self):
        # The reference implementation the other two were brought up to.
        tree = _parse(BEAM_APP)
        func = _function(tree, "_safe_storage_path")
        assert self._realpath_guard_lines(func)


class TestWorkersDoNotReportEmptySuccess:
    """A completed workflow with nothing collectable must not be a success.

    It used to be: `yield {"status": "success", "images": []}` (image worker) or
    `"outputs": []` (Modal TTS) reached the backend reducer, which marked the job
    COMPLETED at 100%, retried nothing, and called
    `load_balancer.report_success` — a paid job green with no artefact and a
    provider health score improved for producing nothing.
    """

    def test_beam_workflow_executor_guards_the_success_frame(self):
        source = BEAM_WORKFLOW.read_text(encoding="utf-8")
        tree = ast.parse(source)
        target = None
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "execute_comfy_workflow":
                target = node
        assert target is not None, "execute_comfy_workflow not found"
        segment = ast.get_source_segment(source, target) or ""
        success_at = segment.index('"status": "success"')
        assert "if not images_output" in segment[:success_at], (
            "the terminal success frame is not guarded by a non-empty image "
            "check; an empty collection reads as a completed job"
        )

    def test_modal_image_guards_the_success_frame(self):
        source = MODAL_IMAGE.read_text(encoding="utf-8")
        tree = ast.parse(source)
        target = None
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef) and "images_output" in ast.unparse(node):
                target = node
                break
        assert target is not None
        segment = ast.get_source_segment(source, target) or ""
        success_at = segment.index('"status": "success"')
        assert "if not images_output" in segment[:success_at], (
            "modal image worker still yields success with an empty image list"
        )

    def test_modal_tts_guards_the_success_frame(self):
        source = MODAL_TTS.read_text(encoding="utf-8")
        tree = ast.parse(source)
        target = None
        segment = ""
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                candidate = ast.get_source_segment(source, node) or ""
                if '"outputs": outputs' in candidate:
                    target = node
                    segment = candidate
                    break
        assert target is not None, "TTS progress generator not found"
        success_at = segment.index('"status": "success"')
        assert "if not outputs" in segment[:success_at], (
            "modal TTS worker still yields success with an empty output list"
        )

    def test_beam_tts_rejects_an_empty_clip(self):
        # The file existing is not the file having audio in it. A `TTS_COMMAND`
        # that creates the output handle and then produces nothing was answered
        # `completed` with a zero-byte clip.
        source = BEAM_LLM_TTS.read_text(encoding="utf-8")
        tree = ast.parse(source)
        target = None
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "_synthesise":
                target = node
        assert target is not None, "_synthesise not found"
        segment = ast.get_source_segment(source, target) or ""
        assert "if not payload" in segment, (
            "beam TTS checks only that the file exists, not that it has bytes"
        )

    def test_remote_agent_tts_rejects_an_empty_clip(self):
        source = REMOTE_AGENT.read_text(encoding="utf-8")
        assert "os.path.getsize(output_path) == 0" in source, (
            "remote agent TTS checks only existence, not size"
        )


class TestRemoteAgentModelValidationDoesNotFollowSymlinks:
    """A symlink under DATA_ROOT must not be walked into, let alone deleted.

    `_validate_dir` runs on a timer with `delete_invalid=True`. Following links
    made every file beneath a directory symlink validate, and then `os.remove`
    unlinked files outside the storage root; `os.walk` also has no cycle
    detection, so a loop recursed forever.
    """

    def test_validate_dir_walks_without_following_links(self):
        source = REMOTE_AGENT.read_text(encoding="utf-8")
        tree = ast.parse(source)
        target = None
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "_validate_dir":
                target = node
        assert target is not None, "_validate_dir not found"
        segment = ast.get_source_segment(source, target) or ""
        assert "followlinks=True" not in segment, (
            "the model validator follows symlinks and can delete outside DATA_ROOT"
        )


class TestWorkerUploadsPublishAtomically:
    """An interrupted upload may not truncate the file it is replacing.

    Writing at the destination path truncates it first; a request timeout or
    eviction mid-write left a short file with a valid magic-byte header, which
    validation then accepted and the model failed at load. The remote agent's
    /upload-file already writes `<path>.<hex>.uploading`, fsyncs and renames.
    """

    def _assert_atomic(self, path, name: str) -> None:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        target = None
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
                target = node
                break
        assert target is not None, f"{name} not found in {path.name}"
        segment = ast.get_source_segment(source, target) or ""
        assert ".uploading" in segment, f"{path.name}:{name} writes in place"
        assert "os.replace" in segment, f"{path.name}:{name} has no atomic rename"
        assert "fsync" in segment, f"{path.name}:{name} does not fsync before publish"

    def test_beam_storage_upload_is_atomic(self):
        self._assert_atomic(BEAM_APP, "upload_file")

    def test_modal_image_put_file_is_atomic(self):
        self._assert_atomic(MODAL_IMAGE, "put_file")

    def test_modal_tts_put_file_is_atomic(self):
        self._assert_atomic(MODAL_TTS, "put_file")

    def test_modal_llm_put_file_is_atomic(self):
        # The LLM app was the one upload path missed by the pass that hardened
        # the image and TTS twins, so an interrupted GGUF upload could still
        # truncate a model in place.
        self._assert_atomic(MODAL_LLM, "put_file")


class TestImageCollectorsReadVideoOutputs:
    """`VHS_VideoCombine` reports under `gifs`, not `images`.

    The avatar-animation graph's result is a .webp video under `gifs` (and some
    nodes use `videos`). The collectors read `images` only, so a completed
    avatar animation looked like a workflow that produced nothing — and once the
    empty-success guard above landed, it would have been a paid retry loop
    instead.
    """

    def test_beam_collectors_read_gifs_and_videos(self):
        source = BEAM_WORKFLOW.read_text(encoding="utf-8")
        assert source.count('("images", "gifs", "videos")') >= 2, (
            "both beam collectors must read images, gifs and videos"
        )

    def test_modal_image_collector_reads_gifs_and_videos(self):
        source = MODAL_IMAGE.read_text(encoding="utf-8")
        assert '("images", "gifs", "videos")' in source


class TestDeleteModelSweepsSidecarOnlyModels:
    """`/delete-model`'s 404 must mean "nothing to sweep".

    An interrupted delete (or a manual `rm`) can leave `<model>.json`,
    `<model>.preview.png` and `<model>.sha256` behind. The handler answered 404
    before the sweep that removes them, and `/validate-*-models` deliberately
    skips sidecar names, so they were permanent orphans.
    """

    def test_remote_agent_delete_model_considers_sidecars(self):
        source = REMOTE_AGENT.read_text(encoding="utf-8")
        tree = ast.parse(source)
        func = _function(tree, "delete_model")
        segment = ast.get_source_segment(source, func) or ""
        not_found_at = segment.index('"File not found"')
        assert "_sidecar_present" in segment[:not_found_at], (
            "the 404 is decided without looking at the sidecars it would sweep"
        )


class TestSetupModelsReportsSeedFailures:
    """A seed download that failed must not be reported as a clean success."""

    def test_modal_image_setup_models_reports_failures(self):
        source = MODAL_IMAGE.read_text(encoding="utf-8")
        tree = ast.parse(source)
        func = _function(tree, "setup_models")
        segment = ast.get_source_segment(source, func) or ""
        assert "failed.append(" in segment, "a failed seed download is only logged"
        success_at = segment.index('return {"status": "success"')
        assert "if failed:" in segment[:success_at], (
            "setup_models returns success unconditionally"
        )
