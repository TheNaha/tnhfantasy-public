# SillyTavern Character Card Compatibility

A character card is a **portable projection** of a character, not the
character. This app's characters are larger than a card's vocabulary — they
have expression image sets, a voice binding, world membership with its
locations, a lorebook library, a gallery and chat history — and a card cannot
express any of that.

So there are two exports, and the difference is stated rather than implied:

- **The card** — what other tools read. Five formats, all SillyTavern-shaped.
- **The bundle** (`*.tnhzip`) — this app's own model of a character, with the
  card alongside so one file is both.

## Supported inputs

- Character Card V1 PNG: flat or `chara` payloads.
- Character Card V2 PNG: `chara` with base64 JSON or base64-compressed JSON.
- Character Card V3 PNG: `ccv3` takes precedence over `chara`.
- Raw JSON cards: V1, V2, or V3 objects.
- CHARX: ZIP-based `card.json` with embedded assets.
- PNG text chunks: `tEXt`, `zTXt`, and `iTXt`.
- TNHFantasy bundle: a ZIP with a `manifest.json` of `kind: tnhfantasy-bundle`.

## The three buckets

Every import reports what it did with the card, in three buckets, and the
distinction between them is the point:

| Bucket | Meaning |
|---|---|
| **imported** | Mapped to a column and **in use** here. |
| **preserved** | Kept verbatim in `card_metadata` and written back on export. |
| **preserved but not executed** | Preserved, round-tripped, and **not acted on** here. |

The third bucket used to not exist, which is how a card whose behaviour
differed could still report as "fully compatible".

A card's **embedded lorebook** is imported as a project Lorebook and linked to
the character, so new chats with that character activate it automatically.
Its entry semantics are honoured: `constant: true` becomes an always-on
entry, `enabled: false` does not activate, and a `selective` entry needs a
secondary key as well as a primary one.

## What a card can and cannot carry

**Can carry:** the prose fields, the greetings (`group_greetings`,
`group_greeting` and `group_only_greetings` are all accepted on import and
exported back under `group_greetings`), `mes_example` (a wholly unlabelled
`<START>` block survives as one assistant message; unlabelled lines inside
a labelled block are still skipped), the card's own tags, the avatar, the
generation settings and the scene defaults (through
`data.extensions`), and the card's embedded lorebook.

The card's `data.tags` is a mapped field, not residual: it lands in the
character's own `tags` column (separate from `visual_tags`, migration
`120_character_tags` backfills it from older imports' residual blob), is
editable in the editor, and is written back on export. The Characters-page
filter searches it; the backend unified vault search still matches
characters on name/description only.

A plain import also enriches, deterministically and only where the card
left a field empty: `visual_tags` from appearance terms in the prose (the
neutral `["character portrait"]` fallback is never written),
`default_location` (plausibility-gated so a name fragment is not echoed
back as a place) and `default_time`. Card values are never overwritten;
the LLM/vision enrichment tiers remain World Architect's analyze/commit
flow. A long, world-shaped description (a "world bible" packed into the
character slot) is flagged in the import report (`looks_like_world`) with
a World Architect callout — the import still succeeds as a character.
World Architect's analyze pass additionally splits personality/scenario text
packed into the description (`personality to most: …`, `traits:`/`temperament:`/
`demeanour:` lines, `[Scenario: …]`) back into the dedicated fields (only where
the field is empty; the description itself is kept whole), then fills any
still-sparse field — personality (non-world cards, <120 chars), scenario
(<120), world description (<300), location rows (description <180 chars **or**
atmosphere <40, at most 6 rows; the pass returns `DESCRIPTION:`/`ATMOSPHERE:`
lines), lorebook entries (when the card carries no embedded book; synthesized
entries keep `category`/`tags`/`secondary_keys` through commit), example
dialogue (when empty) — with one dedicated LLM call per field, budgeted from
`effective_limits.max_output_tokens` clamped to a per-field floor/cap (2000
fallback). Prose passes retry once at temperature 0.7 on an empty/thin reply
(break at ≥120 chars); the blueprint JSON itself retries once with a
compact-output reminder before degrading to heuristics. Failures keep the
heuristic/empty value and never fail the import. Authored card text
(description, system prompt, first message) is never rewritten; enrichment
only fills gaps.

**Cannot carry:** the expression image set, the voice model binding, world
membership in an *existing* world and its locations, the vault's lorebook
library, the scene gallery, the chat history, and the memories. A card import
cannot name or join an existing world — but it **mints/homes one**: import
creates (or merges into) a world named for the card, stamps the greeting
Scenarios' primary variant inside it, and stamps the embedded lorebook's
`world_id`; a **bundle** import adopts the bundle's own world when the
character would otherwise land in the shared bucket or as a bucket world's
sole member. Locations still cannot be carried. `GET /api/v2/characters/{id}/export/preview`
lists them for a given character, and the export menu shows that list before
the download. At send time, lorebook injection is **world-gated**: entries
from other worlds (without a crossover grant) are filtered out.

**The bundle** carries all of it, and imports back.

## Expressions

SillyTavern V3 carries expression images in `data.assets` as base64. They are
imported as real expression files (and removed from the residual, so the images
are not carried twice), and written back on export. A CHARX export carries
them as archive members and references them by path.

## Identity, and re-importing

A card exported from this app carries the character's id in
`data.extensions.tnhfantasy`. SillyTavern preserves unknown extensions, so a
card that has been through SillyTavern still knows which character it came
from, and a re-import **updates** that character instead of creating a second
one with the same name. A card from anywhere else has no such identity and is
a new character.

The import is two-phase: `POST /api/v2/characters/import/analyze` returns
what the card would do and **writes nothing**; `POST /api/v2/characters/import/commit`
does the writing, with the scope chosen.

## Export contract

PNG exports contain both:

- `chara`: V2-compatible payload (always written, for older clients).
- `ccv3`: V3 payload with preserved metadata. The **default** and `v3`
  formats pin it to the canonical V3 spec; the legacy `v2` format keeps
  the character's own spec string in the chunk.

JSON and CHARX exports are derived from the same preserved payload. A CHARX
carries the avatar and the expression images as archive members.

The bundle adds `manifest.json`, `character.json`, `card.json`, `card.png`,
`expressions/`, `lorebooks/`, `world.json` and `chat.jsonl`. Its sections are
opt-in and the manifest records exactly what was included.

## Macros

The prompt pipeline resolves common SillyTavern variables including
`{{char}}`, `{{user}}`, `{{persona}}`, `{{original}}`, `{{time}}`, `{{date}}`,
`{{random::...}}`, `{{pick::...}}`, `{{roll::NdX}}`, and `{{newline}}`. Unknown
variables are left intact rather than silently deleted.

## What is NOT implemented

Stated plainly, because a compatibility document that only lists what works
is not a compatibility document:

- `chara-ext-asset_:{path}` chunks — documented in earlier revisions of this
  file, never implemented.
- SillyTavern's `regex_scripts`, `tavern_helper` and `depth_prompt`
  extensions are **preserved and re-exported, but not executed here**. They
  appear in the import report's "preserved but not executed" bucket.
- A lorebook entry's `insertion_order` — preserved, but **behaves
  differently** here: ST uses it to order entries within the prompt, while
  this vault's `depth` is a scan depth, so `insertion_order` is
  deliberately NOT written to `depth`. `position`, `priority`, `use_regex`
  and `group` are preserved but **ignored** (no per-entry prompt position,
  priority ranking, regex matching or groups here); `id` is preserved on
  export only — this vault assigns its own entry ids.
- Importing a chat as a chat. The bundle can carry the history; a card
  cannot.
