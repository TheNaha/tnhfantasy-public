# Story UI & Rich WYSIWYG Editor Overhaul Plan

**Status:** Completed & Verified Live (ESLint 0, 39/39 Story tests passed, Vite build clean, Chromium verified)  
**Scope:** Frontend Story Sandbox (`frontend_v2/src/pages/StorySandbox.jsx` & `frontend_v2/src/components/story/*`), zero backend schema or API breaking changes.

---

## Locked Design Decisions

1. **Core Editor — Rich WYSIWYG Prose Editor (TipTap, Markdown in/out)**
   - Replace the raw `<textarea>` + read-only `<ReactMarkdown>` binary toggle with a TipTap (`@tiptap/react`, `@tiptap/starter-kit`, `@tiptap/extension-link`, `@tiptap/extension-placeholder`, `tiptap-markdown`) rich prose canvas.
   - Single-scroll document canvas (eliminating the `70vh` nested scrollbar trap).
   - Live formatting as you type — headings, bold, italic, blockquotes, lists, links, and `[@Name](/world-vault?character=...)` entity mentions render directly on the page while serializing cleanly to Markdown for persistence and streaming.
   - **Floating Selection Bubble Menu**: Selecting any passage pops a clean floating toolbar right above the selection with `Bold`, `Italic`, `Quote`, plus AI prose actions (`Rewrite`, `Expand`, `Summarize`).
   - **Raw Markdown Source Toggle**: Power-user escape hatch (`Source` toggle in the editor bar / header) that switches to a clean single-scroll raw Markdown `<textarea>` whenever needed, keeping full `MentionPicker` compatibility.
   - **Live Streaming Sync**: While `useStoryStreaming` appends streamed tokens, TipTap updates smoothly and auto-scrolls the outer canvas to keep the incoming prose in view; user edits immediately yield the stream just as before.
   - **`@Mention` Support**: Typing `@` inside TipTap opens a clean floating entity picker (Characters + Lorebooks) that inserts a styled link `[@Name](/world-vault?type=id)` matching `StorySandbox`'s existing entity-ID resolver regex.

2. **Prose & Beat Styling — Novel Literary Typography**
   - Comfortable serif book typography (`Fraunces` / literary serif, `leading-[1.78]`, generous paragraph spacing) matching Chat's novel prose quality, with a `Serif / Sans` font toggle in the `Display` popover.
   - **User / Director Beats (`> ...`)**: Styled as a refined subtle indigo-tinted callout bar with a thin left accent border and normal-weight readable prose (replacing the oversized bold-italic pull-quote style).
   - **Word Count & Reading Time**: Always visible in a quiet bottom-of-page status footer (including in WYSIWYG and Focus modes), alongside the optional Word Count Goal progress bar.

