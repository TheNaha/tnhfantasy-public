import { useState, useEffect, useId, memo } from 'react';
import { Search, X, SlidersHorizontal, Shuffle } from 'lucide-react';
import { useDebouncedValue } from '../../hooks/useDebounce';
import { safeGetItem, safeSetItem } from '../../utils/safeStorage';

export const FilterBar = memo(function FilterBar({
    filters,
    onFilterChange,
    isInsightsOpen,
    onToggleInsights,
    activeFilterCount = 0,
    totalMatched
}) {
    const [localFilters, setLocalFilters] = useState(filters);
    const [prevFilters, setPrevFilters] = useState(filters);
    if (filters !== prevFilters) {
        setPrevFilters(filters);
        setLocalFilters(filters);
    }

    const searchId = useId();
    const [debouncedSearch, cancelDebouncedSearch] = useDebouncedValue(localFilters.search, 400);

    useEffect(() => {
        if (debouncedSearch !== filters.search) {
            onFilterChange({ ...filters, search: debouncedSearch });
        }
    }, [debouncedSearch, filters, onFilterChange]);

    const handleClear = () => {
        cancelDebouncedSearch('');
        const cleared = { ...filters, search: '' };
        setLocalFilters(cleared);
        onFilterChange(cleared);
    };

    return (
        <div className="relative">
            <div className="flex flex-col sm:flex-row gap-1.5">
                <div className="relative w-full sm:flex-1">
                    <Search className="absolute left-3 top-1/2 -translate-y-1/2 text-[var(--atelier-text-muted)]" size={15} />
                    <input
                        id={searchId}
                        type="text"
                        aria-label="Search filters"
                        placeholder="Search prompts, models, LoRAs, seeds…"
                        value={localFilters.search || ''}
                        onChange={(e) => setLocalFilters(prev => ({ ...prev, search: e.target.value }))}
                        className="w-full h-9 bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] rounded-xl pl-9 pr-8 text-sm text-[var(--atelier-text)] placeholder:text-[var(--atelier-text-muted)] focus:border-[var(--atelier-accent)] focus:ring-2 focus:ring-[var(--atelier-accent-soft)] outline-none transition-colors"
                    />
                    {filters.search && (
                        <button
                            type="button"
                            onClick={handleClear}
                            aria-label="Clear search"
                            className="no-touch-padding absolute right-2 top-1/2 -translate-y-1/2 p-1 text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] transition-colors cursor-pointer"
                        >
                            <X size={14} />
                        </button>
                    )}
                </div>

                <div className="flex items-center gap-1.5 w-full sm:w-auto">
                    <div className="flex-1 sm:flex-none sm:w-36">
                        <select
                            aria-label="Sort images"
                            value={localFilters.sort?.startsWith('random') ? 'random' : (localFilters.sort || 'date_desc')}
                            onChange={(e) => {
                                let sortVal = e.target.value;
                                if (sortVal === 'random') {
                                    const savedSeed = safeGetItem('gallery_random_seed');
                                    const seed = savedSeed || Math.random().toString(36).substring(2, 10);
                                    if (!savedSeed) safeSetItem('gallery_random_seed', seed);
                                    sortVal = 'random:' + seed;
                                }
                                const newFilters = { ...localFilters, sort: sortVal };
                                setLocalFilters(newFilters);
                                onFilterChange(newFilters);
                            }}
                            className="w-full h-9 bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] rounded-xl px-3 text-xs font-medium text-[var(--atelier-text)] focus:border-[var(--atelier-accent)] outline-none cursor-pointer"
                        >
                            <option value="date_desc">Newest First</option>
                            <option value="date_asc">Oldest First</option>
                            <option value="random">Random</option>
                        </select>
                    </div>

                    {localFilters.sort?.startsWith('random') && (
                        <div className="flex items-center gap-1 bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] rounded-xl px-1.5 h-9 flex-1 sm:flex-none">
                            <input
                                type="text"
                                aria-label="Random seed"
                                placeholder="Seed"
                                value={localFilters.sort.split(':')[1] || ''}
                                onChange={(e) => {
                                    const newSeed = e.target.value;
                                    safeSetItem('gallery_random_seed', newSeed);
                                    const newFilters = { ...localFilters, sort: 'random:' + newSeed };
                                    setLocalFilters(newFilters);
                                    onFilterChange(newFilters);
                                }}
                                className="w-full sm:w-20 min-w-0 bg-transparent border-none text-xs font-mono text-[var(--atelier-text-secondary)] px-1 outline-none"
                            />
                            <button
                                type="button"
                                onClick={() => {
                                    const newSeed = Math.random().toString(36).substring(2, 10);
                                    safeSetItem('gallery_random_seed', newSeed);
                                    const newFilters = { ...localFilters, sort: 'random:' + newSeed };
                                    setLocalFilters(newFilters);
                                    onFilterChange(newFilters);
                                }}
                                title="Re-roll random seed"
                                aria-label="Re-roll random seed"
                                className="no-touch-padding p-1 text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] rounded-lg transition-colors cursor-pointer"
                            >
                                <Shuffle size={13} />
                            </button>
                        </div>
                    )}

                    {typeof onToggleInsights === 'function' && (
                        <button
                            type="button"
                            onClick={onToggleInsights}
                            aria-expanded={Boolean(isInsightsOpen)}
                            data-testid="toggle-gallery-insights"
                            className={`no-touch-padding h-9 px-3 rounded-xl border text-xs font-medium flex items-center gap-1.5 transition-colors shrink-0 cursor-pointer ${
                                isInsightsOpen || activeFilterCount > 0
                                    ? 'bg-[var(--atelier-accent-soft)] border-[color-mix(in_oklch,var(--atelier-accent)_35%,transparent)] text-[var(--atelier-accent)]'
                                    : 'bg-[var(--atelier-sunken)] border-[var(--atelier-border)] text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] hover:border-[var(--atelier-border-strong)]'
                            }`}
                            title="Toggle timeline histogram and model/tag filters"
                        >
                            <SlidersHorizontal size={14} aria-hidden="true" />
                            <span>Filters</span>
                            {activeFilterCount > 0 ? (
                                <span className="px-1.5 py-0.5 rounded-full bg-[var(--atelier-accent-solid)] text-[var(--atelier-accent-text)] text-2xs font-bold tabular-nums">
                                    {activeFilterCount}
                                </span>
                            ) : typeof totalMatched === 'number' ? (
                                <span className="hidden md:inline text-2xs text-[var(--atelier-text-muted)] tabular-nums">
                                    {totalMatched.toLocaleString()}
                                </span>
                            ) : null}
                        </button>
                    )}
                </div>
            </div>
        </div>
    );
});
