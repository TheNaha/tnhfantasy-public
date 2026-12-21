import { memo, useState } from 'react';
import { BookMarked, Check, Loader2, Pencil, Sparkles, Trash2, X } from 'lucide-react';
import toast from 'react-hot-toast';
import { chronicleApi } from '../../api/chronicleApi';
import { awaitJobText } from '../../hooks/useLLMJobResult';
import { useConfirmation } from '../../store/confirmationStore';

const ChapterDividerBanner = memo(function ChapterDividerBanner({
    msg,
    chatId,
    onUpdated,
    onDeleted,
}) {
    const meta = msg.message_metadata || {};
    const title = meta.chapter_title || msg.content || 'Chapter';
    const subtitle = meta.chapter_subtitle || '';
    const chapterNum = meta.chapter_number;
    const hasNovelized = Boolean(meta.novelized_prose);

    const [editing, setEditing] = useState(false);
    const [titleDraft, setTitleDraft] = useState(title);
    const [subtitleDraft, setSubtitleDraft] = useState(subtitle);
    const [saving, setSaving] = useState(false);
    const [novelizing, setNovelizing] = useState(false);
    const { confirm } = useConfirmation();

    const handleSave = async () => {
        if (!titleDraft.trim() || !chatId) return;
        setSaving(true);
        try {
            const updated = await chronicleApi.updateChapterDivider(chatId, msg.id, {
                chapter_title: titleDraft.trim(),
                chapter_subtitle: subtitleDraft.trim(),
            });
            onUpdated?.(updated);
            setEditing(false);
            toast.success('Chapter divider updated');
        } catch (err) {
            toast.error(err?.message || 'Failed to update chapter');
        } finally {
            setSaving(false);
        }
    };

    const handleNovelize = async () => {
        if (!chatId || novelizing) return;
        setNovelizing(true);
        const toastId = toast.loading(`Novelizing "${title}" into literary prose…`);
        try {
            const res = await chronicleApi.novelizeChapter(chatId, msg.id);
            if (!res?.job_id) throw new Error('No novelization job returned');
            const compiled = await awaitJobText(res.job_id);
            if (!compiled || !compiled.trim()) throw new Error('Empty novelization output');
            const updated = await chronicleApi.updateChapterDivider(chatId, msg.id, {
                novelized_prose: compiled.trim(),
                novelized_source_hash: res.source_hash,
            });
            onUpdated?.(updated);
            toast.success(`"${title}" novelized — view in Book View!`, { id: toastId });
        } catch (err) {
            toast.error(err?.message || 'Failed to novelize chapter', { id: toastId });
        } finally {
            setNovelizing(false);
        }
    };

    const handleDelete = async () => {
        const ok = await confirm({
            title: 'Remove Chapter Divider',
            message: `Remove the "${title}" divider? Your dialogue and prose entries will stay intact.`,
            confirmText: 'Remove divider',
            isDangerous: true,
        });
        if (!ok || !chatId) return;
        try {
            await chronicleApi.deleteChapterDivider(chatId, msg.id);
            onDeleted?.(msg.id);
            toast.success('Chapter divider removed');
        } catch (err) {
            toast.error(err?.message || 'Failed to remove divider');
        }
    };

    if (editing) {
        return (
            <div className="my-5 rounded-2xl atelier-surface p-4 space-y-2.5">
                <input
                    type="text"
                    value={titleDraft}
                    onChange={(e) => setTitleDraft(e.target.value)}
                    aria-label="Chapter title"
                    placeholder="Chapter title"
                    className="w-full h-9 rounded-xl bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] px-3 text-sm font-display text-[var(--atelier-text)] focus:border-[var(--atelier-accent)] outline-none"
                />
                <input
                    type="text"
                    value={subtitleDraft}
                    onChange={(e) => setSubtitleDraft(e.target.value)}
                    aria-label="Chapter subtitle"
                    placeholder="Optional subtitle or arc note…"
                    className="w-full h-8 rounded-xl bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] px-3 text-xs text-[var(--atelier-text-secondary)] focus:border-[var(--atelier-accent)] outline-none"
                />
                <div className="flex items-center justify-end gap-1.5">
                    <button
                        type="button"
                        onClick={() => setEditing(false)}
                        className="no-touch-padding h-8 px-2.5 rounded-lg text-xs text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] inline-flex items-center gap-1 cursor-pointer"
                    >
                        <X size={13} /> Cancel
                    </button>
                    <button
                        type="button"
                        disabled={saving || !titleDraft.trim()}
                        onClick={handleSave}
                        className="no-touch-padding h-8 px-3 rounded-lg text-xs font-medium bg-[var(--atelier-accent-solid)] text-[var(--atelier-accent-text)] inline-flex items-center gap-1 disabled:opacity-50 cursor-pointer"
                    >
                        {saving ? <Loader2 size={13} className="animate-spin" /> : <Check size={13} />} Save
                    </button>
                </div>
            </div>
        );
    }

    return (
        <div
            data-testid="chronicle-chapter-divider"
            className="group/message my-6 py-4 flex flex-col items-center text-center select-none relative"
        >
            <div className="flex items-center gap-4 w-full">
                <div className="flex-1 h-px bg-gradient-to-r from-transparent via-[var(--atelier-border-strong)] to-[var(--atelier-border-strong)]" />
                <span className="inline-flex items-center gap-1.5 text-2xs font-semibold uppercase tracking-[0.22em] text-[var(--atelier-accent)]">
                    <BookMarked size={12} aria-hidden="true" />
                    {chapterNum ? `Chapter ${chapterNum}` : 'Chapter'}
                </span>
                <div className="flex-1 h-px bg-gradient-to-l from-transparent via-[var(--atelier-border-strong)] to-[var(--atelier-border-strong)]" />
            </div>

            <h2 className="mt-2 font-display text-xl sm:text-2xl font-semibold tracking-tight text-[var(--atelier-text)]">
                {title}
            </h2>
            {subtitle && (
                <p className="mt-1 text-xs italic text-[var(--atelier-text-secondary)] max-w-xl">
                    {subtitle}
                </p>
            )}

            <div className="mt-2 flex items-center gap-1.5 opacity-100 sm:opacity-0 sm:group-hover/message:opacity-100 transition-opacity">
                <button
                    type="button"
                    disabled={novelizing}
                    onClick={handleNovelize}
                    className="no-touch-padding inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-2xs font-medium bg-[var(--atelier-accent-soft)] text-[var(--atelier-accent)] hover:brightness-110 transition-all cursor-pointer disabled:opacity-50"
                    title="Compile this chapter's dialogue into literary novel prose"
                >
                    {novelizing ? <Loader2 size={11} className="animate-spin" /> : <Sparkles size={11} />}
                    <span>{hasNovelized ? 'Re-novelize' : 'Novelize'}</span>
                </button>
                <button
                    type="button"
                    onClick={() => {
                        setTitleDraft(title);
                        setSubtitleDraft(subtitle);
                        setEditing(true);
                    }}
                    aria-label="Rename chapter"
                    title="Rename chapter"
                    className="no-touch-padding p-1.5 rounded-lg text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_8%,transparent)] cursor-pointer"
                >
                    <Pencil size={12} />
                </button>
                <button
                    type="button"
                    onClick={handleDelete}
                    aria-label="Remove chapter divider"
                    title="Remove divider (keeps messages)"
                    className="no-touch-padding p-1.5 rounded-lg text-[var(--atelier-text-muted)] hover:text-[var(--atelier-danger)] hover:bg-[color-mix(in_oklch,var(--atelier-danger)_12%,transparent)] cursor-pointer"
                >
                    <Trash2 size={12} />
                </button>
            </div>
        </div>
    );
});

export default ChapterDividerBanner;
