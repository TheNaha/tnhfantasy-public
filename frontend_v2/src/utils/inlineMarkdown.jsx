const INLINE_MD_RE = /(\*\*\*[^*]+\*\*\*|\*\*[^*]+\*\*|\*[^*\n]+\*)/g;

/**
 * Lightweight, safe inline markdown renderer (no raw HTML injection).
 * Converts ***bold italic***, **bold**, and *italic* segments into React nodes.
 */
export function renderInlineMarkdown(text) {
    const src = String(text ?? '');
    if (!src.includes('*')) return src;
    const parts = src.split(INLINE_MD_RE);
    return parts.map((part, idx) => {
        if (part.startsWith('***') && part.endsWith('***') && part.length > 6) {
            return <strong key={idx}><em>{part.slice(3, -3)}</em></strong>;
        }
        if (part.startsWith('**') && part.endsWith('**') && part.length > 4) {
            return <strong key={idx}>{part.slice(2, -2)}</strong>;
        }
        if (part.startsWith('*') && part.endsWith('*') && part.length > 2) {
            return <em key={idx}>{part.slice(1, -1)}</em>;
        }
        return part;
    });
}
