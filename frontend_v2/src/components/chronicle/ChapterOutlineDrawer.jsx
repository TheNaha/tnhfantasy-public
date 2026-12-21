import { BookMarked, Clapperboard, Plus, Sparkles } from 'lucide-react';
import { useState } from 'react';
import toast from 'react-hot-toast';
import { ResponsiveDrawer } from '../ui/Drawer';
import { chronicleApi } from '../../api/chronicleApi';

export default function ChapterOutlineDrawer({
    open,
    onOpenChange,
    chatId,
    messages = [],
    onJumpToMessage,
    onChapterCreated,
}) {
    const [newTitle, setNewTitle] = useState('');
    const [newSubtitle, setNewSubtitle] = useState('');
    const [creating, setCreating] = useState(false);

    const chapters = [];
    let current = { id: null, title: 'Prologue', subtitle: '', count: 0, cutawayCount: 0, cutawayLocations: [], firstMsgId: messages[0]?.id || null };
    for (const m of messages) {
        if (m.kind === 'chapter_divider') {
            if (current.count > 0 || current.id) chapters.push(current);
            const meta = m.message_metadata || {};
            current = {
                id: m.id,
                title: meta.chapter_title || m.content || `Chapter ${chapters.length + 1}`,
                subtitle: meta.chapter_subtitle || '',
                hasNovelized: Boolean(meta.novelized_prose),
                count: 0,
                cutawayCount: 0,
                cutawayLocations: [],
                firstMsgId: m.id,
            };
        } else if (m.message_metadata?.source !== 'world_state') {
            current.count += 1;
            const meta = m.message_metadata || {};
            if (meta.is_cutaway || meta.visibility === 'offscreen_cutaway') {
                current.cutawayCount += 1;
                const loc = String(meta.cutaway_location_label || '').trim();
                if (loc && !current.cutawayLocations.includes(loc)) {
                    current.cutawayLocations.push(loc);
                }
            }
        }
    }
    if (current.count > 0 || current.id) chapters.push(current);

    const handleInsertChapter = async (e) => {
        e.preventDefault();
        if (!chatId || !newTitle.trim() || creating) return;
        setCreating(true);
        try {
            const created = await chronicleApi.createChapterDivider(chatId, {
                chapter_title: newTitle.trim(),
                chapter_subtitle: newSubtitle.trim(),
            });
            setNewTitle('');
            setNewSubtitle('');
            onChapterCreated?.(created);
            toast.success(`Inserted "${created.content}"`);
        } catch (err) {
            toast.error(err?.message || 'Failed to add chapter divider');
        } finally {
            setCreating(false);
        }
    };

    return (
        <ResponsiveDrawer
            open={open}
            onOpenChange={onOpenChange}
            title="Chapter Outline"
            description="Jump across arcs or drop a new Chapter Divider at the current head."
            widthClass="w-[380px] max-w-[92vw]"
        >
            <div className="space-y-5">
                <form onSubmit={handleInsertChapter} className="rounded-2xl bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] p-3.5 space-y-2.5">
                    <div className="text-2xs font-semibold uppercase tracking-[0.14em] text-[var(--atelier-text-muted)]">
                        Drop Chapter Divider Here
                    </div>
                    <input
                        type="text"
                        value={newTitle}
                        onChange={(e) => setNewTitle(e.target.value)}
                        placeholder="e.g. Chapter II — The Salt Crossing"
                        aria-label="New chapter title"
                        className="w-full h-9 rounded-xl bg-[var(--atelier-surface)] border border-[var(--atelier-border)] px-3 text-xs text-[var(--atelier-text)] focus:border-[var(--atelier-accent)] outline-none"
                    />
                    <input
                        type="text"
                        value={newSubtitle}
                        onChange={(e) => setNewSubtitle(e.target.value)}
                        placeholder="Optional subtitle…"
                        aria-label="New chapter subtitle"
                        className="w-full h-8 rounded-xl bg-[var(--atelier-surface)] border border-[var(--atelier-border)] px-3 text-xs text-[var(--atelier-text-secondary)] focus:border-[var(--atelier-accent)] outline-none"
                    />
                    <button
                        type="submit"
                        disabled={creating || !newTitle.trim()}
                        className="no-touch-padding w-full h-8 rounded-xl bg-[var(--atelier-accent-solid)] text-[var(--atelier-accent-text)] text-xs font-semibold inline-flex items-center justify-center gap-1.5 hover:brightness-110 disabled:opacity-45 cursor-pointer"
                    >
                        <Plus size={13} />
                        <span>Insert Chapter Divider</span>
                    </button>
                </form>

                <div className="space-y-1.5">
                    <div className="text-2xs font-semibold uppercase tracking-[0.14em] text-[var(--atelier-text-muted)] px-1">
                        Table of Contents ({chapters.length})
                    </div>
                    {chapters.map((ch, idx) => (
                        <button
                            key={ch.id || `opening-${idx}`}
                            type="button"
                            onClick={() => {
                                if (ch.firstMsgId) onJumpToMessage?.(ch.firstMsgId);
                                onOpenChange?.(false);
                            }}
                            className="no-touch-padding w-full flex items-start gap-2.5 rounded-xl px-3 py-2.5 text-left bg-[var(--atelier-surface)] border border-[var(--atelier-border)] hover:border-[var(--atelier-accent)] transition-colors cursor-pointer"
                        >
                            <BookMarked size={14} className="text-[var(--atelier-accent)] shrink-0 mt-0.5" />
                            <div className="min-w-0 flex-1">
                                <div className="text-xs font-semibold text-[var(--atelier-text)] truncate">
                                    {ch.title}
                                </div>
                                {ch.subtitle && (
                                    <div className="text-2xs text-[var(--atelier-text-muted)] truncate mt-0.5">
                                        {ch.subtitle}
                                    </div>
                                )}
                                <div className="mt-1 flex flex-wrap items-center gap-2 text-2xs text-[var(--atelier-text-muted)] tabular-nums">
                                    <span>{ch.count} {ch.count === 1 ? 'beat' : 'beats'}</span>
                                    {ch.cutawayCount > 0 && (
                                        <span
                                            title={ch.cutawayLocations.length ? `Parallel scenes: ${ch.cutawayLocations.join(', ')}` : 'Contains off-screen cutaways'}
                                            className="inline-flex items-center gap-0.5 text-[var(--atelier-warning)]"
                                        >
                                            <Clapperboard size={10} /> {ch.cutawayCount} {ch.cutawayCount === 1 ? 'cutaway' : 'cutaways'}
                                        </span>
                                    )}
                                    {ch.hasNovelized && (
                                        <span className="inline-flex items-center gap-0.5 text-[var(--atelier-accent)]">
                                            <Sparkles size={10} /> Novelized
                                        </span>
                                    )}
                                </div>
                            </div>
                        </button>
                    ))}
                </div>
            </div>
        </ResponsiveDrawer>
    );
}
