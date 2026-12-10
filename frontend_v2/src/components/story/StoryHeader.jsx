import React, { useCallback, useState } from 'react';
import {
    BookOpen, Sparkles, Loader2, Save, Edit3, Book, Layers,
    Download, MessageSquare, PanelLeftOpen, PanelLeftClose,
    PanelRightOpen, MoreHorizontal, Volume2, Globe, History, Compass,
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
    onSave,
    isStreaming,
    isPreviewMode,
    onTogglePreview,
    isPanelOpen,
    onTogglePanel,
    storiesCollapsed = false,
    onToggleStories,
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
}) {
    const serverTitle = activeStory?.title || '';
    const [draftTitle, setDraftTitle] = useState(serverTitle);
    const [syncedTitle, setSyncedTitle] = useState(serverTitle);
    const [menuOpen, setMenuOpen] = useState(false);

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
                                className="text-2xs text-indigo-300/90 hover:text-indigo-200 inline-flex items-center gap-1 transition-colors shrink-0"
                                title="This story was exported from that chat — open it"
                            >
                                <MessageSquare size={10} />
                                <span>from chat</span>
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
                        className="flex items-center gap-1.5 px-2.5 py-1.5 text-xs bg-emerald-500/15 text-emerald-300 border border-emerald-500/25 rounded-lg hover:bg-emerald-500/25 transition-colors disabled:opacity-30 shrink-0"
                        title="Save chapter content"
                    >
                        {isSaving ? <Loader2 size={13} className="animate-spin" /> : <Save size={13} />}
                        <span className="hidden sm:inline">Save</span>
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

                <button
                    type="button"
                    onClick={onTogglePreview}
                    className={clsx(
                        "p-1.5 rounded-lg transition-colors border shrink-0",
                        isPreviewMode
                            ? "bg-purple-500/20 text-purple-300 border-purple-500/30"
                            : "bg-white/5 text-gray-400 border-white/5 hover:text-white hover:bg-white/10"
                    )}
                    title={isPreviewMode ? "Edit Mode" : "Preview Mode"}
                    aria-label={isPreviewMode ? "Edit Mode" : "Preview Mode"}
                >
                    {isPreviewMode ? <Edit3 size={15} /> : <Book size={15} />}
                </button>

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
