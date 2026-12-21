import { AnimatePresence } from 'framer-motion';
import { DashboardHeader } from './DashboardHeader';
import { DashboardToolbar } from './DashboardToolbar';
import SelectionToolbar from './SelectionToolbar';
import { FilterBar } from './FilterBar';

export default function DashboardHeaderToolbar({
    viewMode,
    setViewMode,
    gridCols,
    setGridCols,
    selectionMode,
    setSelectionMode,
    selectedFiles,
    onRefetch,

    showFavorites,
    setShowFavorites,
    favoritesCount,
    activeCollection,
    activeCollectionName,
    setShowCollectionsPanel,
    onClearHistory,
    isSessionView,
    onOpenSessionPanel,
    onToggleViewMode,

    onBatchDownload,
    onBatchDelete,
    onBatchFavorite,
    onBatchAddToCollection,
    onBatchRemoveFromCollection,
    onMoveToCollection,
    onCancelSelectionMode,

    filters,
    onFilterChange,

    isInsightsOpen,
    onToggleInsights,
    activeFilterCount,
    totalMatched,
}) {
    return (
        <div className="sticky top-0 z-20 atelier-glass rounded-2xl p-2.5 sm:p-3 space-y-2 shadow-lg">
            <DashboardHeader
                viewMode={viewMode}
                setViewMode={setViewMode}
                gridCols={gridCols}
                setGridCols={setGridCols}
                selectionMode={selectionMode}
                setSelectionMode={setSelectionMode}
                selectedFilesCount={selectedFiles.size}
                onRefetch={onRefetch}
            />

            <FilterBar
                filters={filters}
                onFilterChange={onFilterChange}
                isInsightsOpen={isInsightsOpen}
                onToggleInsights={onToggleInsights}
                activeFilterCount={activeFilterCount}
                totalMatched={totalMatched}
            />

            <DashboardToolbar
                showFavorites={showFavorites}
                setShowFavorites={setShowFavorites}
                favoritesCount={favoritesCount}
                activeCollection={activeCollection}
                activeCollectionName={activeCollectionName}
                setShowCollectionsPanel={setShowCollectionsPanel}
                onClearHistory={onClearHistory}
                isSessionView={isSessionView}
                onOpenSessionPanel={onOpenSessionPanel}
                onToggleViewMode={onToggleViewMode}
            />

            <AnimatePresence>
                {selectionMode && (
                    <SelectionToolbar
                        selectedFiles={selectedFiles}
                        onDownload={onBatchDownload}
                        onDelete={onBatchDelete}
                        onFavorite={onBatchFavorite}
                        onAddToCollection={onBatchAddToCollection}
                        onRemoveFromCollection={onBatchRemoveFromCollection}
                        onMoveToCollection={onMoveToCollection}
                        onCancel={onCancelSelectionMode}
                        activeCollection={activeCollection}
                    />
                )}
            </AnimatePresence>
        </div>
    );
}
