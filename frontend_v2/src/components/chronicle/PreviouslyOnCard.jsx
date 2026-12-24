import { useQuery } from '@tanstack/react-query';
import { BookOpen, Clock, EyeOff, MapPin, Sparkles, X } from 'lucide-react';
import { chronicleApi } from '../../api/chronicleApi';

export default function PreviouslyOnCard({ chatId, view = 'play', onDismiss, onOpenBookView }) {
    const { data: recap } = useQuery({
        queryKey: ['chronicle-recap', chatId, view],
        queryFn: ({ signal }) => chronicleApi.getRecap(chatId, { params: { view }, signal }),
        enabled: Boolean(chatId),
        staleTime: 60_000,
    });

    if (!recap || (recap.beat_count || 0) < 2) return null;
    if (!recap.scene_summary && !recap.latest_pulse && !(recap.active_threads || []).length) {
        return null;
    }

    const clockLabel = [
        recap.day ? `Day ${recap.day}` : null,
        recap.time_hhmm || recap.phase || null,
    ].filter(Boolean).join(' · ');

    return (
        <aside
            data-testid="previously-on-card"
            aria-label="Previously on this Chronicle"
            className="mb-4 rounded-2xl atelier-surface border border-[var(--atelier-border)] p-3.5 sm:p-4 space-y-2.5 shadow-sm"
        >
            <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2 text-2xs uppercase tracking-[0.14em] text-[var(--atelier-accent)] font-semibold">
                        <span>Previously on…</span>
                        <span className="text-[var(--atelier-text-muted)] font-normal normal-case tracking-normal">
                            {recap.latest_chapter}
                        </span>
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-2xs text-[var(--atelier-text-muted)] tabular-nums">
                        {clockLabel && (
                            <span className="inline-flex items-center gap-1">
                                <Clock size={11} /> {clockLabel}
                            </span>
                        )}
                        {recap.location && (
                            <span className="inline-flex items-center gap-1">
                                <MapPin size={11} /> {recap.location}
                            </span>
                        )}
                        {view === 'director' && recap.cutaway_count > 0 && (
                            <span className="inline-flex items-center gap-1 text-[var(--atelier-warning)]">
                                <EyeOff size={11} /> {recap.cutaway_count} off-screen {recap.cutaway_count === 1 ? 'cutaway' : 'cutaways'}
                            </span>
                        )}
                    </div>
                </div>

                <div className="flex items-center gap-1 shrink-0">
                    {onOpenBookView && (
                        <button
                            type="button"
                            onClick={onOpenBookView}
                            className="no-touch-padding h-7 px-2 rounded-lg bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] text-2xs text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] inline-flex items-center gap-1 cursor-pointer"
                            title="Open Book View"
                        >
                            <BookOpen size={11} />
                            <span className="hidden sm:inline">Book</span>
                        </button>
                    )}
                    <button
                        type="button"
                        onClick={onDismiss}
                        aria-label="Dismiss recap"
                        className="no-touch-padding h-7 w-7 rounded-lg inline-flex items-center justify-center text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] hover:bg-[var(--atelier-sunken)] cursor-pointer"
                    >
                        <X size={13} />
                    </button>
                </div>
            </div>

            {recap.scene_summary && (
                <p className="text-xs leading-relaxed text-[var(--atelier-text-secondary)]">
                    {recap.scene_summary}
                </p>
            )}

            {recap.latest_pulse && (
                <p className="text-xs italic leading-relaxed text-[var(--atelier-text-muted)] border-l-2 border-[var(--atelier-accent)]/50 pl-2.5">
                    {recap.latest_pulse}
                </p>
            )}

            {(recap.active_threads || []).length > 0 && (
                <div className="flex flex-wrap gap-1.5 pt-0.5">
                    {recap.active_threads.map((t) => {
                        const isSecret = t.visibility === 'offscreen_cutaway';
                        return (
                            <span
                                key={t.id}
                                title={
                                    isSecret && (t.known_by || []).length > 0
                                        ? `Known only by: ${t.known_by.join(', ')}`
                                        : t.summary
                                }
                                className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-2xs bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] text-[var(--atelier-text-secondary)] max-w-full"
                            >
                                {isSecret ? (
                                    <EyeOff size={10} className="text-[var(--atelier-warning)] shrink-0" />
                                ) : (
                                    <Sparkles size={10} className="text-[var(--atelier-accent)] shrink-0" />
                                )}
                                <span className="truncate max-w-[240px] sm:max-w-[320px]">{t.summary}</span>
                            </span>
                        );
                    })}
                </div>
            )}
        </aside>
    );
}
