import { memo, useMemo, useState } from 'react';
import clsx from 'clsx';
import { Check, Copy, Terminal } from 'lucide-react';
import MacroText from '../common/MacroText';
import { copyToClipboard } from '../../utils/clipboard';

const IMAGE_RE = /!\[([^\]]*)\]\((https?:\/\/[^)\s]+|\/[^)\s]+)\)/g;
const FENCED_CODE_RE = /```([a-zA-Z0-9_+-]*)\n?([\s\S]*?)```/g;

function TerminalCodeBlock({ lang, code }) {
    const [copied, setCopied] = useState(false);
    const handleCopy = () => {
        copyToClipboard(code).then((ok) => {
            if (!ok) return;
            setCopied(true);
            setTimeout(() => setCopied(false), 1500);
        });
    };
    return (
        <div
            className="rounded-xl overflow-hidden border border-emerald-400/25 bg-[#07110d]/95 shadow-inner my-1"
            data-testid="terminal-code-block"
        >
            <div className="flex items-center justify-between px-3 py-1.5 bg-emerald-950/60 border-b border-emerald-400/20 text-2xs font-mono text-emerald-300/90">
                <span className="inline-flex items-center gap-1.5 uppercase tracking-wider">
                    <Terminal size={11} />
                    {lang || 'terminal'}
                </span>
                <button
                    type="button"
                    onClick={handleCopy}
                    className="no-touch-padding inline-flex items-center gap-1 px-1.5 py-0.5 rounded hover:bg-emerald-500/20 text-emerald-200/80 hover:text-emerald-100 transition-colors"
                    aria-label="Copy code block"
                >
                    {copied ? <Check size={11} /> : <Copy size={11} />}
                    <span>{copied ? 'Copied' : 'Copy'}</span>
                </button>
            </div>
            <pre className="p-3 overflow-x-auto text-[12.5px] leading-relaxed font-mono text-emerald-100/95 whitespace-pre">
                <code>{code}</code>
            </pre>
        </div>
    );
}

/**
 * Lazy-loaded inline image for SillyTavern card markdown (`![alt](url)`).
 * Silently hides itself if the remote image fails to load so broken external
 * hosts (e.g. expired imgchest links) never leave ugly broken-image icons.
 */
function InlineCardImage({ src, alt }) {
    const [failed, setFailed] = useState(false);
    if (failed || !src) return null;
    return (
        <img
            src={src}
            alt={alt || ''}
            loading="lazy"
            decoding="async"
            onError={() => setFailed(true)}
            className="my-2.5 max-h-80 w-auto max-w-full rounded-xl border border-white/10 shadow-md object-contain"
        />
    );
}

/**
 * Parse inline emphasis (`**bold**`, `*italic*`, `` `code` ``) inside a span
 * of prose or inside spoken dialogue without ever splitting a sentence into
 * separate block-level boxes.
 */
