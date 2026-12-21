import React, { useCallback, useState } from 'react';
import {
    BookOpen, Sparkles, Loader2, Check, Layers,
    Download, MessageSquare, PanelLeftOpen, PanelLeftClose,
    PanelRightOpen, MoreHorizontal, Volume2, Globe, History, Compass,
    Type, Maximize2, Minimize2, ScrollText, RotateCcw,
} from 'lucide-react';
import clsx from 'clsx';
import WorldStagePill from '../workspace/WorldStagePill';

export default React.memo(function StoryHeader({
    activeStory,
    activeChapter,
    activeChapterId,
    worlds = [],
    isGeneratingTitle,
    onAutoGenerateTitle,
    isSaving,
    saveStatus = 'saved', // 'saved' | 'dirty' | 'saving'
    onSave,
    isStreaming,
    isPanelOpen,
    onTogglePanel,
    storiesCollapsed = false,
    onToggleStories,
    focusMode = false,
    onToggleFocusMode,
    readingWidth = 'standard',
    onReadingWidthChange,
    fontSize = 'md',
    onFontSizeChange,
    fontFamily = 'serif',
    onFontFamilyChange,
    onResetLayout,
    onSummarizeChapter,
    mobileTab,
    onOpenContextMobile,
    onTitleChange,
    onExport,
    onStartChat,
    isStartingChat,
    onOpenOriginChat,
    onScanWorldbuilding,
    isDiscoveringWorld = false,
    onNarrate,
    onPublish,
    isPublished = false,
    onOpenRevisions,
    onUpgradeToChronicle,
    isUpgradingChronicle = false,
}) {
    const serverTitle = activeStory?.title || '';
    const [draftTitle, setDraftTitle] = useState(serverTitle);
    const [syncedTitle, setSyncedTitle] = useState(serverTitle);
    const [menuOpen, setMenuOpen] = useState(false);
    const [displayOpen, setDisplayOpen] = useState(false);

    if (serverTitle !== syncedTitle) {
        setSyncedTitle(serverTitle);
        setDraftTitle(serverTitle);
    }

    const handleTitleKeyDown = useCallback((e) => {
        if (e.key !== 'Enter') return;
        e.preventDefault();
        e.currentTarget.blur();
    }, []);

    const snap = activeStory?.state_snapshot && typeof activeStory.state_snapshot === 'object'
        ? activeStory.state_snapshot
        : {};
    const wc = snap.world_clock && typeof snap.world_clock === 'object' ? snap.world_clock : {};

    return (
        <div className="h-14 lg:h-16 border-b border-white/5 flex items-center justify-between px-2.5 sm:px-4 bg-gray-900/60 backdrop-blur-md z-20 shrink-0 gap-2 relative">
            {/* Left: Sidebar Toggle + Clean Title & Chapter Subtitle */}
            <div className="flex items-center gap-2 min-w-[140px] flex-1 overflow-hidden">
                {onToggleStories && (
                    <button
                        type="button"
                        onClick={onToggleStories}
                        className="hidden lg:flex p-1.5 text-gray-400 hover:text-white rounded-xl hover:bg-white/5 transition-colors shrink-0"
                        title={storiesCollapsed ? 'Show stories sidebar' : 'Hide stories sidebar'}
                        aria-label={storiesCollapsed ? 'Show stories sidebar' : 'Hide stories sidebar'}
                    >
                        {storiesCollapsed ? <PanelLeftOpen size={17} /> : <PanelLeftClose size={17} />}
                    </button>
                )}
                <div className="w-8 h-8 sm:w-9 sm:h-9 rounded-xl bg-gradient-to-br from-indigo-500/20 to-purple-500/20 border border-white/10 hidden sm:flex items-center justify-center shrink-0">
                    <BookOpen className="text-indigo-400" size={17} />
                </div>
                <div className="min-w-0 flex-1">
                    <input
                        type="text"
                        value={draftTitle}
                        onChange={(e) => setDraftTitle(e.target.value)}
                        onBlur={onTitleChange}
                        onKeyDown={handleTitleKeyDown}
                        placeholder="Untitled story"
                        aria-label="Story title"
                        className="bg-transparent font-semibold text-gray-100 focus:outline-none focus:ring-1 focus:ring-indigo-500/50 rounded px-1 -mx-1 transition-all w-full truncate text-sm sm:text-base leading-tight"
                    />
                    <div className="flex items-center gap-2 min-w-0 text-xs text-gray-400 leading-tight mt-0.5">
                        <span className="truncate font-medium text-gray-300">
                            {activeChapter ? (activeChapter.title || `Chapter ${activeChapter.chapter_number}`) : 'Select a chapter'}
                        </span>
                        {activeStory?.genre && (
                            <span className="hidden md:inline text-gray-500 truncate shrink-0">· {activeStory.genre}</span>
                        )}
                        {activeStory?.chat_id && (
                            <button
                                type="button"
                                onClick={() => onOpenOriginChat?.(activeStory.chat_id)}
                                className="text-2xs text-cyan-300/90 hover:text-cyan-200 inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md bg-cyan-500/10 border border-cyan-400/25 transition-colors shrink-0"
                                title="Switch to Live Chat mode on this shared timeline"
                            >
                                <MessageSquare size={10} />
                                <span>Live Chat</span>
                            </button>
                        )}
                        {activeStory?.timeline_id && activeChapterId && (
                            <button
                                type="button"
                                onClick={async () => {
                                    try {
                                        const res = await fetch(`/api/v2/timelines/${activeStory.timeline_id}/commit-story-chapter`, {
                                            method: 'POST',
                                            headers: { 'Content-Type': 'application/json' },
                                            body: JSON.stringify({ chapter_id: activeChapterId }),
                                        });
                                        if (!res.ok) throw new Error(`HTTP ${res.status}`);
                                        const { toast } = await import('react-hot-toast');
                                        toast.success('Synced chapter events to shared timeline');
                                    } catch (err) {
                                        const { toast } = await import('react-hot-toast');
                                        toast.error(err?.message || 'Timeline sync failed');
                                    }
                                }}
                                className="text-2xs text-emerald-300/90 hover:text-emerald-200 inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md bg-emerald-500/10 border border-emerald-400/25 transition-colors shrink-0 whitespace-nowrap"
                                title="Extract time, location, and consequence updates from this chapter into the shared timeline"
                            >
                                <Check size={10} />
                                <span className="hidden sm:inline">Sync Timeline</span>
                                <span className="sm:hidden">Sync</span>
                            </button>
                        )}
                    </div>
                </div>
            </div>

            {/* Right: Live WorldStagePill + Canonical Actions + Overflow Menu + Inspector Toggle */}
            <div className="flex items-center gap-1.5 shrink-0">
                {activeStory?.id && (
                    <WorldStagePill
                        worldId={activeStory.world_id}
                        worlds={worlds}
                        timelineId={activeStory.timeline_id}
                        locationId={activeStory.location_ids?.[0] || null}
                        locationLabel={wc.location || snap.story_location || snap.location || ''}
                        storyTime={wc.time_of_day || ''}
                        stateSnapshot={snap}
                        ownerKind="story"
                        ownerId={activeStory.id}
                        className="hidden md:inline-flex"
                    />
                )}

                {activeChapterId && (
                    <button
                        type="button"
                        onClick={onSave}
                        disabled={isStreaming || isSaving}
                        className={clsx(
                            "flex items-center gap-1.5 px-2.5 py-1.5 text-xs rounded-lg border transition-colors disabled:opacity-40 shrink-0",
                            (isSaving || saveStatus === 'saving')
                                ? "bg-indigo-500/15 text-indigo-300 border-indigo-500/25"
                                : saveStatus === 'dirty'
                                    ? "bg-amber-500/15 text-amber-200 border-amber-500/30 hover:bg-amber-500/25"
                                    : "bg-emerald-500/10 text-emerald-300/90 border-emerald-500/20 hover:bg-emerald-500/20"
                        )}
                        title="Save chapter (Ctrl/Cmd+S) — autosaves 1.5s after you pause"
                    >
                        {(isSaving || saveStatus === 'saving') ? (
                            <><Loader2 size={12} className="animate-spin" /><span className="hidden sm:inline">Saving…</span></>
                        ) : saveStatus === 'dirty' ? (
                            <><span className="w-1.5 h-1.5 rounded-full bg-amber-400" /><span className="hidden sm:inline">Unsaved</span></>
                        ) : (
                            <><Check size={12} /><span className="hidden sm:inline">Saved</span></>
                        )}
                    </button>
                )}

                {onUpgradeToChronicle && activeStory && (
                    <button
                        type="button"
                        onClick={onUpgradeToChronicle}
                        disabled={isUpgradingChronicle}
                        data-testid="upgrade-to-chronicle-btn"
                        className="flex items-center gap-1.5 px-2.5 py-1.5 text-xs bg-[var(--atelier-accent-soft)] text-[var(--atelier-accent)] border border-[color-mix(in_oklch,var(--atelier-accent)_35%,transparent)] rounded-lg hover:opacity-90 transition-opacity disabled:opacity-40 shrink-0"
                        title="Create a Unified Chronicle copy of this Story with chapter dividers, interleaved dialogue, cutaways, and Book View"
                    >
                        {isUpgradingChronicle ? <Loader2 size={13} className="animate-spin" /> : <Sparkles size={13} />}
                        <span className="hidden xl:inline">Upgrade to Chronicle</span>
                    </button>
                )}

                {onStartChat && activeStory && (
                    <button
                        type="button"
                        onClick={onStartChat}
                        disabled={isStartingChat}
                        className="flex items-center gap-1.5 px-2.5 py-1.5 text-xs bg-indigo-500/15 text-indigo-300 border border-indigo-500/25 rounded-lg hover:bg-indigo-500/25 transition-colors disabled:opacity-30 shrink-0"
                        title="Roleplay this scene in live Chat"
                    >
                        {isStartingChat ? <Loader2 size={13} className="animate-spin" /> : <MessageSquare size={13} />}
                        <span className="hidden 2xl:inline">Roleplay Chat</span>
                    </button>
                )}

                {/* Display Popover: Reading width, font size, serif/sans, reset layout */}
                {onReadingWidthChange && (
                    <div className="relative">
                        <button
                            type="button"
                            onClick={() => { setDisplayOpen((v) => !v); setMenuOpen(false); }}
                            aria-label="Display settings"
                            aria-expanded={displayOpen}
                            title="Display settings (width, font size, typeface)"
                            className={clsx(
                                "inline-flex items-center gap-1 px-2 py-1.5 rounded-lg text-xs transition-colors border shrink-0",
                                displayOpen
                                    ? "bg-indigo-500/20 text-indigo-200 border-indigo-500/35"
                                    : "bg-white/5 text-gray-300 border-white/5 hover:text-white hover:bg-white/10"
                            )}
                        >
                            <Type size={13} />
                            <span className="hidden xl:inline text-2xs">Display</span>
                        </button>
                        {displayOpen && (
                            <>
                                <div className="fixed inset-0 z-30" onClick={() => setDisplayOpen(false)} />
                                <div className="absolute right-0 mt-1.5 w-60 rounded-xl bg-gray-900/95 backdrop-blur-xl border border-white/10 shadow-2xl p-3 z-40 text-xs space-y-3">
                                    <div>
                                        <div className="text-3xs uppercase tracking-wider text-gray-400 font-semibold mb-1.5">Reading Width</div>
                                        <div className="grid grid-cols-3 gap-1">
                                            {[
                                                { id: 'compact', label: 'Compact' },
                                                { id: 'standard', label: 'Standard' },
                                                { id: 'wide', label: 'Wide' },
                                            ].map((opt) => (
                                                <button
                                                    key={opt.id}
                                                    type="button"
                                                    onClick={() => onReadingWidthChange(opt.id)}
                                                    className={clsx(
                                                        "py-1 rounded-md text-2xs font-medium transition-colors border",
                                                        readingWidth === opt.id
                                                            ? "bg-indigo-500/25 text-indigo-200 border-indigo-400/40"
                                                            : "bg-white/[0.03] text-gray-400 border-white/5 hover:text-gray-200"
                                                    )}
                                                >
                                                    {opt.label}
                                                </button>
                                            ))}
                                        </div>
                                    </div>
                                    <div>
                                        <div className="text-3xs uppercase tracking-wider text-gray-400 font-semibold mb-1.5">Text Size</div>
                                        <div className="grid grid-cols-3 gap-1">
                                            {[
                                                { id: 'sm', label: 'S' },
                                                { id: 'md', label: 'M' },
                                                { id: 'lg', label: 'L' },
                                            ].map((opt) => (
                                                <button
                                                    key={opt.id}
                                                    type="button"
                                                    onClick={() => onFontSizeChange?.(opt.id)}
                                                    className={clsx(
                                                        "py-1 rounded-md text-2xs font-medium transition-colors border",
                                                        fontSize === opt.id
                                                            ? "bg-indigo-500/25 text-indigo-200 border-indigo-400/40"
                                                            : "bg-white/[0.03] text-gray-400 border-white/5 hover:text-gray-200"
                                                    )}
                                                >
                                                    {opt.label}
                                                </button>
                                            ))}
                                        </div>
                                    </div>
                                    <div>
                                        <div className="text-3xs uppercase tracking-wider text-gray-400 font-semibold mb-1.5">Typeface</div>
                                        <div className="grid grid-cols-2 gap-1">
                                            {[
                                                { id: 'serif', label: 'Book Serif' },
                                                { id: 'sans', label: 'Clean Sans' },
                                            ].map((opt) => (
                                                <button
                                                    key={opt.id}
                                                    type="button"
                                                    onClick={() => onFontFamilyChange?.(opt.id)}
                                                    className={clsx(
                                                        "py-1 rounded-md text-2xs font-medium transition-colors border",
                                                        fontFamily === opt.id
                                                            ? "bg-indigo-500/25 text-indigo-200 border-indigo-400/40"
                                                            : "bg-white/[0.03] text-gray-400 border-white/5 hover:text-gray-200"
                                                    )}
                                                >
                                                    {opt.label}
                                                </button>
                                            ))}
                                        </div>
                                    </div>
                                    {onResetLayout && (
                                        <button
                                            type="button"
                                            onClick={() => { onResetLayout(); setDisplayOpen(false); }}
                                            className="w-full pt-2 border-t border-white/10 flex items-center justify-center gap-1.5 text-2xs text-gray-400 hover:text-gray-200 transition-colors"
                                        >
                                            <RotateCcw size={11} />
                                            Reset layout
                                        </button>
                                    )}
                                </div>
                            </>
                        )}
                    </div>
                )}

                {/* Focus Mode toggle */}
                {onToggleFocusMode && (
                    <button
                        type="button"
                        onClick={onToggleFocusMode}
                        className={clsx(
                            "hidden lg:inline-flex p-1.5 rounded-lg transition-colors border shrink-0",
                            focusMode
                                ? "bg-purple-500/20 text-purple-200 border-purple-500/35"
                                : "bg-white/5 text-gray-400 border-white/5 hover:text-white hover:bg-white/10"
                        )}
                        title={focusMode ? "Exit Focus Mode (Ctrl+Shift+F)" : "Focus Mode — hide sidebars (Ctrl+Shift+F)"}
                        aria-label={focusMode ? "Exit Focus Mode" : "Focus Mode"}
                    >
                        {focusMode ? <Minimize2 size={15} /> : <Maximize2 size={15} />}
                    </button>
                )}

                {/* Overflow Menu: Auto Title, Discover Lore, Narrate, Export, Publish, Revisions */}
                <div className="relative">
                    <button
                        type="button"
                        onClick={() => setMenuOpen((v) => !v)}
                        aria-label="More story actions"
                        aria-expanded={menuOpen}
                        title="More story actions"
                        className={clsx(
                            "p-1.5 rounded-lg transition-colors border shrink-0",
                            menuOpen
                                ? "bg-indigo-500/20 text-indigo-200 border-indigo-500/35"
                                : "bg-white/5 text-gray-400 border-white/5 hover:text-white hover:bg-white/10"
                        )}
                    >
                        <MoreHorizontal size={16} />
                    </button>
                    {menuOpen && (
                        <>
                            <div className="fixed inset-0 z-30" onClick={() => setMenuOpen(false)} />
                            <div className="absolute right-0 mt-1.5 w-52 rounded-xl bg-gray-900/95 backdrop-blur-xl border border-white/10 shadow-2xl py-1.5 z-40 text-xs">
                                {activeChapter && onAutoGenerateTitle && (
                                    <button
                                        type="button"
                                        onClick={() => { setMenuOpen(false); onAutoGenerateTitle(); }}
                                        disabled={isGeneratingTitle}
                                        className="w-full px-3 py-2 text-left flex items-center gap-2 text-indigo-300 hover:bg-white/5 disabled:opacity-40"
                                        title="Auto-generate chapter title using AI"
                                    >
                                        {isGeneratingTitle ? <Loader2 size={14} className="animate-spin" /> : <Sparkles size={14} />}
                                        Auto Title Chapter
                                    </button>
                                )}
                                {activeChapter && onSummarizeChapter && (
                                    <button
                                        type="button"
                                        onClick={() => { setMenuOpen(false); onSummarizeChapter(); }}
                                        disabled={isStreaming}
                                        className="w-full px-3 py-2 text-left flex items-center gap-2 text-emerald-300 hover:bg-white/5 disabled:opacity-40"
                                        title="Summarize this chapter with AI"
                                    >
                                        <ScrollText size={14} />
                                        Summarize Chapter
                                    </button>
                                )}
                                {onScanWorldbuilding && (
                                    <button
                                        type="button"
                                        onClick={() => { setMenuOpen(false); onScanWorldbuilding(); }}
                                        disabled={isDiscoveringWorld}
                                        className="w-full px-3 py-2 text-left flex items-center gap-2 text-amber-300 hover:bg-white/5 disabled:opacity-40"
                                        title="Discover novel entities and lore from this scene"
                                    >
                                        {isDiscoveringWorld ? <Loader2 size={14} className="animate-spin" /> : <Compass size={14} />}
                                        Discover Lore
                                    </button>
                                )}
                                {activeChapterId && onNarrate && (
                                    <button
                                        type="button"
                                        onClick={() => { setMenuOpen(false); onNarrate(activeChapterId); }}
                                        className="w-full px-3 py-2 text-left flex items-center gap-2 text-purple-300 hover:bg-white/5"
                                        title="Narrate chapter with TTS"
                                    >
                                        <Volume2 size={14} />
                                        Narrate Chapter
                                    </button>
                                )}
                                {onOpenRevisions && (
                                    <button
                                        type="button"
                                        onClick={() => { setMenuOpen(false); onOpenRevisions(); }}
                                        className="w-full px-3 py-2 text-left flex items-center gap-2 text-sky-300 hover:bg-white/5"
                                    >
                                        <History size={14} />
                                        Revision History
                                    </button>
                                )}
                                {onExport && activeStory && (
                                    <button
                                        type="button"
                                        onClick={() => { setMenuOpen(false); onExport(); }}
                                        className="w-full px-3 py-2 text-left flex items-center gap-2 text-gray-200 hover:bg-white/5"
                                        title="Export story"
                                    >
                                        <Download size={14} />
                                        Export Story
                                    </button>
                                )}
                                {onPublish && !isPublished && (
                                    <button
                                        type="button"
                                        onClick={() => { setMenuOpen(false); onPublish(); }}
                                        className="w-full px-3 py-2 text-left flex items-center gap-2 text-emerald-300 hover:bg-white/5"
                                        title="Publish story to web"
                                    >
                                        <Globe size={14} />
                                        Publish to Web
                                    </button>
                                )}
                            </div>
                        </>
                    )}
                </div>

                <button
                    type="button"
                    onClick={onOpenContextMobile}
                    aria-label="Open context panel"
                    title="Context panel"
                    className={clsx(
                        "p-1.5 rounded-lg transition-colors border flex lg:hidden shrink-0",
                        mobileTab === 'context'
                            ? "bg-indigo-500/20 text-indigo-300 border-indigo-500/30"
                            : "bg-white/5 text-gray-400 border-white/5 hover:text-white hover:bg-white/10"
                    )}
                >
                    <Layers size={17} />
                </button>
                <button
                    type="button"
                    onClick={onTogglePanel}
                    aria-label="Toggle context panel"
                    title={isPanelOpen ? "Hide Story Inspector" : "Show Story Inspector"}
                    className={clsx(
                        "hidden lg:inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-2xs font-semibold transition-colors border shrink-0",
                        isPanelOpen
                            ? "bg-indigo-500/20 text-indigo-200 border-indigo-500/35"
                            : "bg-cyan-500/10 text-cyan-200 border-cyan-500/25 hover:bg-cyan-500/20"
                    )}
                >
                    <PanelRightOpen size={14} />
                    <span className="hidden xl:inline">Inspector</span>
                </button>
            </div>
        </div>
    );
});
