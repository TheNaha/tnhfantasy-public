import { LayoutGrid, List, Square, LineChart, Check, RefreshCw, Wand2 } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { GALLERY_VIEW_MODES } from '../../store/settingsStore';
import { withViewTransition } from '../../utils/viewTransition';

export function DashboardHeader({
    viewMode,
    setViewMode,
    gridCols,
    setGridCols,
    selectionMode,
    setSelectionMode,
    selectedFilesCount,
    onRefetch
}) {
    const navigate = useNavigate();

    return (
        <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-baseline gap-2.5 min-w-0">
                <h1 className="font-display text-lg sm:text-xl font-semibold tracking-tight text-[var(--atelier-text)] truncate">
                    Gallery
                </h1>
                <span className="hidden xl:inline text-xs text-[var(--atelier-text-muted)] truncate">
                    Generations &amp; studio archive
                </span>
            </div>

            <div className="flex items-center gap-1.5 flex-wrap">
                <div className="inline-flex items-center rounded-xl bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] p-0.5 gap-0.5">
                    {GALLERY_VIEW_MODES.map(mode => (
                        <button
                            key={mode}
                            onClick={() => setViewMode(mode)}
                            aria-label={`${mode.charAt(0).toUpperCase() + mode.slice(1)} View`}
                            className={`no-touch-padding p-1.5 rounded-lg transition-all cursor-pointer ${
                                viewMode === mode
                                    ? 'bg-[var(--atelier-elevated)] text-[var(--atelier-text)] shadow-xs'
                                    : 'text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)]'
                            }`}
                            type="button"
                            title={mode === 'timeline' ? 'Timeline View - Chronological history' : `${mode.charAt(0).toUpperCase() + mode.slice(1)} View`}
                        >
                            {mode === 'grid' ? <LayoutGrid size={15} aria-hidden="true" /> :
                                mode === 'list' ? <List size={15} aria-hidden="true" /> :
                                    mode === 'feed' ? <Square size={15} aria-hidden="true" /> :
                                        <LineChart size={15} aria-hidden="true" />}
                        </button>
                    ))}
                </div>

                {viewMode === 'grid' && (
                    <>
                        <div className="flex sm:hidden items-center bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] rounded-xl p-0.5 gap-0.5" role="group" aria-label="Mobile grid columns">
                            {[1, 2, 3].map((cols) => (
                                <button
                                    key={cols}
                                    type="button"
                                    onClick={() => setGridCols(cols)}
                                    aria-label={`${cols} column${cols > 1 ? 's' : ''}`}
                                    aria-pressed={Math.min(gridCols, 3) === cols}
                                    className={`no-touch-padding px-2 py-1 rounded-lg text-xs font-semibold transition-colors ${
                                        Math.min(gridCols, 3) === cols
                                            ? 'bg-[var(--atelier-elevated)] text-[var(--atelier-text)]'
                                            : 'text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)]'
                                    }`}
                                >
                                    {cols}x
                                </button>
                            ))}
                        </div>

                        <div className="hidden sm:flex items-center gap-2 bg-[var(--atelier-sunken)] px-2.5 py-1.5 rounded-xl border border-[var(--atelier-border)]">
                            <span className="text-2xs text-[var(--atelier-text-muted)] font-medium">Cols</span>
                            <input
                                type="range"
                                min="2"
                                max="8"
                                value={gridCols}
                                onChange={(e) => setGridCols(parseInt(e.target.value))}
                                className="w-16 h-1 rounded-lg cursor-pointer accent-[var(--atelier-accent)]"
                                title="Adjust Grid Size"
                                aria-label={`Grid columns: ${gridCols}. Adjust to change number of columns`}
                            />
                            <span className="text-2xs text-[var(--atelier-text-secondary)] font-mono tabular-nums w-3 text-right">{gridCols}</span>
                        </div>
                    </>
                )}

                <button
                    onClick={() => setSelectionMode(!selectionMode)}
                    className={`no-touch-padding h-8 px-3 rounded-xl text-xs font-medium transition-all flex items-center gap-1.5 border cursor-pointer ${
                        selectionMode
                            ? 'bg-[var(--atelier-accent-soft)] border-[color-mix(in_oklch,var(--atelier-accent)_35%,transparent)] text-[var(--atelier-accent)]'
                            : 'bg-[var(--atelier-sunken)] border-[var(--atelier-border)] text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] hover:border-[var(--atelier-border-strong)]'
                    }`}
                    type="button"
                    aria-pressed={selectionMode}
                >
                    <Check size={14} aria-hidden="true" />
                    <span className="hidden sm:inline">{selectionMode ? `Selected (${selectedFilesCount})` : 'Select'}</span>
                    <span className="sm:hidden">{selectedFilesCount > 0 ? selectedFilesCount : 'Select'}</span>
                </button>

                <button
                    onClick={onRefetch}
                    className="no-touch-padding h-8 w-8 inline-flex items-center justify-center bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] rounded-xl hover:border-[var(--atelier-border-strong)] text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] transition-colors cursor-pointer"
                    title="Refresh gallery"
                    aria-label="Refresh gallery"
                    type="button"
                >
                    <RefreshCw size={14} aria-hidden="true" />
                </button>

                <button
                    type="button"
                    onClick={() => withViewTransition(() => navigate('/generate'))}
                    data-testid="gallery-header-generate-btn"
                    aria-label="Switch to Simple Generator"
                    title="Open Create Workbench"
                    className="no-touch-padding h-8 px-3 rounded-xl font-medium text-xs bg-[var(--atelier-accent-solid)] hover:brightness-110 text-[var(--atelier-accent-text)] shadow-sm transition-all flex items-center gap-1.5 cursor-pointer"
                >
                    <Wand2 size={14} aria-hidden="true" />
                    <span>Create</span>
                </button>
            </div>
        </div>
    );
}
