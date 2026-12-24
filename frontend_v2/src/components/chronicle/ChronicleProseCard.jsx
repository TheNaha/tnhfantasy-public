import { memo, useState } from 'react';
import clsx from 'clsx';
import {
    BookOpen, Clapperboard, Expand, History, ImageIcon, Loader2, MapPin,
    Pencil, RefreshCw, Sparkles, Trash2, Users, Volume2, AlignLeft
} from 'lucide-react';
import toast from 'react-hot-toast';
import { chronicleApi } from '../../api/chronicleApi';
import { awaitJobText } from '../../hooks/useLLMJobResult';
import { useConfirmation } from '../../store/confirmationStore';
import { renderInlineMarkdown } from '../../utils/inlineMarkdown';

const FONT_SIZE_CLS = {
    sm: 'text-sm leading-relaxed',
    md: 'text-base leading-[1.8]',
    lg: 'text-lg leading-[1.85]',
};

const ChronicleProseCard = memo(function ChronicleProseCard({
    msg,
    chatId,
    fontSize = 'md',
    onOpenFocusEditor,
    onContinueFromProse,
    onIllustrate,
    onGenerateTTS,
    onDelete,
    onProseUpdated,
    ttsEnabled = false,
}) {
    const [busyAction, setBusyAction] = useState(null);
    const { confirm } = useConfirmation();
    const meta = msg.message_metadata || {};
    const isCutaway = Boolean(meta.is_cutaway) || meta.visibility === 'offscreen_cutaway';
    const cutawayLocation = meta.cutaway_location_label || 'Off-screen';
    const cutawayCast = Array.isArray(meta.cutaway_character_names) ? meta.cutaway_character_names : [];
    const revisions = Array.isArray(meta.revisions) ? meta.revisions : [];
    const povLabel = meta.prose_pov === 'second_person' ? '2nd person' : '3rd person';
    // Lived (state-bearing) prose cannot be rewritten in place; only authored
    // book-only passages accept edits or AI rewrites.
    const editable = Boolean(meta.book_only || meta.skip_state_update);

    const paragraphs = String(msg.content || '')
        .split(/\n{2,}/)
        .map((p) => p.trim())
        .filter(Boolean);

    const handleAiAction = async (action) => {
        if (!chatId || busyAction) return;
        setBusyAction(action);
        const toastId = toast.loading(
            action === 'rewrite' ? 'Rewriting passage…'
                : action === 'expand' ? 'Expanding passage…'
                    : 'Summarizing passage…'
        );
        try {
            const res = await chronicleApi.runProseAction(chatId, msg.id, { action });
            if (!res?.job_id) throw new Error('No LLM job returned');
            const newText = await awaitJobText(res.job_id);
            if (!newText || !newText.trim()) throw new Error('Empty AI result');
            const updated = await chronicleApi.updateProse(chatId, msg.id, {
                content: newText.trim(),
                note: `ai:${action}`,
            });
            onProseUpdated?.(updated);
            toast.success(`Passage ${action}d (prior text saved to revisions)`, { id: toastId });
        } catch (err) {
            toast.error(err?.message || `Failed to ${action} passage`, { id: toastId });
        } finally {
            setBusyAction(null);
        }
    };

    const handleDeleteClick = async () => {
        const ok = await confirm({
            title: 'Delete prose passage',
            message: 'Remove this prose passage from the Chronicle timeline?',
            confirmText: 'Delete',
            isDangerous: true,
        });
        if (ok) onDelete?.(msg.id);
    };

    return (
        <article
            data-testid={isCutaway ? 'chronicle-cutaway-card' : 'chronicle-prose-card'}
            className={clsx(
                'group/message relative w-full my-3 transition-colors',
                isCutaway
                    ? 'rounded-2xl border border-[color-mix(in_oklch,var(--atelier-warning)_28%,var(--atelier-border))] bg-[color-mix(in_oklch,var(--atelier-surface)_88%,var(--atelier-warning)_4%)] px-5 py-4 sm:px-7 sm:py-5'
                    : 'border-l-2 border-[color-mix(in_oklch,var(--atelier-accent)_45%,transparent)] pl-4 sm:pl-6 py-1.5'
            )}
        >
            {/* Header ribbon */}
            <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-1.5 text-2xs">
                    {isCutaway ? (
                        <>
                            <span className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 font-semibold uppercase tracking-[0.12em] bg-[color-mix(in_oklch,var(--atelier-warning)_16%,transparent)] text-[var(--atelier-warning)] border border-[color-mix(in_oklch,var(--atelier-warning)_32%,transparent)]">
                                <Clapperboard size={11} aria-hidden="true" />
                                Cutaway · Dramatic Irony
                            </span>
                            <span className="inline-flex items-center gap-1 text-[var(--atelier-text-secondary)]">
                                <MapPin size={11} className="text-[var(--atelier-warning)]" aria-hidden="true" />
                                {cutawayLocation}
                            </span>
                            {cutawayCast.length > 0 && (
                                <span className="inline-flex items-center gap-1 text-[var(--atelier-text-muted)]">
                                    <Users size={11} aria-hidden="true" />
                                    {cutawayCast.join(', ')}
                                </span>
                            )}
                        </>
                    ) : (
                        <>
                            <span className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 font-semibold uppercase tracking-[0.12em] bg-[var(--atelier-accent-soft)] text-[var(--atelier-accent)]">
                                <BookOpen size={11} aria-hidden="true" />
                                Prose
                            </span>
                            <span className="text-[var(--atelier-text-muted)]">{povLabel}</span>
                        </>
                    )}
                    {onOpenFocusEditor && editable && revisions.length > 0 && (
                        <button
                            type="button"
                            onClick={() => onOpenFocusEditor?.(msg)}
                            className="no-touch-padding inline-flex items-center gap-1 text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] transition-colors cursor-pointer"
                            title="View revision history"
                        >
                            <History size={11} aria-hidden="true" />
                            <span>{revisions.length} rev</span>
                        </button>
                    )}
                </div>

                {/* Hover/tap action strip */}
                {meta.needs_review && <span className="text-amber-200">Needs review</span>}
                {meta.book_only && <span className="text-amber-200">Book-only prose</span>}
                <div className="flex flex-wrap items-center gap-1 opacity-100 sm:opacity-0 sm:group-hover/message:opacity-100 focus-within:opacity-100 transition-opacity">
                    {onOpenFocusEditor && editable && <button
                        type="button"
                        onClick={() => onOpenFocusEditor?.(msg)}
                        className="no-touch-padding inline-flex items-center justify-center gap-1 min-h-[30px] min-w-[30px] sm:min-h-0 sm:min-w-0 px-2 py-1.5 sm:py-1 rounded-lg text-2xs font-medium text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_8%,transparent)] transition-colors cursor-pointer"
                        title="Open TipTap Focus Editor & Revisions"
                        aria-label="Edit prose passage"
                    >
                        <Pencil size={12} aria-hidden="true" />
                        <span className="hidden sm:inline">Edit</span>
                    </button>}
                    {onContinueFromProse && !meta.book_only && (
                        <button
                            type="button"
                            onClick={() => onContinueFromProse(msg)}
                            className="no-touch-padding inline-flex items-center justify-center gap-1 min-h-[30px] min-w-[30px] sm:min-h-0 sm:min-w-0 px-2 py-1.5 sm:py-1 rounded-lg text-2xs font-medium text-[var(--atelier-accent)] hover:bg-[var(--atelier-accent-soft)] transition-colors cursor-pointer"
                            title="Continue prose from here"
                            aria-label="Continue prose"
                        >
                            <Sparkles size={12} aria-hidden="true" />
                            <span className="hidden sm:inline">Continue</span>
                        </button>
                    )}
                    {onOpenFocusEditor && editable && <><button
                        type="button"
                        disabled={Boolean(busyAction)}
                        onClick={() => handleAiAction('rewrite')}
                        className="no-touch-padding inline-flex items-center justify-center min-h-[30px] min-w-[30px] sm:min-h-0 sm:min-w-0 p-1.5 rounded-lg text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_8%,transparent)] disabled:opacity-40 cursor-pointer"
                        title="AI Rewrite passage"
                        aria-label="Rewrite prose passage"
                    >
                        {busyAction === 'rewrite' ? <Loader2 size={12} className="animate-spin" /> : <RefreshCw size={12} />}
                    </button>
                    <button
                        type="button"
                        disabled={Boolean(busyAction)}
                        onClick={() => handleAiAction('expand')}
                        className="no-touch-padding inline-flex items-center justify-center min-h-[30px] min-w-[30px] sm:min-h-0 sm:min-w-0 p-1.5 rounded-lg text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_8%,transparent)] disabled:opacity-40 cursor-pointer"
                        title="AI Expand passage"
                        aria-label="Expand prose passage"
                    >
                        {busyAction === 'expand' ? <Loader2 size={12} className="animate-spin" /> : <Expand size={12} />}
                    </button>
                    <button
                        type="button"
                        disabled={Boolean(busyAction)}
                        onClick={() => handleAiAction('summarize')}
                        className="no-touch-padding inline-flex items-center justify-center min-h-[30px] min-w-[30px] sm:min-h-0 sm:min-w-0 p-1.5 rounded-lg text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_8%,transparent)] disabled:opacity-40 cursor-pointer"
                        title="AI Summarize passage"
                        aria-label="Summarize prose passage"
                    >
                        {busyAction === 'summarize' ? <Loader2 size={12} className="animate-spin" /> : <AlignLeft size={12} />}
                    </button></>}
                    {onIllustrate && (
                        <button
                            type="button"
                            onClick={() => onIllustrate(msg)}
                            className="no-touch-padding inline-flex items-center justify-center min-h-[30px] min-w-[30px] sm:min-h-0 sm:min-w-0 p-1.5 rounded-lg text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_8%,transparent)] cursor-pointer"
                            title="Illustrate this passage"
                            aria-label="Illustrate prose passage"
                        >
                            <ImageIcon size={12} />
                        </button>
                    )}
                    {ttsEnabled && onGenerateTTS && (
                        <button
                            type="button"
                            onClick={() => onGenerateTTS(msg.id)}
                            className="no-touch-padding inline-flex items-center justify-center min-h-[30px] min-w-[30px] sm:min-h-0 sm:min-w-0 p-1.5 rounded-lg text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_8%,transparent)] cursor-pointer"
                            title="Narrate passage audio"
                            aria-label="Narrate prose passage"
                        >
                            <Volume2 size={12} />
                        </button>
                    )}
                    {onDelete && <button
                        type="button"
                        onClick={handleDeleteClick}
                        className="no-touch-padding inline-flex items-center justify-center min-h-[30px] min-w-[30px] sm:min-h-0 sm:min-w-0 p-1.5 rounded-lg text-[var(--atelier-text-muted)] hover:text-[var(--atelier-danger)] hover:bg-[color-mix(in_oklch,var(--atelier-danger)_12%,transparent)] cursor-pointer"
                        title="Delete passage"
                        aria-label="Delete prose passage"
                    >
                        <Trash2 size={12} />
                    </button>}
                </div>
            </div>

            {isCutaway && (
                <div className="mb-2 text-center text-xs tracking-[0.4em] text-[var(--atelier-text-muted)] select-none" aria-hidden="true">
                    * * *
                </div>
            )}

            {/* Literary Fraunces Prose Body */}
            <div className={clsx('font-serif text-[var(--atelier-text)] space-y-3.5', FONT_SIZE_CLS[fontSize] || FONT_SIZE_CLS.md)}>
                {paragraphs.length > 0 ? (
                    paragraphs.map((para, idx) => (
                        <p key={idx} className="whitespace-pre-wrap">
                            {renderInlineMarkdown(para)}
                        </p>
                    ))
                ) : (
                    <p className="italic text-[var(--atelier-text-muted)]">Empty prose passage</p>
                )}
            </div>

            {isCutaway && (
                <div className="mt-3 text-center text-xs tracking-[0.4em] text-[var(--atelier-text-muted)] select-none" aria-hidden="true">
                    * * *
                </div>
            )}
        </article>
    );
});

export default ChronicleProseCard;
