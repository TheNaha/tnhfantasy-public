import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
    Bold, Italic, Heading2, Quote, List, Link2, Code, Sparkles,
    Undo2, Redo2, PenLine, Maximize2, ScrollText, FileCode2, Eye,
    Users, BookOpen,
} from 'lucide-react';
import clsx from 'clsx';
import { useEditor, EditorContent } from '@tiptap/react';
import { BubbleMenu } from '@tiptap/react/menus';
import StarterKit from '@tiptap/starter-kit';
import Link from '@tiptap/extension-link';
import Placeholder from '@tiptap/extension-placeholder';
import { Markdown } from 'tiptap-markdown';
import MentionPicker from './MentionPicker';

/**
 * Rich WYSIWYG Story Editor (TipTap, Markdown in/out) with an optional
 * Raw Markdown Source escape hatch.
 *
 * - Default mode is live WYSIWYG prose: headings, italics, dialogue, subtle
 *   beat callouts (`> ...`), and `[@Name](/world-vault?type=id)` links render
 *   directly on the page while serializing cleanly to Markdown.
 * - Selecting text in WYSIWYG mode pops a floating BubbleMenu with formatting
 *   and AI prose actions (Rewrite, Expand, Summarize).
 * - Toggling Source mode switches to a single-scroll auto-growing `<textarea>`
 *   with formatting toolbar and MentionPicker.
 */

const SOURCE_TOOLBAR_ACTIONS = [
    { key: 'bold', icon: Bold, title: 'Bold', before: '**', after: '**', fallback: 'bold text' },
    { key: 'italic', icon: Italic, title: 'Italic', before: '_', after: '_', fallback: 'italic text' },
    { key: 'heading', icon: Heading2, title: 'Heading', before: '## ', after: '', fallback: 'Heading', lineStart: true },
    { key: 'quote', icon: Quote, title: 'Quote', before: '> ', after: '', fallback: 'Quoted text', lineStart: true },
    { key: 'list', icon: List, title: 'Bullet list', before: '- ', after: '', fallback: 'List item', lineStart: true },
    { key: 'code', icon: Code, title: 'Inline code', before: '`', after: '`', fallback: 'code' },
    { key: 'link', icon: Link2, title: 'Link', before: '[', after: '](https://)', fallback: 'link text' },
];

const READING_WIDTH_CLASS = {
    compact: 'max-w-2xl',
    standard: 'max-w-3xl',
    wide: 'max-w-5xl',
};

const FONT_SIZE_CLASS = {
    sm: 'text-[15px] sm:text-base',
    md: 'text-base sm:text-[18px]',
    lg: 'text-lg sm:text-[20px]',
};

