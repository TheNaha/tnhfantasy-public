import React, { useMemo } from 'react';
import { AlertTriangle, Dices, Shuffle } from 'lucide-react';
import { MACRO_LABELS, resolveMacroDisplay, scanMacros } from '../../utils/macroTokens';

/**
 * Read-only macro-chip renderer for authored card/message text.
 *
 * Known fixed macros render as chips showing their RESOLVED value
 * (`{{user}}` → "Wren") with the raw token in the tooltip; rolled macros
 * (random/pick/roll) render as dice chips showing the expression (the
 * value is chosen at send/prompt time); unknown macros render as red
 * warning chips — the backend sends them verbatim, so a typo must be
 * visible instead of silent.
 *
 * Props: { text, ctx {user, char, persona, original, now} }
 */
export default function MacroText({ text, ctx = {} }) {
    // Callers pass fresh `buildMacroCtx({...})` literals every render, which
    // would defeat the useMemo below (chips rebuilt per parent render).
    // Stabilize on the fields resolution actually reads.
    const stableCtx = useMemo(
        () => ctx,
        // eslint-disable-next-line react-hooks/exhaustive-deps
        [ctx?.char, ctx?.user, ctx?.persona, ctx?.original],
    );
    const nodes = useMemo(() => {
        if (!text) return [];
        const spans = scanMacros(text);
        if (spans.length === 0) return [text];
        const out = [];
        let cursor = 0;
        spans.forEach((span, idx) => {
            if (span.start > cursor) out.push(text.slice(cursor, span.start));
            out.push(
                <MacroChip key={`${span.start}-${idx}`} span={span} ctx={stableCtx} />,
            );
            cursor = span.end;
        });
        if (cursor < text.length) out.push(text.slice(cursor));
        return out;
    }, [text, stableCtx]);

    if (!text) return null;
    return <>{nodes}</>;
}

function MacroChip({ span, ctx }) {
    if (!span.known) {
        return (
            <span
                className="inline-flex items-center gap-0.5 rounded-md bg-red-500/20 border border-red-400/40 text-red-200 px-1 mx-0.5 align-baseline text-[0.85em] font-mono"
                title={`Unknown macro ${span.raw} — sent to the model verbatim`}
                data-testid="macro-chip-unknown"
            >
                <AlertTriangle size={10} className="shrink-0" />
                {span.raw}
            </span>
        );
    }

    const resolved = resolveMacroDisplay(span, ctx);
    const label = MACRO_LABELS[span.kind] || span.kind;
    const display = resolved ?? span.raw;

    return (
        <span
            className="inline-flex items-center gap-0.5 rounded-md bg-cyan-500/15 border border-cyan-400/40 shadow-[0_0_10px_#22d3ee59] text-cyan-100 px-1 mx-0.5 align-baseline text-[0.9em]"
            title={`${span.raw} — ${label}${resolved ? ` → ${resolved}` : ''}`}
            data-testid={`macro-chip-${span.kind}`}
        >
            {span.kind === 'roll' ? (
                <Dices size={11} className="shrink-0" />
            ) : span.kind === 'random' || span.kind === 'pick' ? (
                <Shuffle size={11} className="shrink-0" />
            ) : null}
            <span className="truncate max-w-[16rem]">{display}</span>
        </span>
    );
}
