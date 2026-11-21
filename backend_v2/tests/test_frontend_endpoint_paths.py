"""Every path the frontend calls must exist in the backend, with the right verb.

`test_e2e_endpoint_contract.py` covers the *e2e harness* (`frontend_v2/e2e/**`),
and its own docstring says the app half is covered by a companion
`test_frontend_backend_endpoint_contract.py` that does not exist. This is that
half.

The concrete failure this class of check exists for: `ImageToStory.jsx` called
`POST /api/v2/stories/image-to-story`, whose handler passed `prompt=`,
`system_prompt=` and `temperature=` to `build_llm_workflow` — none of which it
accepts. The route answered **400 on every call**, and no test anywhere touched
it. (The path was right, so this file would not have caught that one; it exists
so the *next* rename, shadowed route or unregistered router fails here instead
of in production.)

What it checks: for each literal or template call site in `frontend_v2/src`, the
static segments must match some operation in `app.openapi()` under the same verb.
A prefix ending at a `${...}` boundary resolves against a parameterised route, so
`/api/v2/stories/${id}/chapters` is checked against
`/api/v2/stories/{story_id}/chapters`.

What it cannot check: a URL built entirely from variables, or a module-local
prefix this file cannot resolve. Those are skipped rather than guessed at — a
false failure is how a guard gets deleted.
"""

from __future__ import annotations

import re

from api.main import app
from repo_paths import require_repo_root

SRC = require_repo_root("docs/api.md") / "frontend_v2" / "src"

VERBS = ("get", "post", "put", "patch", "delete")
_VERB_ALT = "|".join(VERBS)

# api.get('/api/jobs', …) / client.post("/api/x", …)
CALL = re.compile(rf"""\b(?:api|client|http)\.({_VERB_ALT})\s*\(\s*(['"])(/[^'"]*)""", re.I)

# api.get(`/api/v2/x/${id}`, …) / api.post(`/api/y`, …)
# A template literal that does NOT open with `${`. `` `/api/x/${id}` `` is a
# static prefix worth checking; `` `${BASE}/schema` `` is a dynamic root and is
# handled by PREFIXED below.
TEMPLATE = re.compile(rf"""\b(?:api|client|http)\.({_VERB_ALT})\s*\(\s*`(/[^`$]*)""", re.I)

# api.get(`${BASE}/schema`, …) — a module-local prefix, recovered below.
PREFIXED = re.compile(rf"""\b(?:api|client)\.({_VERB_ALT})\s*\(\s*`\$\{{([A-Za-z_][\w]*)\}}(/[^`$]*)""")

# api.request({ url: '/api/x', method: 'POST' }) — the raw-client form.
OBJECT = re.compile(r"""url:\s*(['"])(/[^'"]*)\1\s*,\s*method:\s*['"]([A-Za-z]+)['"]""", re.I)

# Prefix declarations. One `const` may alias another, so this resolves to a
# fixed point: `const M = `${API_V2_BASE}/models`` then `const MAINTENANCE =
# `${M}/maintenance`` has to become `/api/v2/models/maintenance`, not nothing —
# the first version of this check reported two false failures against a route
# that exists.
DECL_LITERAL = re.compile(
    r'''^\s*const\s+([A-Za-z_]\w*)\s*=\s*['"`](/[^'"`]*)['"`]''',
    re.M,
)
DECL_TEMPLATE = re.compile(
    r'''^\s*const\s+([A-Za-z_]\w*)\s*=\s*`\$\{([A-Za-z_]\w*)\}(/[^`]*)`''',
    re.M,
)

# Literal values an imported `${PREFIX}` can stand for. `API_V2_BASE` is
# `/api/v2`, `API_BASE` is `/api`; both are declared in `api/client.js` and
# imported elsewhere. Per-file constants are collected from each file's own
# `const` declarations, so `${BASE}/schema` resolves exactly.
GLOBAL_PREFIXES = {"/api/v2", "/api"}


def _routes() -> list[tuple[list[str], set[str]]]:
    out = []
    for path, ops in app.openapi()["paths"].items():
        verbs = {m.lower() for m in ops if m.lower() in VERBS}
        out.append(([s for s in path.split("/") if s], verbs))
    return out


