"""Unified Chronicle service — interleaved Dialogue + Prose + Cutaways + Chapters + Book View.

Pure domain helpers for building prose/cutaway directives, snapshotting prose
revisions, structuring a Chronicle into chapters & Markdown exports, and
non-destructively upgrading a legacy Story into a Unified Chronicle.
"""

from __future__ import annotations

import hashlib
import html
import io
import re
import uuid
import zipfile
from datetime import datetime, timezone
from typing import Any

from sqlmodel import Session, select

from core.entities import (
    Character,
    Chat,
    Location,
    Message,
    MessageKind,
    MessageRole,
    Story,
    StoryBeat,
    StoryChapter,
    World,
)

MAX_PROSE_REVISIONS = 25

_IMAGE_MD_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)\s*")


def _trim_at_word(text: str, limit: int) -> str:
    cleaned = str(text or "").strip()
    if len(cleaned) <= limit:
        return cleaned
    cut = cleaned[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-—")
    return (cut or cleaned[:limit]).rstrip() + "…"


def clean_prose_text(raw: str | None) -> str:
    if not raw:
        return ""
    return _IMAGE_MD_RE.sub("", str(raw)).strip()


def _clock_label(world, tick):
    from services.timeline_service import resolve_calendar

    if type(tick) is not int or tick < 0:
        return None
    cal = resolve_calendar(world)
    hour, minute = divmod(tick % cal["ticks_per_day"], cal["minutes_per_hour"])
    return f"{hour:02d}:{minute:02d}"


def build_prose_instruction(
    *,
    chat: Chat,
    world: World | None,
    prose_pov: str = "third_person",
    is_cutaway: bool = False,
    cutaway_location_label: str | None = None,
    cutaway_character_names: list[str] | None = None,
    directive: str | None = None,
    base_story_prompt: str | None = None,
) -> str:
    """Build the system/author directive for a Unified Chronicle Prose or Cutaway turn."""
    persona = (chat.persona_name or "the protagonist").strip()
    pov = "second_person" if prose_pov == "second_person" else "third_person"

    base = (base_story_prompt or "").strip() or (
        "Continue this living timeline in rich literary prose. Write like a novelist: "
        "weave spoken dialogue in quotation marks naturally into narrative paragraphs, "
        "render actions and interiority directly as prose, and NEVER wrap actions in asterisks (*...*). "
        "Move events, tension, or atmosphere meaningfully forward and end at a playable threshold."
    )

    lines: list[str] = [
        base,
        "\n[CONTINUITY & ANTI-REPETITION]\n"
        "- Begin STRICTLY AFTER the final line of the preceding turn. "
        "Do NOT re-narrate, recap, paraphrase, or re-draft the previous dialogue or action beat.",
    ]

    if is_cutaway:
        loc = (cutaway_location_label or "an off-screen location").strip()
        cast_str = ", ".join(c for c in (cutaway_character_names or []) if c) or "the off-screen cast"
        lines.append(
            "\n[OFF-SCREEN CUTAWAY SCENE — DRAMATIC IRONY]\n"
            f"- Location: {loc}\n"
            f"- Featured Cast: {cast_str}\n"
            f"- {persona} is NOT present in this scene. Do NOT teleport {persona} here or let these characters "
            f"know things {persona} did elsewhere unless a messenger or rumor realistically reached them.\n"
            "- Write in crisp 3rd-person literary prose (no asterisks). Show off-screen motives, faction moves, "
            "or consequences unfolding in parallel on this same world clock."
        )
    else:
        if pov == "second_person":
            lines.append(
                "\n[LITERARY POV — SECOND PERSON]\n"
                f'- Address {persona} in immersive second person ("you"/"your") in literary prose (NO asterisks for actions).'
            )
        else:
            lines.append(
                "\n[LITERARY POV — THIRD PERSON]\n"
                f"- Refer to {persona} by name in third-person literary prose (NO asterisks for actions). "
                "Keep voice consistent throughout the passage."
            )

    snap = chat.state_snapshot if isinstance(chat.state_snapshot, dict) else {}
    wc = snap.get("world_clock") if isinstance(snap.get("world_clock"), dict) else {}
    day = wc.get("day") or 1
    phase = wc.get("time_of_day") or chat.story_time or ""
    tick = wc.get("tick")
    hhmm = _clock_label(world, tick) or ""
    loc_now = cutaway_location_label if is_cutaway else (chat.story_location or wc.get("location") or "")
    anchor = " · ".join(p for p in (f"Day {day}", hhmm, phase, loc_now) if p)
    if anchor:
        lines.append(f"\n[Authoritative World Clock]\nNow: {anchor}.")

    if directive and directive.strip():
        lines.append(f"\n[Author Direction for this Passage]\n{directive.strip()}")

    return "\n".join(lines)


def save_message_revision(
    message: Message,
    new_content: str,
    *,
    note: str = "edit",
) -> dict[str, Any]:
    """Snapshot the current message content into `message_metadata['revisions']` and update content.

    Always reassigns a fresh dict onto `message.message_metadata` so SQLAlchemy
    tracks the JSON mutation reliably.
    """
    now_iso = datetime.now(timezone.utc).isoformat()
    meta = dict(message.message_metadata or {})
    revisions = list(meta.get("revisions") or [])
    prior = (message.content or "").strip()
    cleaned_new = (new_content or "").strip()
    if prior and prior != cleaned_new:
        revisions.append(
            {
                "content": message.content or "",
                "saved_at": now_iso,
                "note": note,
            }
        )
        if len(revisions) > MAX_PROSE_REVISIONS:
            revisions = revisions[-MAX_PROSE_REVISIONS:]
    meta["revisions"] = revisions
    meta["last_edited_at"] = now_iso
    message.content = new_content
    message.message_metadata = meta
    message.updated_at = datetime.now(timezone.utc)
    return meta


def restore_message_revision(message: Message, revision_index: int) -> dict[str, Any]:
    """Restore a saved revision by index, snapshotting the current text first."""
    meta = dict(message.message_metadata or {})
    revisions = list(meta.get("revisions") or [])
    if revision_index < 0 or revision_index >= len(revisions):
        raise IndexError("Revision index out of range")
    target = revisions[revision_index]
    target_content = str(target.get("content") or "") if isinstance(target, dict) else str(target or "")
    return save_message_revision(message, target_content, note=f"restore #{revision_index + 1}")


def _entry_kind(msg: Message) -> str:
    meta = msg.message_metadata or {}
    role_val = msg.role.value if hasattr(msg.role, "value") else str(msg.role)
    kind_val = msg.kind.value if hasattr(msg.kind, "value") else (str(msg.kind) if msg.kind else None)
    if kind_val == MessageKind.CHAPTER_DIVIDER.value:
        return "chapter_divider"
    if meta.get("source") == "world_state":
        return "world_state"
    if meta.get("source") in ("world_pulse", "timeline_time_jump") or meta.get("entry_mode") == "world_pulse":
        return "pulse"
    if kind_val == MessageKind.PROSE.value or role_val == MessageRole.STORY.value:
        return "cutaway" if (meta.get("is_cutaway") or meta.get("visibility") == "offscreen_cutaway") else "prose"
    if kind_val == MessageKind.IMAGE.value or (msg.image_path and not (msg.content or "").strip()):
        return "image"
    if (
        kind_val == MessageKind.NARRATOR.value
        or meta.get("source") == "narrator"
        or meta.get("entry_mode") == "narrative_beat"
    ):
        return "narration"
    if role_val == MessageRole.USER.value:
        return "user_dialogue"
    if role_val == MessageRole.CHAR.value:
        return "char_dialogue"
    return "system"


def build_chronicle_book(
    session: Session,
    chat: Chat,
    messages: list[Message],
) -> dict[str, Any]:
    """Assemble a Unified Chronicle's chronological messages into Chapters & Book View data."""
    world = session.get(World, chat.world_id) if chat.world_id else None
    char_cache: dict[str, str] = {}
    if chat.character_id:
        primary_char = session.get(Character, chat.character_id)
        if primary_char:
            char_cache[primary_char.id] = primary_char.name
    for cid in chat.additional_character_ids or []:
        if cid and cid not in char_cache:
            c = session.get(Character, cid)
            if c:
                char_cache[c.id] = c.name

    user_name = (chat.persona_name or "You").strip() or "You"
    primary_char_name = char_cache.get(chat.character_id or "", "Character")

    def _speaker_for(msg: Message) -> str:
        role_val = msg.role.value if hasattr(msg.role, "value") else str(msg.role)
        if role_val == MessageRole.USER.value:
            return user_name
        if msg.character_id:
            if msg.character_id not in char_cache:
                c = session.get(Character, msg.character_id)
                char_cache[msg.character_id] = c.name if c else primary_char_name
            return char_cache[msg.character_id]
        return primary_char_name

    chapters: list[dict[str, Any]] = []
    current_chapter: dict[str, Any] | None = None

    def _ensure_chapter(title: str = "Chapter I", subtitle: str = "", divider: Message | None = None) -> dict[str, Any]:
        nonlocal current_chapter
        meta = dict(divider.message_metadata or {}) if divider else {}
        ch = {
            "divider_id": divider.id if divider else None,
            "chapter_number": len(chapters) + 1,
            "title": (meta.get("chapter_title") or (divider.content if divider else "") or title).strip() or title,
            "subtitle": str(meta.get("chapter_subtitle") or subtitle or "").strip(),
            "entries": [],
            "dialogue_count": 0,
            "prose_count": 0,
            "cutaway_count": 0,
            "word_count": 0,
            "novelized_prose": meta.get("novelized_prose") or None,
            "novelized_at": meta.get("novelized_at") or None,
            "has_novelized": bool(meta.get("novelized_prose")),
        }
        chapters.append(ch)
        current_chapter = ch
        return ch

    for msg in messages:
        ek = _entry_kind(msg)
        if ek == "world_state":
            continue
        if ek == "chapter_divider":
            _ensure_chapter(title=msg.content or f"Chapter {len(chapters) + 1}", divider=msg)
            continue

        if current_chapter is None:
            _ensure_chapter(title="Prologue")

        meta = msg.message_metadata or {}
        cleaned = clean_prose_text(msg.content)
        if not cleaned and not msg.image_path:
            continue

        entry: dict[str, Any] = {
            "id": msg.id,
            "kind": ek,
            "content": cleaned,
            "image_path": msg.image_path,
            "created_at": msg.created_at.isoformat() if msg.created_at else None,
        }
        if ek in ("user_dialogue", "char_dialogue"):
            entry["speaker"] = _speaker_for(msg)
            current_chapter["dialogue_count"] += 1
        elif ek == "prose":
            entry["prose_pov"] = meta.get("prose_pov") or "third_person"
            current_chapter["prose_count"] += 1
        elif ek == "cutaway":
            entry["cutaway_location_label"] = meta.get("cutaway_location_label") or "Off-screen"
            entry["cutaway_character_names"] = meta.get("cutaway_character_names") or []
            current_chapter["cutaway_count"] += 1
            current_chapter["prose_count"] += 1

        if cleaned:
            current_chapter["word_count"] += len(cleaned.split())
        current_chapter["entries"].append(entry)

    # Drop empty auto-created prologue if a chapter divider immediately followed empty/world-state messages
    if len(chapters) > 1 and chapters[0]["divider_id"] is None and not chapters[0]["entries"]:
        chapters.pop(0)
        for idx, ch in enumerate(chapters, start=1):
            ch["chapter_number"] = idx

    # Surface the first generated illustration per chapter as a tasteful chapter plate header.
    for ch in chapters:
        plate = next(
            (e.get("image_path") for e in (ch.get("entries") or []) if e.get("image_path")),
            None,
        )
        ch["cover_image_path"] = plate

    total_words = sum(ch["word_count"] for ch in chapters)
    return {
        "chat_id": chat.id,
        "title": chat.name or "Untitled Chronicle",
        "world_id": chat.world_id,
        "world_name": world.name if world else None,
        "cover_image_path": getattr(world, "cover_image_path", None) if world else None,
        "persona_name": user_name,
        "share_token": getattr(chat, "share_token", None),
        "chapter_count": len(chapters),
        "total_words": total_words,
        "chapters": chapters,
        "markdown": render_book_markdown(chat.name or "Untitled Chronicle", chapters),
    }


def render_book_markdown(title: str, chapters: list[dict[str, Any]], *, prefer_novelized: bool = False) -> str:
    """Render a structured Chronicle book to clean literary Markdown."""
    out: list[str] = [f"# {title}\n"]
    for ch in chapters:
        out.append(f"\n## {ch['title']}\n")
        if ch.get("subtitle"):
            out.append(f"*{ch['subtitle']}*\n")
        if prefer_novelized and ch.get("novelized_prose"):
            out.append(str(ch["novelized_prose"]).strip() + "\n")
            continue
        for entry in ch.get("entries") or []:
            ek = entry.get("kind")
            text = (entry.get("content") or "").strip()
            if ek == "cutaway":
                loc = entry.get("cutaway_location_label") or "Elsewhere"
                out.append(f"\n* * *\n\n*Meanwhile — {loc}*\n\n{text}\n\n* * *\n")
            elif ek == "prose":
                out.append(f"\n{text}\n")
            elif ek in ("user_dialogue", "char_dialogue"):
                speaker = entry.get("speaker") or "Speaker"
                out.append(f"\n**{speaker}:** {text}\n")
            elif ek == "narration":
                out.append(f"\n*{text}*\n")
            elif ek == "pulse":
                out.append(f"\n> {text}\n")
    return "\n".join(out).strip() + "\n"


def chapter_source_transcript(chapter: dict[str, Any]) -> tuple[str, str]:
    """Return `(transcript_text, sha1_hash)` for compiling a chapter into novelized prose."""
    lines: list[str] = []
    for entry in chapter.get("entries") or []:
        ek = entry.get("kind")
        text = (entry.get("content") or "").strip()
        if not text:
            continue
        if ek in ("user_dialogue", "char_dialogue"):
            lines.append(f"{entry.get('speaker', 'Speaker')}: {text}")
        elif ek == "cutaway":
            loc = entry.get("cutaway_location_label") or "Elsewhere"
            lines.append(f"[Off-screen cutaway at {loc}] {text}")
        else:
            lines.append(text)
    transcript = "\n\n".join(lines).strip()
    digest = hashlib.sha1(transcript.encode("utf-8")).hexdigest()[:12]
    return transcript, digest


def build_chronicle_recap(
    session: Session,
    chat: Chat,
    messages: list[Message],
) -> dict[str, Any]:
    """Return a compact zero-LLM 'Previously on…' re-entry recap for a Chronicle."""
    from services.timeline_state import normalize_consequence_threads

    snap = chat.state_snapshot if isinstance(chat.state_snapshot, dict) else {}
    wc = snap.get("world_clock") if isinstance(snap.get("world_clock"), dict) else {}
    day = wc.get("day") if isinstance(wc.get("day"), int) else 1
    tick = wc.get("tick")
    hhmm = _clock_label(session.get(World, chat.world_id), tick)
    phase = str(wc.get("time_of_day") or chat.story_time or "").strip() or None
    location = str(chat.story_location or wc.get("location") or "").strip() or None

    latest_chapter = "Prologue"
    chapter_count = 0
    beat_count = 0
    cutaway_count = 0
    recent_cutaways: list[dict[str, str]] = []
    latest_pulse: str | None = None

    for m in messages:
        ek = _entry_kind(m)
        meta = m.message_metadata or {}
        if ek == "chapter_divider":
            chapter_count += 1
            latest_chapter = str(meta.get("chapter_title") or m.content or f"Chapter {chapter_count}").strip()
        elif ek == "world_state":
            continue
        else:
            beat_count += 1
            if ek == "cutaway":
                cutaway_count += 1
                recent_cutaways.append(
                    {
                        "id": m.id,
                        "location": str(meta.get("cutaway_location_label") or "Elsewhere"),
                        "preview": clean_prose_text(m.content)[:140],
                    }
                )
            elif ek == "pulse":
                latest_pulse = clean_prose_text(m.content)[:220]

    threads = [t for t in normalize_consequence_threads(snap) if t.get("status") != "resolved"]
    # Only surface public/on-scene threads (or tag secrets clearly as off-screen)
    thread_cards = [
        {
            "id": t["id"],
            "summary": t["summary"],
            "status": t["status"],
            "scope": t["scope"],
            "visibility": t.get("visibility") or "on_scene",
            "known_by": t.get("known_by") or t.get("witnesses") or [],
        }
        for t in threads[-4:]
    ]

    return {
        "chat_id": chat.id,
        "title": chat.name or "Untitled Chronicle",
        "day": day,
        "time_hhmm": hhmm,
        "phase": phase,
        "location": location,
        "latest_chapter": latest_chapter,
        "chapter_count": chapter_count or (1 if beat_count else 0),
        "beat_count": beat_count,
        "cutaway_count": cutaway_count,
        "scene_summary": _trim_at_word(str(snap.get("scene_summary") or ""), 320) or None,
        "latest_pulse": latest_pulse,
        "active_threads": thread_cards,
        "recent_cutaways": recent_cutaways[-2:],
    }


def _paragraphs_to_xhtml(text: str) -> str:
    parts = [p.strip() for p in re.split(r"\n{2,}", text or "") if p.strip()]
    return "\n".join(f"<p>{html.escape(p).replace(chr(10), '<br/>')}</p>" for p in parts)


def render_book_epub(book: dict[str, Any], *, prefer_novelized: bool = True) -> bytes:
    """Build a spec-compliant EPUB 3 archive in memory with zero external dependencies."""
    title = str(book.get("title") or "Untitled Chronicle")
    world_name = str(book.get("world_name") or "TNHFantasy Chronicle")
    book_uid = f"urn:uuid:{uuid.uuid4()}"
    chapters = list(book.get("chapters") or [])

    css = (
        "body { font-family: Georgia, serif; line-height: 1.65; margin: 1.2em; color: #1a1a1f; }\n"
        "h1 { font-size: 1.8em; margin-bottom: 0.2em; text-align: center; }\n"
        "h2 { font-size: 1.35em; margin-top: 1.2em; border-bottom: 1px solid #ccc; padding-bottom: 0.25em; }\n"
        ".kicker { text-transform: uppercase; letter-spacing: 0.16em; font-size: 0.72em; color: #666; text-align: center; }\n"
        ".subtitle { font-style: italic; color: #555; margin-top: -0.4em; }\n"
        ".speaker { font-family: sans-serif; font-weight: bold; font-size: 0.78em; text-transform: uppercase; letter-spacing: 0.08em; margin-right: 0.4em; }\n"
        ".cutaway { border-left: 3px solid #999; padding: 0.5em 0.9em; margin: 1.2em 0; background: #f6f6f8; }\n"
        ".pulse { font-style: italic; color: #444; border-left: 2px solid #bbb; padding-left: 0.8em; }\n"
        "p { margin: 0.75em 0; }\n"
    )

    manifest_items = [
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        '<item id="css" href="style.css" media-type="text/css"/>',
        '<item id="title" href="title.xhtml" media-type="application/xhtml+xml"/>',
    ]
    spine_items = ['<itemref idref="title"/>']
    nav_links = ['<li><a href="title.xhtml">Title Page</a></li>']
    chapter_files: list[tuple[str, str]] = []

    title_xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">'
        f'<head><title>{html.escape(title)}</title><link rel="stylesheet" href="style.css"/></head>'
        f'<body><p class="kicker">{html.escape(world_name)}</p>'
        f"<h1>{html.escape(title)}</h1>"
        f'<p class="kicker">{len(chapters)} Chapters · {int(book.get("total_words") or 0):,} words</p>'
        "</body></html>"
    )

    for idx, ch in enumerate(chapters, start=1):
        ch_id = f"ch{idx}"
        filename = f"{ch_id}.xhtml"
        ch_title = str(ch.get("title") or f"Chapter {idx}")
        ch_sub = str(ch.get("subtitle") or "").strip()
        is_opening = not ch.get("divider_id") and ch_title == "Prologue"
        kicker = "Opening" if is_opening else f"Chapter {idx}"

        body_parts = [f'<p class="kicker">{html.escape(kicker)}</p>', f"<h2>{html.escape(ch_title)}</h2>"]
        if ch_sub:
            body_parts.append(f'<p class="subtitle">{html.escape(ch_sub)}</p>')

        if prefer_novelized and ch.get("novelized_prose"):
            body_parts.append(_paragraphs_to_xhtml(str(ch["novelized_prose"])))
        else:
            for entry in ch.get("entries") or []:
                ek = entry.get("kind")
                txt = (entry.get("content") or "").strip()
                if not txt:
                    continue
                if ek == "cutaway":
                    loc = html.escape(str(entry.get("cutaway_location_label") or "Elsewhere"))
                    body_parts.append(
                        f'<div class="cutaway"><p class="kicker">Meanwhile — {loc}</p>{_paragraphs_to_xhtml(txt)}</div>'
                    )
                elif ek in ("user_dialogue", "char_dialogue"):
                    speaker = html.escape(str(entry.get("speaker") or "Speaker"))
                    body_parts.append(
                        f'<p><span class="speaker">{speaker}</span> {html.escape(txt).replace(chr(10), "<br/>")}</p>'
                    )
                elif ek in ("narration", "pulse"):
                    body_parts.append(f'<p class="pulse">{html.escape(txt)}</p>')
                elif ek == "prose":
                    body_parts.append(_paragraphs_to_xhtml(txt))

        ch_xhtml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">'
            f'<head><title>{html.escape(ch_title)}</title><link rel="stylesheet" href="style.css"/></head>'
            f"<body>{''.join(body_parts)}</body></html>"
        )
        chapter_files.append((filename, ch_xhtml))
        manifest_items.append(f'<item id="{ch_id}" href="{filename}" media-type="application/xhtml+xml"/>')
        spine_items.append(f'<itemref idref="{ch_id}"/>')
        nav_links.append(f'<li><a href="{filename}">{html.escape(ch_title)}</a></li>')

    nav_xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="en" lang="en">'
        f'<head><title>Contents</title><link rel="stylesheet" href="style.css"/></head>'
        f'<body><nav epub:type="toc" id="toc"><h2>Contents</h2><ol>{"".join(nav_links)}</ol></nav></body></html>'
    )

    container_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>'
        "</container>"
    )

    content_opf = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f'<dc:identifier id="uid">{book_uid}</dc:identifier>'
        f"<dc:title>{html.escape(title)}</dc:title>"
        f"<dc:creator>{html.escape(world_name)}</dc:creator>"
        "<dc:language>en</dc:language>"
        f'<meta property="dcterms:modified">{datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}</meta>'
        "</metadata>"
        f"<manifest>{''.join(manifest_items)}</manifest>"
        f"<spine>{''.join(spine_items)}</spine>"
        "</package>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        # EPUB spec requires `mimetype` first and uncompressed.
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container_xml, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/content.opf", content_opf, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/nav.xhtml", nav_xhtml, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/style.css", css, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/title.xhtml", title_xhtml, compress_type=zipfile.ZIP_DEFLATED)
        for fname, content in chapter_files:
            zf.writestr(f"OEBPS/{fname}", content, compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()


def upgrade_story_to_chronicle(session: Session, story: Story) -> dict[str, Any]:
    """Non-destructively import a legacy Story into a Unified Chronicle (`Chat` + `Timeline`)."""
    from services import timeline_service as _ts

    from core.exceptions import WorldConflict
    from services.owner_moments import stage_conversion

    source = _ts.timeline_for_story(session, story)
    if source and _ts.resolve_moment(session, source)["rewound"]:
        raise WorldConflict("Choose an alternative path before importing the Story.", field="play_version")
    now = datetime.now(timezone.utc)
    char_ids = list(story.character_ids or [])
    primary_char_id = char_ids[0] if char_ids else None
    extra_char_ids = char_ids[1:] if len(char_ids) > 1 else []
    loc_ids = list(story.location_ids or [])
    primary_loc_id = loc_ids[0] if loc_ids else None
    primary_loc = session.get(Location, primary_loc_id) if primary_loc_id else None

    new_chat = Chat(
        name=story.title or "Upgraded Chronicle",
        chat_type="chat",
        play_mode="narrative",
        world_id=story.world_id,
        character_id=primary_char_id,
        additional_character_ids=extra_char_ids,
        scenario_id=story.scenario_id,
        location_id=primary_loc_id,
        story_location=primary_loc.name if primary_loc else None,
        active_lorebook_ids=list(story.lorebook_ids or []),
        llm_model=story.llm_model,
        llm_provider_id=getattr(story, "llm_provider_id", None),
        persona_id=story.persona_id,
        persona_name=story.persona_name,
        persona_description=story.persona_description,
        created_at=now,
        updated_at=now,
    )
    session.add(new_chat)
    session.flush()

    tl = stage_conversion(session, story, new_chat)

    chapters = list(
        session.exec(
            select(StoryChapter)
            .where(StoryChapter.story_id == story.id)
            .order_by(StoryChapter.chapter_number, StoryChapter.created_at)
        ).all()
    )

    prose_count = 0
    image_count = 0
    last_msg: Message | None = None

    for ch in chapters:
        divider = Message(
            chat_id=new_chat.id,
            role=MessageRole.SYSTEM,
            kind=MessageKind.CHAPTER_DIVIDER,
            content=ch.title or f"Chapter {ch.chapter_number}",
            message_metadata={
                "chapter_title": ch.title or f"Chapter {ch.chapter_number}",
                "chapter_subtitle": getattr(ch, "summary", None) or "",
                "chapter_number": ch.chapter_number,
                "imported_from_chapter_id": ch.id,
            },
        )
        session.add(divider)
        session.flush()
        last_msg = divider

        beat_rows = list(
            session.exec(
                select(StoryBeat)
                .where(StoryBeat.chapter_id == ch.id)
                .order_by(StoryBeat.position, StoryBeat.created_at)
            ).all()
        )
        if beat_rows:
            for b in beat_rows:
                b_text = (b.content or "").strip()
                if not b_text:
                    continue
                msg = Message(
                    chat_id=new_chat.id,
                    role=MessageRole.STORY,
                    kind=MessageKind.PROSE,
                    content=b_text,
                    message_metadata={
                        "entry_mode": "prose",
                        "prose_pov": "third_person",
                        "is_cutaway": False,
                        "visibility": "on_scene",
                        "imported_from_beat_id": b.id,
                    },
                )
                session.add(msg)
                session.flush()
                prose_count += 1
                last_msg = msg
        elif (ch.content or "").strip():
            msg = Message(
                chat_id=new_chat.id,
                role=MessageRole.STORY,
                kind=MessageKind.PROSE,
                content=ch.content.strip(),
                message_metadata={
                    "entry_mode": "prose",
                    "prose_pov": "third_person",
                    "is_cutaway": False,
                    "visibility": "on_scene",
                    "imported_from_chapter_id": ch.id,
                },
            )
            session.add(msg)
            session.flush()
            prose_count += 1
            last_msg = msg

        for img_path in ch.image_paths or []:
            if not img_path:
                continue
            img_msg = Message(
                chat_id=new_chat.id,
                role=MessageRole.SYSTEM,
                kind=MessageKind.IMAGE,
                content=f"Scene illustration from {ch.title or f'Chapter {ch.chapter_number}'}",
                image_path=img_path,
                message_metadata={"source": "story_upgrade", "imported_from_chapter_id": ch.id},
            )
            session.add(img_msg)
            session.flush()
            image_count += 1
            last_msg = img_msg

    snap = _ts.resolve_moment(session, tl)["snapshot"]
    snap["upgraded_from_story_id"] = story.id
    _ts.append_commit(
        session,
        tl,
        kind="story_upgrade",
        message_id=last_msg.id if last_msg else None,
        snapshot_after=snap,
        summary=f"Upgraded legacy Story '{story.title}' ({len(chapters)} chapters, {prose_count} prose passages)",
        sealed=True,
    )

    session.commit()
    session.refresh(new_chat)
    return {
        "chat_id": new_chat.id,
        "timeline_id": new_chat.timeline_id or (tl.id if tl else None),
        "source_story_id": story.id,
        "chapter_count": len(chapters),
        "prose_count": prose_count,
        "image_count": image_count,
    }
