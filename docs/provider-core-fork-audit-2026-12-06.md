# Fork audit — provider cores (2026-12-06)

Decision doc from the prune pass. **No code unification is proposed or
started here** — this records what diverges, why, and what (if anything)
should change, for a later decision.

## The three trees

| Tree | Runtime | Deployed as | Consumers |
|---|---|---|---|
| `backend_v2/infrastructure/` | in-process backend (FastAPI host) | Docker `tnhfantasy-backend` | whole API |
| `deployables/provider_worker_core/` | cloud workers (Modal/Beam) | serverless containers, separate dep sets | `beam_app.py`, `models_utils.py`, `workflow_executor.py`, `modal/image/modal_app.py`, `modal/tts/modal_app.py` (8 py files reference it) |
| `remote_agent/provider_core/` | self-hosted agent (Colab/remote) | standalone agent / container | `remote_agent/server.py` (+ 33 py files mention it, incl. backend engines that speak its dialect) |

The fork is **deliberate and documented** in
`deployables/provider_worker_core/__init__.py` and pinned by
`backend_v2/tests/test_provider_core_parity.py`: separate containers,
separate dependency sets, neither imports the other at runtime; shared
*semantics* are pinned by tests, not by shared files. Unifying into one
package would require the deployables to import from `remote_agent/` (or
vice versa) at deploy time — a deployment-shape change, not a cleanup.

## Capability matrix

Similarity is `difflib.SequenceMatcher` over file lines (2026-12-06:
`http_client` backend↔deployables 0.03, backend↔remote 0.06,
deployables↔remote 0.28; `responses` deployables↔remote 0.59;
`logging` backend↔remote 0.04). Low similarity = parallel implementations
of related contracts, not copies.

### `http_client` — three different jobs, one name

| Capability | backend (328L) | deployables (267L) | remote_agent (55L) |
|---|---|---|---|
| Purpose | Outbound client to provider hosts | Worker-side shared client | File-size caps only |
| Known-host token injection (`_ProviderTokenClient`, `published_known_provider_hosts`) | yes | no | no |
| `SharedHttpClient` (pooling + tenacity retry) | no | yes | no (deleted 2026-10-08 per docstring) |
| `get_upload/file_size_cap` | via `services/engines/base.py` | yes | yes (deliberate fork, parity-pinned) |

Verdict: **documented divergence, keep.** The backend module and the worker
modules share only a filename. The one true fork (`get_*_size_cap` in the
two worker copies) already has a parity test after a real drift incident
(`test_provider_core_parity.py:10-15`: raw `int()` vs `cap if cap > 0 else 0`
made `/get-file` return 413 on the documented disable value).

### `responses` — the one true fork

Identical module docstring (the "one response dialect" contract) and the
same envelope keys. Deployables copy is the pre-slimming superset (13
functions: `ok`, `failed`, `outcome`, `files_response`, `files_from`,
`model_file_entries`, `from_upstream`, `retryable_*`, `llm_*`); the remote
copy was cut to what `remote_agent/server.py` imports (4: `_merge`, `ok`,
`failed`, `from_upstream`). Similarity 0.59.

Verdict: **keep both.** The risk is not the fork — it's the *shared four
functions* drifting. `test_provider_core_parity.py` already pins their
output shapes on both copies (`TestResponseHelpersAgree`: ok/failed/
from_upstream envelopes, minimal-payload drops, error adoption); the one
invariant it did not pin — caller extras cannot clobber envelope keys —
was added with this audit (`test_extra_keys_cannot_clobber_the_envelope`).
No unification needed.

### `logging` — unrelated implementations

Backend: 296 lines, structured `structlog`-style renderer, 9 named loggers.
Remote: 23 lines, stdlib `logging` to stdout, one `get_logger`. Similarity
0.04. The remote agent runs standalone (often on Colab); pulling the
backend's logging stack into it would add deps for no behavioral gain.

Verdict: **keep.** Different environments, different needs.

### `memory_snapshot_helper` — exact duplicates

`prestartup_script.py` is byte-identical in `backend_v2/` and
`deployables/modal/image/` (md5-verified 2026-12-06), guarded by
`test_memory_snapshot_drift.py`. This is a ComfyUI custom-node drop-in that
must exist inside the worker image — the copy is the deployment mechanism.

Verdict: **keep**, drift test already pins it.

## Recommendation

1. **Do not unify.** The fork is a deployment constraint, already
   documented and parity-tested. Unification would trade a known, tested
   duplication for a deploy-shape redesign.
2. **Parity coverage extended** (`test_provider_core_parity.py`,
   `TestResponseHelpersAgree`): ok/failed/from_upstream output shapes were
   already pinned on both copies; this audit added the envelope-clobber
   invariant. The drift class that bit once (on `get_file_size_cap`) is
   covered for the remaining shared surface.
3. **Rename nothing.** The shared filenames are confusing only to a reader
   who hasn't seen this table; the docstring pointers already cross-reference
   the twins (`remote_agent/provider_core/http_client.py:30-31`).

## Evidence

- Line counts + similarity ratios measured 2026-12-06 (above).
- Consumer mapping: `provider_worker_core` referenced from 8 py files
  (3 beam + 2 modal apps + tests); `provider_core` from 33.
- `backend_v2/tests/test_provider_core_parity.py:1-22` (fork rationale +
  prior drift incident), `:58+` (cap parity parametrization).
- Zero unreferenced backend prod modules (whole-tree mention scan,
  2026-12-06) — the trees are all load-bearing as-is.