export default React.memo(function StoryEditor({
    isSourceMode = false,
    onToggleSourceMode,
    // Legacy prop alias: if a caller passes `isPreviewMode={true}` without `isSourceMode`,
    // keep the WYSIWYG surface read-only so old callers remain safe.
    isPreviewMode = false,
    editorContent = '',
    onEditorChange,
    textareaRef,
    editorHandleRef,
    isStreaming = false,
    activeChapterId,
    wordCount = 0,
    readingTimeMinutes = 0,
    wordCountGoal = null,
    onAiAction,
    characters = [],
    lorebooks = [],
    readingWidth = 'standard',
    fontSize = 'md',
    fontFamily = 'serif',
    headerSlot = null,
}) {
    const scrollContainerRef = useRef(null);
    const sourceTextareaRef = useRef(null);
    const restoreTimerRef = useRef(null);
    const wasStreamingRef = useRef(false);
    const lastEmittedMarkdownRef = useRef(editorContent || '');
    const isSyncingFromPropRef = useRef(false);
    const onEditorChangeRef = useRef(onEditorChange);
    onEditorChangeRef.current = onEditorChange;

    // Inline @mention dropdown state for TipTap WYSIWYG mode
    const [mentionState, setMentionState] = useState({
        isOpen: false,
        query: '',
        from: 0,
        to: 0,
        top: 0,
        left: 0,
    });
    const [mentionIdx, setMentionIdx] = useState(0);

    const filteredMentions = useMemo(() => {
        if (!mentionState.isOpen) return [];
        const q = mentionState.query.toLowerCase();
        const chars = (characters || [])
            .filter((c) => (c.name || '').toLowerCase().includes(q))
            .map((c) => ({ ...c, _type: 'character', _icon: Users }));
        const books = (lorebooks || [])
            .filter((l) => (l.name || '').toLowerCase().includes(q))
            .map((l) => ({ ...l, _type: 'lorebook', _icon: BookOpen }));
        return [...chars, ...books].slice(0, 8);
    }, [characters, lorebooks, mentionState.isOpen, mentionState.query]);

    const extensions = useMemo(() => [
        StarterKit.configure({
            link: false,
            heading: { levels: [1, 2, 3] },
        }),
        Link.configure({
            openOnClick: false,
            autolink: true,
            HTMLAttributes: {
                class: 'story-entity-link',
            },
        }),
        Placeholder.configure({
            placeholder: 'Begin your story here — type @ to link characters or lore...',
        }),
        Markdown.configure({
            html: false,
            tightLists: true,
            bulletListMarker: '-',
            breaks: false,
            transformPastedText: true,
            transformCopiedText: true,
        }),
    ], []);

    const editor = useEditor({
        extensions,
        content: editorContent || '',
        editable: !isPreviewMode,
        editorProps: {
            attributes: {
                'aria-label': 'Chapter content',
                spellcheck: 'true',
            },
        },
        onUpdate: ({ editor: ed }) => {
            if (isSyncingFromPropRef.current) return;
            const md = ed.storage?.markdown?.getMarkdown?.() ?? ed.getText();
            lastEmittedMarkdownRef.current = md;
            onEditorChangeRef.current?.(md);
        },
    });

    // Keep TipTap editable flag synced with `isPreviewMode`
    useEffect(() => {
        if (!editor) return;
        editor.setEditable(!isPreviewMode);
    }, [editor, isPreviewMode]);

    // Sync external content changes (chapter switch, revision restore, streaming tokens, AI apply)
    useEffect(() => {
        if (!editor || isSourceMode) return;
        const incoming = editorContent || '';
        if (incoming === lastEmittedMarkdownRef.current) return;
        const currentMd = editor.storage?.markdown?.getMarkdown?.() ?? '';
        if (incoming === currentMd) {
            lastEmittedMarkdownRef.current = incoming;
            return;
        }
        isSyncingFromPropRef.current = true;
        try {
            editor.commands.setContent(incoming, { emitUpdate: false });
            lastEmittedMarkdownRef.current = incoming;
        } finally {
            isSyncingFromPropRef.current = false;
        }
    }, [editor, editorContent, isSourceMode]);

    // Detect `@query` before cursor in TipTap for inline entity linking
    useEffect(() => {
        if (!editor || isSourceMode || isPreviewMode) {
            setMentionState((s) => (s.isOpen ? { ...s, isOpen: false } : s));
            return;
        }
        const checkMention = () => {
            const { state, view } = editor;
            const { from, empty } = state.selection;
            if (!empty) {
                setMentionState((s) => (s.isOpen ? { ...s, isOpen: false } : s));
                return;
            }
            const $from = state.selection.$from;
            const textBefore = $from.parent.textBetween(0, $from.parentOffset, '\0', '\0');
            const match = textBefore.match(/(?:^|\s)@([\w\s]{0,24})$/);
            if (match) {
                const atOffset = match[0].indexOf('@');
                const startPos = from - (match[0].length - atOffset);
                try {
                    const coords = view.coordsAtPos(from);
                    const containerRect = scrollContainerRef.current?.getBoundingClientRect();
                    setMentionState({
                        isOpen: true,
                        query: match[1],
                        from: startPos,
                        to: from,
                        top: coords.bottom - (containerRect?.top ?? 0) + (scrollContainerRef.current?.scrollTop ?? 0) + 6,
                        left: Math.max(12, coords.left - (containerRect?.left ?? 0)),
                    });
                    setMentionIdx(0);
                } catch {
                    setMentionState((s) => (s.isOpen ? { ...s, isOpen: false } : s));
                }
            } else {
                setMentionState((s) => (s.isOpen ? { ...s, isOpen: false } : s));
            }
        };

        editor.on('selectionUpdate', checkMention);
        editor.on('update', checkMention);
        return () => {
            editor.off('selectionUpdate', checkMention);
            editor.off('update', checkMention);
        };
    }, [editor, isSourceMode, isPreviewMode]);

    const insertTipTapMention = useCallback((item) => {
        if (!editor || !item) return;
        const href = `/world-vault?${item._type}=${item.id}`;
        editor
            .chain()
            .focus()
            .deleteRange({ from: mentionState.from, to: mentionState.to })
            .insertContent([
                {
                    type: 'text',
                    text: `@${item.name}`,
                    marks: [{ type: 'link', attrs: { href } }],
                },
                { type: 'text', text: ' ' },
            ])
            .run();
        setMentionState((s) => ({ ...s, isOpen: false }));
    }, [editor, mentionState.from, mentionState.to]);

    // Keyboard navigation for TipTap @mention popover
    useEffect(() => {
        if (!mentionState.isOpen || filteredMentions.length === 0) return;
        const onKeyDown = (e) => {
            if (e.key === 'ArrowDown') {
                e.preventDefault();
                setMentionIdx((i) => (i + 1) % filteredMentions.length);
            } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                setMentionIdx((i) => (i - 1 + filteredMentions.length) % filteredMentions.length);
            } else if (e.key === 'Enter' || e.key === 'Tab') {
                e.preventDefault();
                insertTipTapMention(filteredMentions[mentionIdx]);
            } else if (e.key === 'Escape') {
                e.preventDefault();
                setMentionState((s) => ({ ...s, isOpen: false }));
            }
        };
        window.addEventListener('keydown', onKeyDown, true);
        return () => window.removeEventListener('keydown', onKeyDown, true);
    }, [mentionState.isOpen, filteredMentions, mentionIdx, insertTipTapMention]);

    // Expose imperative handle so StorySandbox's Rewrite / Expand / Summarize / Illustrate
    // work seamlessly in BOTH TipTap WYSIWYG and Source Markdown modes.
    useEffect(() => {
        if (!editorHandleRef) return;
        editorHandleRef.current = {
            getSelection: () => {
                if (isSourceMode && sourceTextareaRef.current) {
                    const { selectionStart: s, selectionEnd: e, value } = sourceTextareaRef.current;
                    if (s !== e) {
                        return { mode: 'source', start: s, end: e, text: value.substring(s, e) };
                    }
                    return null;
                }
                if (editor) {
                    const { from, to } = editor.state.selection;
                    if (from !== to) {
                        const text = editor.state.doc.textBetween(from, to, '\n\n');
                        if (text.trim()) {
                            return { mode: 'tiptap', start: from, end: to, text };
                        }
                    }
                }
                return null;
            },
            replaceSelection: (replacement, opts = {}) => {
                const { mode, start, end, insertAtCursor = false } = opts;
                if (mode === 'tiptap' && editor && !isSourceMode) {
                    const docSize = editor.state.doc.content.size;
                    const safeFrom = Math.max(0, Math.min(start ?? docSize, docSize));
                    const safeTo = Math.max(safeFrom, Math.min(end ?? docSize, docSize));
                    if (insertAtCursor) {
                        editor.chain().focus().insertContentAt(safeTo, `\n\n${replacement}\n\n`).run();
                    } else {
                        editor.chain().focus().insertContentAt({ from: safeFrom, to: safeTo }, replacement).run();
                    }
                    const nextMd = editor.storage?.markdown?.getMarkdown?.() ?? editor.getText();
                    lastEmittedMarkdownRef.current = nextMd;
                    return nextMd;
                }
                // Source mode or whole-document fallback
                const cur = editorContent || '';
                const safeStart = Math.max(0, Math.min(start ?? cur.length, cur.length));
                const safeEnd = Math.max(safeStart, Math.min(end ?? cur.length, cur.length));
                let next;
                if (!insertAtCursor && start != null && end != null && start !== end) {
                    next = cur.slice(0, safeStart) + replacement + cur.slice(safeEnd);
                } else {
                    const sepBefore = safeStart > 0 && !/\n\n$/.test(cur.slice(0, safeStart)) ? '\n\n' : '';
                    next = cur.slice(0, safeStart) + sepBefore + replacement + '\n\n' + cur.slice(safeStart);
                }
                return next.replace(/\n{4,}/g, '\n\n\n');
            },
            focus: () => {
                if (isSourceMode) sourceTextareaRef.current?.focus();
                else editor?.commands?.focus();
            },
        };
        return () => {
            if (editorHandleRef) editorHandleRef.current = null;
        };
    }, [editor, editorHandleRef, isSourceMode, editorContent]);

    // Cleanup any pending caret-restore timers
    useEffect(() => () => {
        if (restoreTimerRef.current !== null) {
            clearTimeout(restoreTimerRef.current);
            restoreTimerRef.current = null;
        }
    }, []);

    // Single-scroll auto-grow for Source Markdown `<textarea>` (no 70vh trap!)
    const resizeSourceTextarea = useCallback(() => {
        const el = sourceTextareaRef.current;
        if (!el) return;
        el.style.height = 'auto';
        el.style.height = `${Math.max(360, el.scrollHeight)}px`;
    }, []);

    useEffect(() => {
        if (isSourceMode) resizeSourceTextarea();
    }, [editorContent, isSourceMode, resizeSourceTextarea]);

    // Auto-scroll the outer single-scroll canvas while streaming or right as Continue finishes
    useEffect(() => {
        const container = scrollContainerRef.current;
        if ((isStreaming || wasStreamingRef.current) && container) {
            requestAnimationFrame(() => {
                if (scrollContainerRef.current) {
                    scrollContainerRef.current.scrollTop = scrollContainerRef.current.scrollHeight;
                }
            });
        }
        wasStreamingRef.current = Boolean(isStreaming);
    }, [editorContent, isStreaming]);

    // Source-mode @mention insert
    const handleSelectSourceEntity = useCallback((item, startIndex, endIndex) => {
        const textBefore = editorContent.slice(0, startIndex);
        const textAfter = editorContent.slice(endIndex);
        const link = `[@${item.name}](/world-vault?${item._type}=${item.id})`;
        onEditorChange?.(textBefore + link + textAfter);

        if (restoreTimerRef.current !== null) clearTimeout(restoreTimerRef.current);
        restoreTimerRef.current = setTimeout(() => {
            restoreTimerRef.current = null;
            const textarea = sourceTextareaRef.current || textareaRef?.current;
            if (!textarea) return;
            textarea.focus();
            textarea.selectionStart = textarea.selectionEnd = startIndex + link.length;
        }, 0);
    }, [editorContent, onEditorChange, textareaRef]);

    // Source-mode formatting toolbar
    const applySourceFormat = useCallback((action) => {
        const el = sourceTextareaRef.current;
        if (!el) return;
        const { selectionStart: start, selectionEnd: end } = el;
        const value = el.value;

        const restore = (caretStart, caretEnd) => {
            if (restoreTimerRef.current !== null) clearTimeout(restoreTimerRef.current);
            restoreTimerRef.current = setTimeout(() => {
                restoreTimerRef.current = null;
                const node = sourceTextareaRef.current;
                if (!node) return;
                node.focus();
                node.selectionStart = caretStart;
                node.selectionEnd = caretEnd;
            }, 0);
        };

        if (action.lineStart) {
            const lineStart = value.lastIndexOf('\n', Math.max(0, start - 1)) + 1;
            const newlineAfter = value.indexOf('\n', end);
            const lineEnd = newlineAfter === -1 ? value.length : newlineAfter;
            const target = value.slice(lineStart, lineEnd);
            const next = value.slice(0, lineStart) + action.before + target + action.after + value.slice(lineEnd);
            onEditorChange?.(next);
            restore(
                lineStart + action.before.length,
                lineStart + action.before.length + target.length,
            );
            return;
        }

        const selected = value.slice(start, end) || action.fallback;
        const next = value.slice(0, start) + action.before + selected + action.after + value.slice(end);
        onEditorChange?.(next);
        const caret = start + action.before.length;
        restore(caret, caret + selected.length);
    }, [onEditorChange]);

    const widthCls = READING_WIDTH_CLASS[readingWidth] || READING_WIDTH_CLASS.standard;
    const sizeCls = FONT_SIZE_CLASS[fontSize] || FONT_SIZE_CLASS.md;
    const fontCls = fontFamily === 'sans' ? 'font-sans' : 'font-serif';

    const toolBtnCls = (active = false) => clsx(
        'p-1.5 rounded-md transition-colors disabled:opacity-35 disabled:cursor-not-allowed',
        active
            ? 'bg-indigo-500/20 text-indigo-200'
            : 'text-gray-400 hover:text-gray-100 hover:bg-white/5',
    );

    return (
        <div
            ref={scrollContainerRef}
            className="flex-1 min-h-0 overflow-y-auto custom-scrollbar flex justify-center px-4 sm:px-6 lg:px-10 py-4 lg:py-6 relative"
            data-color-mode="dark"
        >
            {!activeChapterId ? (
                <div className="flex items-center justify-center text-gray-500 h-full">
                    <p className="text-sm">Select or create a chapter to start writing</p>
                </div>
            ) : (
                <div className={clsx('w-full relative flex flex-col pb-10 transition-[max-width] duration-200', widthCls)}>
                    {/* Optional collapsible Chapter Art Banner */}
                    {headerSlot}

                    {/* Source-mode MentionPicker */}
                    {isSourceMode && (
                        <MentionPicker
                            textareaRef={textareaRef}
                            editorContent={editorContent}
                            onSelect={handleSelectSourceEntity}
                        />
                    )}

                    {/* Main Document Surface */}
                    <div className="w-full bg-gray-900/35 rounded-2xl border border-white/[0.08] shadow-xl relative flex flex-col">
                        {/* Clean Minimal Top Toolbar */}
                        {!isPreviewMode && (
                            <div
                                className="flex items-center justify-between gap-2 border-b border-white/[0.07] px-3 py-1.5 shrink-0 bg-gray-900/40 rounded-t-2xl"
                                role="toolbar"
                                aria-label="Formatting"
                            >
                                {isSourceMode ? (
                                    <div className="flex items-center gap-0.5 flex-wrap">
                                        {SOURCE_TOOLBAR_ACTIONS.map(({ key, icon: Icon, title }) => (
                                            <button
                                                key={key}
                                                type="button"
                                                onClick={() => applySourceFormat(SOURCE_TOOLBAR_ACTIONS.find((a) => a.key === key))}
                                                disabled={isStreaming}
                                                title={title}
                                                aria-label={title}
                                                className={toolBtnCls(false)}
                                            >
                                                <Icon size={14} />
                                            </button>
                                        ))}
                                    </div>
                                ) : (
                                    <div className="flex items-center gap-0.5 flex-wrap">
                                        <button
                                            type="button"
                                            onClick={() => editor?.chain().focus().toggleBold().run()}
                                            disabled={!editor || isStreaming}
                                            title="Bold (Ctrl+B)"
                                            aria-label="Bold"
                                            className={toolBtnCls(editor?.isActive('bold'))}
                                        >
                                            <Bold size={14} />
                                        </button>
                                        <button
                                            type="button"
                                            onClick={() => editor?.chain().focus().toggleItalic().run()}
                                            disabled={!editor || isStreaming}
                                            title="Italic (Ctrl+I)"
                                            aria-label="Italic"
                                            className={toolBtnCls(editor?.isActive('italic'))}
                                        >
                                            <Italic size={14} />
                                        </button>
                                        <button
                                            type="button"
                                            onClick={() => editor?.chain().focus().toggleHeading({ level: 2 }).run()}
                                            disabled={!editor || isStreaming}
                                            title="Section Heading"
                                            aria-label="Heading"
                                            className={toolBtnCls(editor?.isActive('heading', { level: 2 }))}
                                        >
                                            <Heading2 size={14} />
                                        </button>
                                        <button
                                            type="button"
                                            onClick={() => editor?.chain().focus().toggleBlockquote().run()}
                                            disabled={!editor || isStreaming}
                                            title="Story Beat / Callout"
                                            aria-label="Quote"
                                            className={toolBtnCls(editor?.isActive('blockquote'))}
                                        >
                                            <Quote size={14} />
                                        </button>
                                        <button
                                            type="button"
                                            onClick={() => editor?.chain().focus().toggleBulletList().run()}
                                            disabled={!editor || isStreaming}
                                            title="Bullet list"
                                            aria-label="Bullet list"
                                            className={toolBtnCls(editor?.isActive('bulletList'))}
                                        >
                                            <List size={14} />
                                        </button>
                                        <div className="w-px h-4 bg-white/10 mx-1" />
                                        <button
                                            type="button"
                                            onClick={() => editor?.chain().focus().undo().run()}
                                            disabled={!editor || !editor.can().undo() || isStreaming}
                                            title="Undo (Ctrl+Z)"
                                            aria-label="Undo"
                                            className={toolBtnCls(false)}
                                        >
                                            <Undo2 size={14} />
                                        </button>
                                        <button
                                            type="button"
                                            onClick={() => editor?.chain().focus().redo().run()}
                                            disabled={!editor || !editor.can().redo() || isStreaming}
                                            title="Redo (Ctrl+Shift+Z)"
                                            aria-label="Redo"
                                            className={toolBtnCls(false)}
                                        >
                                            <Redo2 size={14} />
                                        </button>
                                    </div>
                                )}

                                {onToggleSourceMode && (
                                    <button
                                        type="button"
                                        onClick={onToggleSourceMode}
                                        className={clsx(
                                            'inline-flex items-center gap-1.5 px-2 py-1 rounded-md text-2xs font-medium transition-colors border',
                                            isSourceMode
                                                ? 'bg-amber-500/15 text-amber-200 border-amber-500/30'
                                                : 'text-gray-400 border-transparent hover:text-gray-200 hover:bg-white/5',
                                        )}
                                        title={isSourceMode ? 'Switch to Rich Prose Editor' : 'View / Edit Raw Markdown Source'}
                                        aria-label={isSourceMode ? 'Rich Editor' : 'Markdown Source'}
                                    >
                                        {isSourceMode ? (
                                            <><Eye size={12} /> <span>Rich</span></>
                                        ) : (
                                            <><FileCode2 size={12} /> <span>Source</span></>
                                        )}
                                    </button>
                                )}
                            </div>
                        )}

                        {/* Floating Selection Bubble Menu (WYSIWYG mode only) */}
                        {editor && !isSourceMode && !isPreviewMode && (
                            <BubbleMenu
                                editor={editor}
                                options={{ placement: 'top' }}
                                className="flex items-center gap-0.5 px-1.5 py-1 rounded-xl bg-gray-900/95 backdrop-blur-xl border border-white/15 shadow-2xl text-xs z-40"
                            >
                                <button
                                    type="button"
                                    onClick={() => editor.chain().focus().toggleBold().run()}
                                    className={toolBtnCls(editor.isActive('bold'))}
                                    title="Bold"
                                >
                                    <Bold size={13} />
                                </button>
                                <button
                                    type="button"
                                    onClick={() => editor.chain().focus().toggleItalic().run()}
                                    className={toolBtnCls(editor.isActive('italic'))}
                                    title="Italic"
                                >
                                    <Italic size={13} />
                                </button>
                                <button
                                    type="button"
                                    onClick={() => editor.chain().focus().toggleBlockquote().run()}
                                    className={toolBtnCls(editor.isActive('blockquote'))}
                                    title="Beat Callout"
                                >
                                    <Quote size={13} />
                                </button>
                                {onAiAction && (
                                    <>
                                        <div className="w-px h-4 bg-white/15 mx-1" />
                                        <button
                                            type="button"
                                            onClick={() => onAiAction('rewrite')}
                                            disabled={isStreaming}
                                            className="inline-flex items-center gap-1 px-2 py-1 rounded-lg text-indigo-300 hover:bg-indigo-500/20 font-medium transition-colors disabled:opacity-40"
                                            title="Rewrite selection with AI"
                                        >
                                            <PenLine size={12} />
                                            <span>Rewrite</span>
                                        </button>
                                        <button
                                            type="button"
                                            onClick={() => onAiAction('expand')}
                                            disabled={isStreaming}
                                            className="inline-flex items-center gap-1 px-2 py-1 rounded-lg text-purple-300 hover:bg-purple-500/20 font-medium transition-colors disabled:opacity-40"
                                            title="Expand selection with AI"
                                        >
                                            <Maximize2 size={12} />
                                            <span>Expand</span>
                                        </button>
                                        <button
                                            type="button"
                                            onClick={() => onAiAction('summarize')}
                                            disabled={isStreaming}
                                            className="inline-flex items-center gap-1 px-2 py-1 rounded-lg text-emerald-300 hover:bg-emerald-500/20 font-medium transition-colors disabled:opacity-40"
                                            title="Summarize selection with AI"
                                        >
                                            <ScrollText size={12} />
                                            <span>Summarize</span>
                                        </button>
                                    </>
                                )}
                            </BubbleMenu>
                        )}

                        {/* Editor Body */}
                        {isSourceMode ? (
                            <textarea
                                ref={(node) => {
                                    sourceTextareaRef.current = node;
                                    if (typeof textareaRef === 'function') textareaRef(node);
                                    else if (textareaRef) textareaRef.current = node;
                                }}
                                value={editorContent}
                                onChange={(e) => onEditorChange?.(e.target.value)}
                                aria-label="Chapter content"
                                placeholder="Begin your story here (Markdown supported)..."
                                className={clsx(
                                    'w-full min-h-[360px] bg-transparent px-6 sm:px-9 py-6 text-gray-100 leading-relaxed resize-none outline-none story-editor-textarea font-mono text-sm',
                                )}
                            />
                        ) : (
                            <div
                                className={clsx(
                                    'story-tiptap-prose px-6 sm:px-10 py-7 sm:py-8 cursor-text',
                                    fontCls,
                                    sizeCls,
                                )}
                                onClick={(e) => {
                                    if (editor && e.target === e.currentTarget) {
                                        editor.commands.focus('end');
                                    }
                                }}
                            >
                                <EditorContent editor={editor} />
                            </div>
                        )}
                    </div>

                    {/* Inline TipTap @Mention Popover */}
                    {mentionState.isOpen && filteredMentions.length > 0 && !isSourceMode && (
                        <div
                            className="absolute z-50 bg-gray-900/95 backdrop-blur-xl border border-white/15 rounded-xl shadow-2xl overflow-hidden min-w-[220px]"
                            style={{ top: mentionState.top, left: mentionState.left }}
                        >
                            <div className="px-3 py-1.5 bg-white/[0.03] border-b border-white/5 text-3xs text-gray-400 uppercase tracking-wider font-semibold">
                                Link World Entity
                            </div>
                            <div className="max-h-52 overflow-y-auto py-1">
                                {filteredMentions.map((item, idx) => {
                                    const Icon = item._icon;
                                    return (
                                        <button
                                            key={`${item._type}-${item.id}`}
                                            type="button"
                                            onMouseDown={(e) => {
                                                e.preventDefault();
                                                insertTipTapMention(item);
                                            }}
                                            className={clsx(
                                                'w-full flex items-center gap-2 px-3 py-1.5 text-left text-xs transition-colors',
                                                idx === mentionIdx
                                                    ? 'bg-indigo-500/25 text-white'
                                                    : 'text-gray-300 hover:bg-white/5',
                                            )}
                                        >
                                            <Icon size={13} className="text-indigo-400 shrink-0" />
                                            <span className="truncate flex-1">{item.name}</span>
                                            <span className="text-3xs text-gray-500 uppercase">{item._type}</span>
                                        </button>
                                    );
                                })}
                            </div>
                        </div>
                    )}

                    {/* Quiet Always-Visible Status Footer (Word Count + Reading Time + Goal) */}
                    <div className="flex items-center justify-between text-xs text-gray-500 mt-3 px-1">
                        <span>{wordCount?.toLocaleString?.() || 0} words</span>
                        <span>{readingTimeMinutes || 0} min read</span>
                    </div>

                    {!!wordCountGoal && !isPreviewMode && (
                        <div className="mt-1.5 px-1">
                            <div className="flex items-center justify-between text-xs mb-1">
                                <span className={wordCount >= wordCountGoal ? 'text-emerald-400' : 'text-sky-400'}>
                                    Goal: {Math.min(100, Math.round((wordCount / wordCountGoal) * 100))}%
                                </span>
                                <span className="text-gray-600">of {wordCountGoal.toLocaleString()} words</span>
                            </div>
                            <div className="h-1 rounded-full bg-gray-800 overflow-hidden">
                                <div
                                    className={`h-full rounded-full transition-all duration-500 ${wordCount >= wordCountGoal ? 'bg-emerald-500' : 'bg-sky-500'}`}
                                    style={{ width: `${Math.min(100, (wordCount / wordCountGoal) * 100)}%` }}
                                />
                            </div>
                        </div>
                    )}

                    {isStreaming && (
                        <div className="flex items-center gap-2 text-indigo-400 font-serif mt-4 story-stream-pulse">
                            <Sparkles size={16} />
                            <span>The AI is weaving the next thread...</span>
                        </div>
                    )}
                </div>
            )}
        </div>
    );
});
