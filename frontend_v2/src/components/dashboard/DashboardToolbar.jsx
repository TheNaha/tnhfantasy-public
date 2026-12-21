import { Star, FolderOpen, Layers, BarChart3, Trash2 } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { withViewTransition } from '../../utils/viewTransition';

export function DashboardToolbar({
    showFavorites,
    setShowFavorites,
    favoritesCount,
    activeCollection,
    activeCollectionName,
    setShowCollectionsPanel,
    onClearHistory,
    isSessionView,
    onOpenSessionPanel,
    onToggleViewMode
}) {
    const navigate = useNavigate();

    const pillBase =
        'no-touch-padding inline-flex items-center gap-1.5 h-7 px-2.5 rounded-full text-xs font-medium border transition-colors cursor-pointer whitespace-nowrap';
    const pillIdle =
        'bg-[var(--atelier-sunken)] text-[var(--atelier-text-secondary)] border-[var(--atelier-border)] hover:text-[var(--atelier-text)] hover:border-[var(--atelier-border-strong)]';

    return (
        <div className="flex items-center gap-1.5 flex-wrap">
            <button
                onClick={() => setShowFavorites(!showFavorites)}
                className={`${pillBase} ${
                    showFavorites
                        ? 'bg-[color-mix(in_oklch,var(--atelier-warning)_16%,transparent)] text-[var(--atelier-warning)] border-[color-mix(in_oklch,var(--atelier-warning)_36%,transparent)]'
                        : pillIdle
                }`}
                title={showFavorites ? 'Show All Images' : 'Show Favorites Only'}
                type="button"
            >
                <Star size={13} className={showFavorites ? 'fill-current' : ''} aria-hidden="true" />
                <span>Favorites</span>
                {favoritesCount > 0 && (
                    <span className="px-1 rounded-full bg-[color-mix(in_oklch,var(--atelier-text)_10%,transparent)] text-2xs tabular-nums">
                        {favoritesCount}
                    </span>
                )}
            </button>

            <button
                onClick={() => setShowCollectionsPanel(true)}
                className={`${pillBase} ${
                    activeCollection
                        ? 'bg-[var(--atelier-accent-soft)] text-[var(--atelier-accent)] border-[color-mix(in_oklch,var(--atelier-accent)_35%,transparent)]'
                        : pillIdle
                }`}
                title={activeCollectionName ? `Viewing collection: ${activeCollectionName}` : 'Browse collections'}
                type="button"
            >
                <FolderOpen size={13} aria-hidden="true" />
                <span className="hidden sm:inline">
                    {activeCollectionName ? activeCollectionName : 'Collections'}
                </span>
                <span className="sm:hidden">Collections</span>
            </button>

            <button
                onClick={onToggleViewMode}
                aria-pressed={isSessionView}
                className={`${pillBase} ${
                    isSessionView
                        ? 'bg-[var(--atelier-accent-soft)] text-[var(--atelier-accent)] border-[color-mix(in_oklch,var(--atelier-accent)_35%,transparent)]'
                        : pillIdle
                }`}
                title={isSessionView ? 'Back to the image grid' : 'Browse by generation session'}
                type="button"
            >
                <Layers size={13} aria-hidden="true" />
                <span className="hidden sm:inline">
                    {isSessionView ? 'Grouped by session' : 'Group by session'}
                </span>
                <span className="sm:hidden">By session</span>
            </button>

            <button
                onClick={onOpenSessionPanel}
                className={`${pillBase} ${pillIdle}`}
                title="Detect, curate, merge and split sessions"
                type="button"
            >
                <Layers size={13} aria-hidden="true" />
                <span className="hidden sm:inline">Manage sessions</span>
                <span className="sm:hidden">Sessions</span>
            </button>

            <div className="flex-1" />

            <div className="flex items-center gap-1">
                <button
                    onClick={() => withViewTransition(() => navigate('/statistics'))}
                    className="no-touch-padding h-7 w-7 inline-flex items-center justify-center rounded-lg text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_6%,transparent)] transition-colors cursor-pointer"
                    title="View Statistics"
                    aria-label="View Statistics"
                    type="button"
                >
                    <BarChart3 size={14} aria-hidden="true" />
                </button>
                <button
                    onClick={onClearHistory}
                    className="no-touch-padding h-7 w-7 inline-flex items-center justify-center rounded-lg text-[var(--atelier-text-muted)] hover:text-[var(--atelier-danger)] hover:bg-[color-mix(in_oklch,var(--atelier-danger)_10%,transparent)] transition-colors cursor-pointer"
                    title="Clear Job History"
                    aria-label="Clear Job History"
                    type="button"
                >
                    <Trash2 size={14} aria-hidden="true" />
                </button>
            </div>
        </div>
    );
}
