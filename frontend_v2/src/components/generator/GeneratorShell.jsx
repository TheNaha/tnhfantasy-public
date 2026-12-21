import { Loader2, Images } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import GeneratorTabs from './GeneratorTabs';
import MissingModelsDialog from './MissingModelsDialog';
import RecentCreateFilmstrip from './RecentCreateFilmstrip';
import { withViewTransition } from '../../utils/viewTransition';

/**
 * Shared Atelier Create Workbench shell for guided generator modes.
 */
export default function GeneratorShell({
    activeJobCount,
    leftColumn,
    rightColumn,
    leftColumnClass = '',
    rightColumnClass = '',
    gapClass = 'gap-4 lg:gap-5',
    isMissingModelsOpen,
    setIsMissingModelsOpen,
    validationResult,
}) {
    const navigate = useNavigate();

    return (
        <div className="pb-24 w-full max-w-[1600px] mx-auto space-y-4">
            {/* Compact Sticky Atelier Create Header + Mode Switcher */}
            <div className="sticky top-0 z-20 atelier-glass rounded-2xl px-3 py-2.5 flex flex-wrap items-center justify-between gap-2.5 shadow-md">
                <div className="flex flex-wrap items-center gap-3 min-w-0">
                    <h1 className="font-display text-lg sm:text-xl font-semibold tracking-tight text-[var(--atelier-text)] shrink-0">
                        Create
                    </h1>
                    <GeneratorTabs />
                </div>

                <div className="flex items-center gap-2 shrink-0">
                    {activeJobCount > 0 && (
                        <div className="flex items-center gap-1.5 bg-[var(--atelier-accent-soft)] text-[var(--atelier-accent)] px-2.5 py-1 rounded-full text-xs font-medium border border-[color-mix(in_oklch,var(--atelier-accent)_32%,transparent)] tabular-nums">
                            <Loader2 className="animate-spin" size={13} />
                            <span>{activeJobCount} in queue</span>
                        </div>
                    )}
                    <button
                        type="button"
                        onClick={() => withViewTransition(() => navigate('/gallery'))}
                        data-testid="generator-header-gallery-btn"
                        aria-label="Switch to Gallery"
                        title="Switch to Gallery"
                        className="no-touch-padding h-8 flex items-center gap-1.5 px-3 rounded-xl bg-[var(--atelier-sunken)] hover:border-[var(--atelier-border-strong)] text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] border border-[var(--atelier-border)] text-xs font-medium transition-colors cursor-pointer"
                    >
                        <Images size={14} className="text-[var(--atelier-accent)]" aria-hidden="true" />
                        <span>Gallery</span>
                    </button>
                </div>
            </div>

            <div className={`grid grid-cols-1 lg:grid-cols-[minmax(0,1fr)_360px] xl:grid-cols-[minmax(0,1fr)_390px] ${gapClass}`}>
                <div className={`min-w-0 space-y-4 ${leftColumnClass}`}>
                    {leftColumn}
                    <RecentCreateFilmstrip />
                </div>
                <div className={`min-w-0 space-y-4 ${rightColumnClass}`}>
                    {rightColumn}
                </div>
            </div>

            <MissingModelsDialog
                isOpen={isMissingModelsOpen}
                onClose={() => setIsMissingModelsOpen(false)}
                validationResult={validationResult}
            />
        </div>
    );
}
