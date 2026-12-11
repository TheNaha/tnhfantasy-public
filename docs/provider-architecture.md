# Where the provider code lives

Four trees run code that talks to a GPU. They used to be one, got split apart,
and were not fully re-described when they were — so the fastest way to find
something is to know which tree you are in.

| Tree | Runs where | Imported by the backend? | Deployed how |
| --- | --- | --- | --- |
| `backend_v2/services/engines/` | **in-process**, in the backend container | yes — this *is* the backend's provider layer | nothing to deploy |
| `deployables/` | on **Modal** and **Beam** | never | `bash scripts/deploy.sh <target>` |
| `deployables/modal/llm/` | on **Modal** (llama.cpp) | never | `bash scripts/deploy.sh llm` |
| `backend_v2/modal_llm/` | nowhere — it is the **shared registry** | yes (`llm_router`); `remote_agent/` reads its `models.json` for the model catalogue | not a deployable |
| `remote_agent/` | on **your own** Docker host | never | `docker compose` in that directory |

## The rule that explains the layout

**The backend never imports a deployable, and a deployable never imports the
backend.** Everything crossing that line crosses it over the network.

That is why `deployables/` and `remote_agent/` are not packages, why nothing in
`backend_v2/` imports them at runtime, and why each deployable resolves its own
imports from the repo root at import time instead of assuming a sibling package.
The contract tests (`tests/test_deployable_contract.py`,
`tests/test_provider_core_parity.py`) do read both trees — statically, by AST and
by importing the shared modules — which is how a name that drifts is caught by the
test (in CI when the workflow is dispatched by hand; nothing runs on push) rather
than at first dispatch. When `provider_core` moved out from next to the
app files, every one of those import-time assumptions broke at once and the whole
tree became un-deployable; that is the failure the bootstrap prevents.

The three `provider_core` trees (`backend_v2/infrastructure/`,
`deployables/provider_worker_core/`, `remote_agent/provider_core/`) are a
deliberate, parity-pinned fork — separate containers, separate dep sets,
shared semantics pinned by tests rather than shared files. The capability
matrix, the "keep both" verdicts per module, and the envelope invariants
(`test_extra_keys_cannot_clobber_the_envelope`: caller extras cannot
overwrite `success`/`status`/`files` in either `responses` copy) are
recorded in [`provider-core-fork-audit-2026-12-06.md`](provider-core-fork-audit-2026-12-06.md);
do not unify the trees without re-reading it.

## The split that is not clean

The LLM registry is shared by three consumers — the backend's `llm_router`, the
Modal app, and `remote_agent/llama_server.py` — so it cannot live in
`deployables/` with the other things the backend never imports. What moved:

| File | Where it is now | Why |
| --- | --- | --- |
| `app.py` (the Modal deployment) | `deployables/modal/llm/` | it is a deployable like any other |
| `registry.py`, `models.json` | `backend_v2/modal_llm/` | three consumers import them; no reason to make two of them search |

So the Modal app now resolves its registry by walking up to the repo root rather
than by neighbour — the same bootstrap `deployables/modal/image/` and
`deployables/beam/` use, and for the same reason: a sibling assumption is
exactly what made those trees un-deployable when `provider_core` moved.

`backend_v2/modal_llm/` must stay *inside* `backend_v2/`: the backend container's
build context has no repo root above it, and moving the registry out 500ed
`GET /llm/routing` in Docker while every test passed on the host.

## Which engine owns which provider

`backend_v2/services/engines/engine_factory.py` is the only routing table, and
`backend_v2/services/engines/registry.py` owns provider *type* resolution.
16 provider types are backed by 14 engine classes — several types share a class,
which is deliberate:

- `direct_url` + `remote_comfy` → `DirectComfyEngine`
- `openai_compat` + `ollama` → `OpenAICompatLLMEngine`
- `modal_llm` (and legacy `modal_vllm`) → `ModalLlamaCPPEngine`
- `RemoteLLMEngine` **subclasses** `OpenAICompatLLMEngine` (same wire
  protocol; different credential envelope — see the structured-output
  table below), and `DirectTTSEngine` subclasses `DirectComfyEngine`.