def _matches(prefix_segments: list[str], route_segments: list[str]) -> bool:
    """True when every static prefix segment matches (a `{param}` matches any)."""
    if len(prefix_segments) > len(route_segments):
        return False
    for want, have in zip(prefix_segments, route_segments):
        if have.startswith("{"):
            continue
        if want != have:
            return False
    return True


def _source_files() -> list:
    return sorted(p for p in list(SRC.rglob("*.js")) + list(SRC.rglob("*.jsx"))
                  if ".test." not in p.name and not p.name.endswith(".spec.js"))


def _declared_prefixes(text: str) -> dict[str, str]:
    """Resolve a file's prefix constants, including aliases of other prefixes."""
    declared: dict[str, str] = dict(DECL_LITERAL.findall(text))
    templates = DECL_TEMPLATE.findall(text)

    # Iterate to a fixed point: each pass can resolve another alias.
    for _ in range(len(templates) + 1):
        changed = False
        for name, ref, suffix in templates:
            if name in declared:
                continue
            base = declared.get(ref) or next(
                (p for p in GLOBAL_PREFIXES if p.upper() == ref.upper()), None
            )
            if base:
                declared[name] = (base + suffix).replace("//", "/")
                changed = True
        if not changed:
            break
    return declared


def _frontend_calls() -> list[tuple[str, str, str]]:
    """(file, verb, raw path) for every resolvable call site."""
    found: list[tuple[str, str, str]] = []
    for path in _source_files():
        text = path.read_text(encoding="utf-8", errors="ignore")
        rel = str(path.relative_to(SRC))
        for pattern in (CALL, TEMPLATE):
            for m in pattern.finditer(text):
                found.append((rel, m.group(1).lower(), m.group(2)))
        for m in OBJECT.finditer(text):
            found.append((rel, m.group(3).lower(), m.group(2)))

        declared = _declared_prefixes(text)
        for m in PREFIXED.finditer(text):
            verb, name, suffix = m.group(1).lower(), m.group(2), m.group(3)
            base = declared.get(name) or next(
                (p for p in GLOBAL_PREFIXES if p.upper() == name.upper()), None
            )
            if base:
                found.append((rel, verb, (base + suffix).replace("//", "/")))
    return found


def _checkable(raw: str) -> list[str]:
    """The static segments to check, or [] when the path is not checkable."""
    if "://" in raw:
        return []
    static = raw.split("?")[0].split("${")[0].strip("/")
    segs = [s for s in static.split("/") if s]
    # A path that is only `/api` or `/api/v2` matches nothing useful, and a
    # prefix cut mid-segment is ambiguous.
    return segs if len(segs) >= 2 else []


def test_the_scan_finds_call_sites():
    """Guard against a regex change making this file vacuously green."""
    assert len(_source_files()) > 200
    assert len(_frontend_calls()) > 100
    assert len(_routes()) > 100


def test_every_frontend_path_exists_with_that_verb():
    routes = _routes()
    missing: set[str] = set()
    for rel, verb, raw in _frontend_calls():
        segs = _checkable(raw)
        if not segs:
            continue
        if not any(verb in verbs and _matches(segs, rsegs) for rsegs, verbs in routes):
            missing.add(f"{verb.upper():6} {raw}   ({rel})")

    assert not missing, (
        f"{len(missing)} frontend call(s) name a route the backend does not "
        f"serve, or serve under a different verb:\n  "
        + "\n  ".join(sorted(missing))
    )


def test_a_wrong_verb_is_caught():
    """The check is not vacuous: `/api/files` answers GET and not POST."""
    routes = _routes()
    exact = [(r, v) for r, v in routes if r == ["api", "files"]]
    assert exact, "GET /api/files disappeared; this assertion is stale"
    assert all(v == {"get"} for _r, v in exact), f"/api/files verbs: {exact}"


def test_matcher_rejects_a_prefix_and_accepts_a_parameter():
    routes = _routes()
    assert any(_matches(["api", "v2", "stories", "abc"], r) for r, _v in routes)
    assert not any(_matches(["api", "v2", "nope", "abc"], r) for r, _v in routes)