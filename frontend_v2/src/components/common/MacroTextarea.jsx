import React, { useCallback, useMemo, useRef } from 'react';
import { MACRO_CATALOG, resolveMacroDisplay, scanMacros } from '../../utils/macroTokens';

/**
 * Highlighted macro editor: transparent-text textarea over a backdrop
 * that renders the same text with chips. No contentEditable — the
 * textarea stays the single source of truth for value/caret/selection.
 *
 * Backdrop chips are sized to the RAW token text (invisible) with the
 * chip chrome painted around it, so line wrapping matches the textarea
 * exactly; the resolved value shows inside the chip paint via a
 * positioned overlay only when it fits the token width — otherwise the
 * chip paints the token itself. This keeps metrics identical to plain
 * text (the invariant that makes the overlay technique work).
 *
 * Props: { value, onChange, ctx, placeholder, rows, id, className, ariaLabel }
 */
const SHARED_TEXT_CLASSES =
    'font-sans text-sm leading-6 px-3 py-2 whitespace-pre-wrap break-words [tab-size:2]';

export default function MacroTextarea({
    value = '',
    onChange,
    ctx = {},
    placeholder = '',
    rows = 4,
    id,
    className = '',
    ariaLabel,
}) {
    // `value = ''` covers only undefined; a null from an API field would
    // throw in scanMacros/endsWith below. Normalize once here.
    const text = value ?? '';
    // Callers pass fresh ctx literals every render; stabilize on the fields
    // resolution reads so the backdrop memo isn't defeated per keystroke.
    const stableCtx = useMemo(
        () => ctx,
        // eslint-disable-next-line react-hooks/exhaustive-deps
        [ctx?.char, ctx?.user, ctx?.persona, ctx?.original],
    );
    const textareaRef = useRef(null);
    const backdropRef = useRef(null);

    const spans = useMemo(() => scanMacros(text), [text]);

    const syncScroll = useCallback(() => {
        const ta = textareaRef.current;
        const bd = backdropRef.current;
        if (!ta || !bd) return;
        bd.scrollTop = ta.scrollTop;
        bd.scrollLeft = ta.scrollLeft;
    }, []);

    const insertToken = useCallback(
        (token) => {
            const ta = textareaRef.current;
            const current = text || '';
            if (!ta) {
                onChange?.(current + token);
                return;
            }
            const start = ta.selectionStart ?? current.length;
            const end = ta.selectionEnd ?? current.length;
            const next = current.slice(0, start) + token + current.slice(end);
            onChange?.(next);
            requestAnimationFrame(() => {
                ta.focus();
                const pos = start + token.length;
                try {
                    ta.setSelectionRange(pos, pos);
                } catch {
                    /* selection APIs can throw in odd states; caret loss is non-fatal */
                }
            });
        },
        [text, onChange],
    );

    const backdropNodes = useMemo(() => {
        if (spans.length === 0) return [text];
        const out = [];
        let cursor = 0;
        spans.forEach((span, idx) => {
            if (span.start > cursor) out.push(text.slice(cursor, span.start));
            const resolved = resolveMacroDisplay(span, stableCtx);
            out.push(
                <span
                    key={`${span.start}-${idx}`}
                    className={
                        span.known
                            ? 'rounded bg-cyan-400/25 shadow-[inset_0_0_0_1px_rgba(34,211,238,0.5)]'
                            : 'rounded bg-red-400/30 shadow-[inset_0_0_0_1px_rgba(248,113,113,0.6)]'
                    }
                    title={span.known ? resolved || span.raw : `Unknown macro ${span.raw}`}
                >
                    {span.raw}
                </span>,
            );
            cursor = span.end;
        });
        if (cursor < text.length) out.push(text.slice(cursor));
        return out;
    }, [spans, text, stableCtx]);

    return (
        <div className={className}>
            <div className="relative rounded-lg border border-gray-600 bg-gray-800 focus-within:ring-2 focus-within:ring-blue-500 overflow-hidden">
                <div
                    ref={backdropRef}
                    aria-hidden="true"
                    className={`absolute inset-0 overflow-hidden pointer-events-none text-gray-200 ${SHARED_TEXT_CLASSES}`}
                >
                    {backdropNodes}
                    {/* Trailing newline guard: a final \n needs a height twin. */}
                    {text.endsWith('\n') ? ' ' : null}
                </div>
                <textarea
                    ref={textareaRef}
                    id={id}
                    aria-label={ariaLabel}
                    value={text}
                    onChange={(e) => onChange?.(e.target.value)}
                    onScroll={syncScroll}
                    placeholder={placeholder}
                    rows={rows}
                    spellCheck={false}
                    className={`relative w-full bg-transparent text-transparent caret-gray-100 placeholder:text-gray-500 selection:bg-cyan-500/40 focus:outline-none resize-y ${SHARED_TEXT_CLASSES}`}
                />
            </div>
            <div className="flex flex-wrap gap-1 mt-1" role="toolbar" aria-label="Insert template token">
                {MACRO_CATALOG.map((entry) => (
                    <button
                        key={entry.token}
                        type="button"
                        onClick={() => insertToken(entry.insert)}
                        title={`Insert ${entry.token} — ${entry.label}`}
                        className="rounded-md bg-white/5 border border-white/10 px-1.5 py-0.5 text-2xs font-mono text-cyan-200 hover:bg-cyan-500/20 transition-colors"
                    >
                        {entry.token}
                    </button>
                ))}
            </div>
        </div>
    );
}