`registry.py` also keeps a `_TYPE_ALIASES` table so older provider rows keep
resolving: `modal_vllm`→`modal_llm`, `tts`→`modal_tts`,
`openai`→`openai_compat`, `gemini`→`google`, `direct`/`comfy_direct`→`direct_url`.

Provider *selection* is not in the factory: it is the load balancer's job, and it
filters by **capability**, not by worker type
(`backend_v2/services/load_balancer.py`, `provider.serves(task_type)`).

### One exception: the Director does not go through the load balancer

The Laya System 1 Director — the agent that routes a chat turn, audits the
reply, and decides whether the scene wants another turn — calls its engines
**directly**, out of band, with its own 15-second timeouts. It is not a
provider job, it produces no artefact, and it does not belong in the job
queue. But it does mean the Director's failures are not counted by the load
balancer's health accounting, which is worth knowing when a Director
decision is the thing that misbehaved.

Its `generative_json` step — the generative fallback, used when the cheaper
Laya tiers cannot answer — resolves its (provider, model) pair through the
control plane (`resolve_llm_target("tool_call", session)`) and then asks
the load balancer (`get_next_provider(task_type="llm", track=False,
preferred_provider_id=…, required_model_id=…)`) to break ties only among
providers that can serve that exact model; the fallback row is the resolved
target's provider, never the legacy default provider, and is gated by
`can_provider_serve_model`. The cascade itself is a stored, ordered
pipeline (`GET`/`PUT /llm/decision-pipeline` in the LLM Config API): step
kinds `remote_laya` / `modal_laya` / `beam_laya` / `local_laya` /
`generative_json` / `remote_decisions`, up to 12 steps under an overall
deadline, with the exhaustion policy (`fail` vs `heuristic`) as data.
When the pipeline exhausts under `"fail"` the Director **fails closed**
(`ServiceUnavailableError`) rather than degrading to the keyword
heuristic — that heuristic runs only as the pipeline's configured
exhaustion policy, which the natural default sets only for an explicitly
`disabled` `decisions` target. See `docs/backend.md` → "The Director runs
a stored, ordered pipeline and fails closed".

The TTS and image paths each have their own load-balancer runtime state
(`state_id=3` and `state_id=1`; LLM is `2`). They used to share one, which
meant a TTS outage incremented the failure count on a provider that was
healthy for images and could take it out of image rotation. `get_stats` had
the mirror-image bug: it built its per-modality breakdown out of ONE
modality's counters, so the three numbers it printed were the same number
three times.

### Structured output (`response_format`)