3. **Chapter Illustrations & Visual Atmosphere**
   - Add a **Collapsible Chapter Art Banner + Thumbnail Strip** (`StoryChapterArtBanner.jsx`) at the top of the chapter canvas.
   - Displays the latest generated illustration for the story (or falls back to the linked World's cover art with a subtle `World Cover` badge when no scene art exists yet).
   - Quick actions right on the banner: `Illustrate`, `Gallery (N)`, and `Hide / Show Art` (persisted in `localStorage` under `tnh_story_art_collapsed`).
   - When multiple illustrations exist, a compact horizontal thumbnail strip lets you switch the featured banner image or open the full `StoryGalleryModal`.

4. **Full Resizable Workspace, Focus Mode & Decluttered Bottom Dock**
   - **Fix `StorySidebar` overflow bug**: Add `min-w-0` to the `New story title...` input so the `+` and `Import` buttons never spill into the editor margin.
   - **Resizable Rails (`localStorage`-persisted, matching Chat)**:
     - Draggable right-edge resize handle on the left Stories/Chapters rail (`220–420px`, `tnh_story_sidebar_w`).
     - Wire `InspectorShell`'s existing resizable left-edge drag handle (`280–580px`, `tnh_story_inspector_w`).
   - **`T Display` Popover** (in `StoryHeader` / editor bar, persisted in `localStorage`):
     - Reading width: `Compact` (`max-w-2xl`) / `Standard` (`max-w-3xl`) / `Wide` (`max-w-5xl`).
     - Font size: `S` / `M` / `L`.
     - Typeface: `Serif` / `Sans`.
     - `Reset layout` button.
   - **Focus Mode (`Focus` button / `Ctrl+Shift+F`)**: Collapses both sidebars and dims non-essential chrome so only the prose canvas and a minimal floating bar remain.
   - **Decluttered Bottom Dock (`StoryActionBar`)**:
     - Move selection-based `Rewrite` / `Expand` / `Summarize` into the TipTap floating Bubble Menu (keeping a `Summarize Chapter` item in the `...` overflow menu when nothing is selected).
     - Keep Row 1 crisp: `Continue`, `Retry`, `Deck`, `Beats (N)`, `Illustrate`, `Tune`, `History`.

5. **Debounced Autosave, Save Status & Keyboard Shortcuts**
   - **Debounced Autosave**: Automatically saves `editorContent` to the active chapter `1.5s` after the user stops typing (paused while streaming or when switching chapters; flushes cleanly on chapter switch).
   - **Live Save Status Pill** in `StoryHeader`: `Saved` (muted emerald check) / `Unsaved` (amber dot) / `Saving...` (spinner), clickable for immediate manual save.
   - **Keyboard Shortcuts**:
     - `Ctrl/Cmd + S`: Immediate save (prevents browser Save dialog).
     - `Ctrl/Cmd + Enter`: Trigger `Continue` story (when not streaming).
     - `Ctrl/Cmd + B` / `I`: Bold / Italic (native TipTap + wired in Source mode).
     - `Ctrl/Cmd + Shift + F`: Toggle Focus Mode.

---

## Implementation Checklist

- [ ] **Step 1 · Dependencies**: Install `@tiptap/react`, `@tiptap/pm`, `@tiptap/starter-kit`, `@tiptap/extension-link`, `@tiptap/extension-placeholder`, and `tiptap-markdown` in `frontend_v2` via `bun add`.
- [ ] **Step 2 · TipTap Rich Story Editor (`StoryEditor.jsx`)**:
  - Build TipTap editor with Markdown serialization/deserialization, single-scroll container, floating Selection Bubble Menu (`Bold`, `Italic`, `Quote`, `Rewrite`, `Expand`, `Summarize`), inline `@mention` entity picker, and `Source` (Raw Markdown) escape-hatch toggle.
  - Keep `getSelection()` / `replaceSelection()` imperative handle so `StorySandbox`'s existing `StoryActionModal` (Rewrite / Expand / Summarize) works seamlessly in both WYSIWYG and Source modes.
  - Style novel literary prose & subtle indigo beat callouts in `frontend_v2/src/index.css`.
- [ ] **Step 3 · Collapsible Chapter Art Banner (`StoryChapterArtBanner.jsx`)**:
  - Render latest `storyImages` (or linked world `resolved_cover_image_path` fallback), thumbnail strip, and `Illustrate` / `Gallery` / `Hide` controls.
- [ ] **Step 4 · Resizable Workspace, Focus Mode, Display Popover & Sidebar Fix**:
  - Fix `StorySidebar.jsx` `min-w-0` overflow bug and add draggable resize handle.
  - Wire `InspectorShell` `width`/`onWidthChange` in `StorySandbox.jsx`.
  - Add `T Display` popover (width, font size, serif/sans, reset) and `Focus Mode` toggle in `StoryHeader.jsx`.
  - Declutter `StoryActionBar.jsx` (removing the 3 redundant icon-only AI edit buttons now handled by the floating Bubble Menu, adding `Summarize Chapter` to the header `...` menu).
- [ ] **Step 5 · Debounced Autosave & Keyboard Shortcuts**:
  - Add `1.5s` debounced autosave with `saveStatus` (`saved` | `dirty` | `saving`) pill in `StoryHeader.jsx`, plus `Ctrl/Cmd+S`, `Ctrl/Cmd+Enter`, and `Ctrl/Cmd+Shift+F`.
- [ ] **Step 6 · Tests & Live Chromium Verification**:
  - Update/add Vitest unit tests (`StoryEditor.test.jsx`, `StorySandbox` / `StoryActionBar` tests).
  - Run `bun run lint && bun run test && bun run build` (`bun run verify`).
  - Rebuild `tnhfantasy-frontend` container and visually verify Edit/WYSIWYG, floating Bubble Menu, Source toggle, Chapter Art banner, resizable rails, Display popover, Focus Mode, and autosave live in Chromium.
