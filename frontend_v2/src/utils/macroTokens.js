/**
 * Tavern macro scanning for chip rendering.
 *
 * Mirrors the backend expander (`services/chat_utils.py`:
 * `substitute_tavern_vars` + `KNOWN_MACROS`). The scanner classifies
 * top-level macro spans in authored text so editors/messages can render
 * them as chips instead of raw braces; `resolveMacroDisplay` additionally
 * resolves FIXED macros (char/user/persona/time/date/newline/original)
 * for DISPLAY only — prompt substitution still happens server-side at
 * prompt-build, and storage keeps the raw `{{char}}` tokens.
 *
 * Nested macros (`{{random::{{char}}}}`) scan as ONE outer span; the
 * backend resolves inner-first at expansion time.
 */

export const KNOWN_MACRO_KINDS = new Set([
    'char',
    'user',
    'persona',
    'original',
    'time',
    'date',
    'random',
    'pick',
    'roll',
    'newline',
]);

export const MACRO_LABELS = {
    char: 'Character name',
    user: 'Your persona name',
    persona: 'Your persona description',
    original: 'Original character prompt',
    time: 'Current UTC time',
    date: 'Current UTC date',
    random: 'Random pick (rolled when sent)',
    pick: 'Random pick (rolled when sent)',
    roll: 'Dice roll (rolled when sent)',
    newline: 'Literal newline',
};

export const MACRO_CATALOG = [
    { token: '{{user}}', label: 'You (persona)', insert: '{{user}}' },
    { token: '{{char}}', label: 'Character', insert: '{{char}}' },
    { token: '{{persona}}', label: 'Persona text', insert: '{{persona}}' },
    { token: '{{time}}', label: 'Time now', insert: '{{time}}' },
    { token: '{{date}}', label: 'Date now', insert: '{{date}}' },
    { token: '{{random::a::b}}', label: 'Random pick', insert: '{{random::option A::option B}}' },
    { token: '{{roll::2d6}}', label: 'Dice roll', insert: '{{roll::2d6}}' },
    { token: '{{newline}}', label: 'Newline', insert: '{{newline}}' },
];
/**
 * Build the macro display context for a surface. `char` is the owning
 * character's name ('' when none — MacroText then renders the raw token
 * in the chip instead of a blank). `user` falls back to the persona name
 * the caller knows, matching how the backend resolves at send time.
 */
export function buildMacroCtx({ char = '', user = '', persona = '' } = {}) {
    return {
        char: typeof char === 'string' ? char : char?.name || '',
        user: user || 'User',
        persona: typeof persona === 'string' ? persona : persona?.description || '',
    };
}

const MAX_SCAN = 2000;

function macroName(rawInner) {
    const inner = rawInner.trim();
    if (!inner) return '';
    const sep = inner.indexOf('::');
    if (sep !== -1) return inner.slice(0, sep).trim().toLowerCase();
    const colon = inner.indexOf(':');
    if (colon !== -1) return inner.slice(0, colon).trim().toLowerCase();
    const space = inner.indexOf(' ');
    return (space === -1 ? inner : inner.slice(0, space)).trim().toLowerCase();
}

/**
 * Scan `text` for macro spans.
 *
 * Returns [{start, end, raw, inner, name, kind, known}] where `end` is
 * exclusive, `kind` is the macro name or 'unknown', and `known` is true
 * when the backend expander understands the token. Legacy single-brace
 * `{user}`/`{char}` forms scan too (kind from the fixed set only).
 */
export function scanMacros(text) {
    const spans = [];
    if (!text || typeof text !== 'string') return spans;

    const n = text.length;
    // Precompute every `{{` / `}}` position once (linear), so span
    // matching below is pointer arithmetic. The previous version
    // re-searched from each unclosed open — quadratic on hostile text
    // (5000 unclosed `{{` froze the editor for seconds).
    const opens = [];
    for (let p = text.indexOf('{{'); p !== -1; p = text.indexOf('{{', p + 2)) opens.push(p);
    const closes = [];
    for (let p = text.indexOf('}}'); p !== -1; p = text.indexOf('}}', p + 2)) closes.push(p);

    let oi = 0; // index into opens
    let ci = 0; // index into closes
    let i = 0;
    const advanceCi = (pos) => { while (ci < closes.length && closes[ci] < pos) ci += 1; };

    while (i < n) {
        while (oi < opens.length && opens[oi] < i) oi += 1;
        const nextOpen = oi < opens.length ? opens[oi] : -1;
        const nextBrace = text.indexOf('{', i);
        if (nextOpen === -1 && nextBrace === -1) break;

        // Prefer the double-brace form at the earliest position.
        let start;
        let double = false;
        if (nextOpen !== -1 && (nextBrace === -1 || nextOpen <= nextBrace)) {
            start = nextOpen;
            double = true;
        } else {
            start = nextBrace;
        }

        if (double) {
            // Match via the precomputed arrays: walk opens/closes from
            // (start, start+2), counting depth. The MAX_SCAN window
            // still caps a single span's length.
            const limit = Math.min(n, start + MAX_SCAN);
            let depth = 1;
            let oj = oi; // opens[oi] === start
            let cj = ci;
            while (cj < closes.length && closes[cj] < start + 2) cj += 1;
            let end = -1;
            while (cj < closes.length && closes[cj] < limit) {
                const no = oj + 1 < opens.length ? opens[oj + 1] : -1;
                if (no !== -1 && no < closes[cj] && no < limit) {
                    depth += 1;
                    oj += 1;
                    continue;
                }
                depth -= 1;
                if (depth === 0) {
                    end = closes[cj] + 2;
                    break;
                }
                cj += 1;
            }
            if (end === -1) {
                i = start + 2;
                oi += 1;
                continue;
            }
            const raw = text.slice(start, end);
            const inner = raw.slice(2, -2);
            const name = macroName(inner);
            const known = KNOWN_MACRO_KINDS.has(name);
            spans.push({ start, end, raw, inner, name, kind: known ? name : 'unknown', known });
            i = end;
            while (oi < opens.length && opens[oi] < i) oi += 1;
            advanceCi(i);
        } else {
            // Single-brace legacy: only {char}/{user}/{persona} count.
            const close = text.indexOf('}', start + 1);
            if (close === -1 || close - start > 24) {
                i = start + 1;
                continue;
            }
            const inner = text.slice(start + 1, close).trim().toLowerCase();
            if (inner === 'char' || inner === 'user' || inner === 'persona') {
                spans.push({
                    start,
                    end: close + 1,
                    raw: text.slice(start, close + 1),
                    inner,
                    name: inner,
                    kind: inner,
                    known: true,
                });
                i = close + 1;
            } else {
                i = start + 1;
            }
        }
    }
    return spans;
}

/**
 * Resolve a macro span for display. Returns the display value or null when
 * the token is rolled at send time (random/pick/roll) or unresolvable.
 */
export function resolveMacroDisplay(span, ctx = {}) {
    if (!span || !span.known) return null;
    switch (span.kind) {
        case 'user':
            return ctx.user || 'User';
        case 'char':
            return ctx.char || null;
        case 'persona':
            return ctx.persona || null;
        case 'original':
            return ctx.original || null;
        case 'time':
        case 'date': {
            const now = ctx.now instanceof Date ? ctx.now : new Date();
            // UTC to match the backend expander's clock.
            if (span.kind === 'time') {
                return `${String(now.getUTCHours()).padStart(2, '0')}:${String(now.getUTCMinutes()).padStart(2, '0')}`;
            }
            return now.toISOString().slice(0, 10);
        }
        case 'newline':
            return '↵';
        default:
            return null; // random / pick / roll
    }
}