Two backend jobs enqueue with a JSON schema (`STATE_UPDATER_SCHEMA`,
`MEMORY_EXTRACTION_SCHEMA` — see `docs/backend.md` → "Structured
output"). Whether the job is actually schema-constrained depends on the
transport the load balancer picks:

| LLM transport | Honours `response_format`? | Mechanism |
|---|---|---|
| OpenAI-compat (`openai_compat`/`ollama`) | ✅ | `response_format: {type: "json_schema", …}` + `tool_choice: "none"` |
| Google | ✅ | `responseSchema` in generation config |
| Remote (`remote_llm` → remote agent) | ✅ | inherits the OpenAI-compat sender; the agent proxies the request body verbatim, so it survives proxied llama.cpp too |
| Modal (`modal_llm`) | ❌ dropped | the sampling dict never carries it; the app's `generate` signature has no slot for it |
| Beam LLM | ❌ dropped | Beam payload is a request-field whitelist (`_payload`) |
| Anthropic | ❌ dropped | the engine never reads `workflow["response_format"]` |

The capability gate at submission blocks only a **known** `False`
(`supports_json_schema`); unknown capability passes and the schema is
silently unconstrained on the dropping transports. Plumbing
`response_format` into the Modal app is a deployable-contract change
(backend and app must deploy together) — flagged, not done
(`docs/.audit/docs-audit-2026-12-09.md` §4).

`tools` is a different field with a different matrix: since 2026-12-10
(B-31) the **Beam** LLM transport forwards `tools` (backend
`BeamLLMEngine.request_fields = ("messages", "tools")`; the app forwards a
non-empty list upstream). Caveat: the backend payload never carries
`tool_choice`, so the app's `payload.get("tool_choice") or "auto"` always
yields `"auto"` — a caller-specified choice is silently flattened on this
transport.

### The Illustrator authors a spec, not a graph

The scene Illustrator may choose the generation PARAMETERS of an image —
the sampler, the resolution, the steps, the CFG, the LoRA, the hires pass,
ControlNet, IPAdapter, the detailer — and not only its prompt.

It does so by emitting a **spec** (`backend_v2/core/scene_graph.py`), and the
backend renders the graph with the same `WorkflowBuilder` the stock image job
uses. It is deliberately NOT a raw ComfyUI graph, for three concrete
reasons:

* **There is no node allow-list anywhere in the system.** A raw graph can
  contain any node the provider has installed, including custom nodes that
  read files, reach the network or spawn processes. The only server-side
  gate is ComfyUI's own validation, which runs at DISPATCH — after the
  job has been billed.
* **There is no cost guard.** `EmptyLatentImage.width` and `.height` are
  unbounded, `KSampler.steps` is unbounded, and `batch_size` is unbounded.
  `core/upload_validation.py`'s `MAX_IMAGE_DIMENSION`/`MAX_IMAGE_PIXELS` bound
  only an **uploaded** image and say nothing about the dimensions a workflow
  requests.
* **The gallery depends on the builder's metadata.** `prompt`, `seed`,
  `steps`, `checkpoint`, `width` and `height` are what the assets table and
  `frontend_v2/src/utils/reuseParameters.js` read. A raw graph bypasses that
  and breaks "reuse parameters".

So the spec is bounded by `backend_v2/core/workflow_limits.py` and checked
BEFORE the job is created, the model names it names are checked against what
is installed (a name that is not installed is dropped, not passed through),
and an answer that is not a spec at all falls back to the prompt-text path —
so the illustration still happens, it is just not node-customised.

The feature is opt-in per chat (`chat.scene_graph_enabled`), off by
default, and the prompt-text path is what it falls back to.

## Names are a contract

The engines look classes and functions up by name in someone else's cloud. The
table in `deployables/README.md` is the verified two-way map, and it is worth
reading before changing either side — an engine naming a method that no longer
exists fails at first dispatch, in the cloud, not in CI.

The health check cannot always see that class of break. `ModalEngine.check_health`
probes only `list_models_with_metadata`, whose signature has been stable since
August — so a provider whose deployed build has drifted from the source in this
repo reports **healthy** while `get_file` fails. That is not hypothetical: the
live `modal-zetsuke` provider is in exactly that state, documented in
`deployables/README.md` under "This is a CLOUD artifact". (`check_health` is a
config-validity probe, not a reachability probe — `modal.Function.from_name` is a
lazy stub that performs no RPC.)

The one thing it does measure is *container state*: the three Modal engines read
`modal.Function.get_current_stats()` (control-plane, no spin-up, no bill) through
`provider_probe` and answer `status: "cold"` with `runners: 0` when nothing is
warm, `ready` still true so dispatch is unaffected. That count reaches
`POST /api/v2/providers/{id}/test` as `details.runners` but not the status card —
see `docs/backend.md` → "Provider health verdicts".

## Deploying

```bash
bash scripts/deploy.sh list      # targets and what each one builds
bash scripts/deploy.sh check     # preconditions only
bash scripts/deploy.sh image --dry-run
```

`POST /api/v2/providers/deploy` runs the same script when the backend serves on
the host that has the vendor CLI, with credentials resolved from the provider row
you name. It waits for the build, caps the output, allows one deploy at a time,
and streams NDJSON progress when the request sets `stream: true`; the blast
radius is documented in the module docstring of
`backend_v2/services/provider_deploy.py`. See `docs/scripts.md` for the full
argument list and the credential rules.