function renderInlineEmphasis(text, macroCtx, keyPrefix, { isDialogue = false, isNarrator = false } = {}) {
    if (!text) return null;
    // Matches **bold**, *italic* (single-line, non-greedy), or `code`
    const tokenRe = /(\*\*[^*\n]+?\*\*|\*[^*\n]+?\*|`[^`\n]+?`)/g;
    const nodes = [];
    let last = 0;
    let m;
    let idx = 0;

    while ((m = tokenRe.exec(text)) !== null) {
        if (m.index > last) {
            nodes.push(
                <MacroText key={`${keyPrefix}-t-${idx++}`} text={text.slice(last, m.index)} ctx={macroCtx} />
            );
        }
        const tok = m[0];
        if (tok.startsWith('**') && tok.endsWith('**')) {
            nodes.push(
                <strong
                    key={`${keyPrefix}-b-${idx++}`}
                    className={clsx(
                        'font-semibold',
                        isNarrator ? 'text-amber-50' : 'text-white',
                    )}
                >
                    <MacroText text={tok.slice(2, -2)} ctx={macroCtx} />
                </strong>
            );
        } else if (tok.startsWith('*') && tok.endsWith('*')) {
            nodes.push(
                <em
                    key={`${keyPrefix}-i-${idx++}`}
                    className={clsx(
                        'italic',
                        isDialogue
                            ? 'text-white/95'
                            : isNarrator
                                ? 'text-amber-100/90'
                                : 'text-slate-300/85',
                    )}
                >
                    <MacroText text={tok.slice(1, -1)} ctx={macroCtx} />
                </em>
            );
        } else if (tok.startsWith('`') && tok.endsWith('`')) {
            nodes.push(
                <code
                    key={`${keyPrefix}-c-${idx++}`}
                    className="px-1.5 py-0.5 rounded bg-white/10 border border-white/10 font-mono text-[0.88em] text-cyan-200"
                >
                    {tok.slice(1, -1)}
                </code>
            );
        }
        last = tokenRe.lastIndex;
    }

    if (last < text.length) {
        nodes.push(<MacroText key={`${keyPrefix}-e-${idx++}`} text={text.slice(last)} ctx={macroCtx} />);
    }
    return nodes;
}

/**
 * Parse a single paragraph into inline spoken-dialogue spans (`"..."` / `“...”`)
 * and narration spans, keeping every sentence flowing naturally in one `<p>`.
 */
function renderParagraphInline(line, macroCtx, keyPrefix, { isNarrator = false, isUser = false } = {}) {
    if (!line) return null;
    // Matches straight quotes ("...") or smart quotes (“...”)
    const quoteRe = /("[^"\n]+?"|“[^”\n]+?”)/g;
    const nodes = [];
    let last = 0;
    let m;
    let idx = 0;

    while ((m = quoteRe.exec(line)) !== null) {
        if (m.index > last) {
            nodes.push(
                <span
                    key={`${keyPrefix}-n-${idx++}`}
                    className={clsx(
                        isNarrator
                            ? 'text-amber-100/85'
                            : isUser
                                ? 'text-cyan-100/85'
                                : 'text-slate-300/90',
                    )}
                >
                    {renderInlineEmphasis(line.slice(last, m.index), macroCtx, `${keyPrefix}-ne-${idx}`, { isNarrator })}
                </span>
            );
        }
        const quoted = m[0];
        nodes.push(
            <span
                key={`${keyPrefix}-q-${idx++}`}
                className={clsx(
                    'font-normal',
                    isNarrator
                        ? 'text-amber-50 not-italic'
                        : isUser
                            ? 'text-white'
                            : 'text-white',
                )}
            >
                {renderInlineEmphasis(quoted, macroCtx, `${keyPrefix}-qe-${idx}`, { isDialogue: true, isNarrator })}
            </span>
        );
        last = quoteRe.lastIndex;
    }

    if (last < line.length) {
        nodes.push(
            <span
                key={`${keyPrefix}-t-${idx++}`}
                className={clsx(
                    isNarrator
                        ? 'text-amber-100/85'
                        : isUser
                            ? 'text-cyan-100/85'
                            : 'text-slate-300/90',
                )}
            >
                {renderInlineEmphasis(line.slice(last), macroCtx, `${keyPrefix}-te-${idx}`, { isNarrator })}
            </span>
        );
    }
    return nodes;
}

/**
 * Split raw content into ordered blocks of fenced code/terminal output,
 * paragraphs, and embedded markdown images.
 */
function parseBlocks(raw) {
    if (!raw || typeof raw !== 'string') return [];
    const normalized = raw.replace(/\r\n/g, '\n').trim();
    if (!normalized) return [];

    const blocks = [];
    const pushProseSegment = (segment) => {
        const rawParas = segment.split(/\n{2,}/);
        rawParas.forEach((para) => {
            const trimmed = para.trim();
            if (!trimmed) return;
            let cursor = 0;
            let m;
            IMAGE_RE.lastIndex = 0;
            const textParts = [];
            while ((m = IMAGE_RE.exec(trimmed)) !== null) {
                const before = trimmed.slice(cursor, m.index).trim();
                if (before) textParts.push(before);
                blocks.push({ type: 'image', alt: m[1] || '', src: m[2] });
                cursor = IMAGE_RE.lastIndex;
            }
            const after = trimmed.slice(cursor).trim();
            if (after) textParts.push(after);
            const joinedText = textParts.join(' ').trim();
            if (joinedText) {
                blocks.push({ type: 'paragraph', text: joinedText });
            }
        });
    };

    let cursor = 0;
    let cm;
    FENCED_CODE_RE.lastIndex = 0;
    while ((cm = FENCED_CODE_RE.exec(normalized)) !== null) {
        if (cm.index > cursor) {
            pushProseSegment(normalized.slice(cursor, cm.index));
        }
        blocks.push({
            type: 'code',
            lang: (cm[1] || '').trim(),
            code: (cm[2] || '').replace(/\n$/, ''),
        });
        cursor = FENCED_CODE_RE.lastIndex;
    }
    if (cursor < normalized.length) {
        pushProseSegment(normalized.slice(cursor));
    }
    return blocks;
}

const FONT_SIZE_CLASSES = {
    sm: 'text-[13.5px] leading-[1.65]',
    md: 'text-[15px] leading-[1.72]',
    lg: 'text-[17px] leading-[1.78]',
};

const TavernMessage = memo(function TavernMessage({
    content,
    alignRight = false,
    macroCtx,
    variant = 'default', // 'default' | 'narrator' | 'user'
    fontSize = 'md',
}) {
    const blocks = useMemo(() => parseBlocks(content), [content]);
    const isNarrator = variant === 'narrator';
    const isUser = variant === 'user' || alignRight;
    const sizeCls = FONT_SIZE_CLASSES[fontSize] || FONT_SIZE_CLASSES.md;

    if (!blocks.length) {
        return <span className={sizeCls}>{content}</span>;
    }

    return (
        <div
            className={clsx('flex flex-col gap-4 break-words', sizeCls)}
            style={!isUser ? { fontFamily: 'var(--world-prose-font, inherit)' } : undefined}
        >
            {blocks.map((block, bIdx) => {
                if (block.type === 'image') {
                    return <InlineCardImage key={`img-${bIdx}`} src={block.src} alt={block.alt} />;
                }
                if (block.type === 'code') {
                    return <TerminalCodeBlock key={`code-${bIdx}`} lang={block.lang} code={block.code} />;
                }
                const lines = block.text.split('\n').map((l) => l.trim()).filter(Boolean);
                if (lines.length <= 1) {
                    return (
                        <p key={`p-${bIdx}`}>
                            {renderParagraphInline(lines[0] || block.text, macroCtx, `p${bIdx}-l0`, { isNarrator, isUser })}
                        </p>
                    );
                }
                // Two-tier literary rhythm: single newlines inside a block render as
                // distinct beat paragraphs (10px gap) while blank-line blocks get 16px.
                return (
                    <div key={`g-${bIdx}`} className="flex flex-col gap-2.5">
                        {lines.map((line, lIdx) => (
                            <p key={`p-${bIdx}-${lIdx}`}>
                                {renderParagraphInline(line, macroCtx, `p${bIdx}-l${lIdx}`, { isNarrator, isUser })}
                            </p>
                        ))}
                    </div>
                );
            })}
        </div>
    );
});

export default TavernMessage;
