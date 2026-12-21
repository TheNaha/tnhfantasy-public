import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
    PanelLeftOpen, PanelLeftClose, PanelRightOpen, MessageSquare, Sparkles,
    Loader2, Download, FileJson, BookOpen, BookMarked, GitBranch, Search,
    X, UserPlus, Tv, MoreHorizontal, ArrowLeft, Clock, Flame, Eye, EyeOff, Type, RotateCcw, Maximize2, Minimize2
} from 'lucide-react';
import clsx from 'clsx';
import { getAvatarUrl } from '../../hooks/useWorldVault';
import CompanionPickerModal from './CompanionPickerModal';
import WorldStagePill from '../workspace/WorldStagePill';

export default function ChatWorkspaceHeader({
    chatsCollapsed,
    setChatsCollapsed,
    linkedCharacter,
    handleAvatarClick,
    activeChat,
    triggerAutoTitle,
    isGeneratingTitle,
    activeChatId,
    handleExportChat,
    handleExportChatJsonl,
    handleExportToStory,
    exportToStoryMutation,
    messages,
    setTimelineVisible,
    contextCollapsed,
    setContextCollapsed,
    onSearchChange,
    characters = [],
    targetCharacterId = '',
    setTargetCharacterId,
    handleChatUpdate,
    onToggleStageMode,
    isStageMode = false,
    focusMode = false,
    onToggleFocusMode,
    worlds = [],
    onMentionCharacter,
    onOpenLedger,
    consequenceThreadCount = 0,
    nearbyExtraCount = 0,
    portraitCollapsed = false,
    onTogglePortrait,
    isInterfacePrimary = false,
    canToggleStageCard = false,
    chatWidth = 'standard',
    onChangeChatWidth,
    chatFontSize = 'md',
    onChangeChatFontSize,
    onResetLayout,
    canGenerateSceneArt = false,
    generatingSceneArt = false,
    onGenerateSceneArt,
    bookViewOpen = false,
    onToggleBookView,
    onOpenChapterOutline,
    chapterCount = 0,
}) {
    const [showCompanionModal, setShowCompanionModal] = useState(false);
    const [searchQuery, setSearchQuery] = useState('');
    const [searchOpen, setSearchOpen] = useState(false);
    const [menuOpen, setMenuOpen] = useState(false);
    const [displayOpen, setDisplayOpen] = useState(false);
    const [failedAvatars, setFailedAvatars] = useState({});
    const navigate = useNavigate();
    const markAvatarFailed = (id) => setFailedAvatars((prev) => (prev[id] ? prev : { ...prev, [id]: true }));

    const handleSearchToggle = () => {
        if (searchOpen) {
            setSearchQuery('');
            onSearchChange?.('');
        }
        setSearchOpen(!searchOpen);
    };

    const handleSearchInput = (e) => {
        const value = e.target.value;
        setSearchQuery(value);
        onSearchChange?.(value);
    };
    return (
        <div className="h-12 lg:h-14 border-b border-[var(--atelier-border)] flex items-center justify-between px-2 sm:px-4 shrink-0 atelier-glass-strong z-20 gap-1.5 sm:gap-2 relative">
            <div className="flex items-center gap-2 sm:gap-2.5 min-w-0 flex-1 overflow-hidden">
                <button
                    type="button"
                    onClick={() => setChatsCollapsed(c => !c)}
                    className="hidden lg:flex p-1.5 text-gray-400 hover:text-white rounded-lg hover:bg-white/5 transition-colors shrink-0"
                    title={chatsCollapsed ? 'Show chats panel' : 'Hide chats panel'}
                >
                    {chatsCollapsed ? <PanelLeftOpen size={17} /> : <PanelLeftClose size={17} />}
                </button>
                {activeChat?.world_id && (
                    <button
                        type="button"
                        onClick={() => navigate(`/worlds/${activeChat.world_id}`)}
                        className="hidden md:inline-flex items-center gap-1 px-2 py-1 rounded-lg text-gray-400 hover:text-cyan-200 hover:bg-white/5 text-2xs font-medium transition-colors shrink-0"
                        title="Back to World Hub"
                        aria-label="Back to World Hub"
                    >
                        <ArrowLeft size={13} />
                    </button>
                )}
                {/* Companion & Character Roster Tray */}
                <div className="flex items-center -space-x-1.5 sm:space-x-1 shrink-0">
                    {/* Primary Character Avatar */}
                    <button
                        type="button"
                        aria-label={linkedCharacter?.name ? `View ${linkedCharacter.name}'s avatar` : 'View avatar'}
                        onClick={() => {
                            if (setTargetCharacterId) setTargetCharacterId('');
                            if (linkedCharacter?.avatar_path) handleAvatarClick(getAvatarUrl(linkedCharacter.id));
                        }}
                        className={clsx(
                            "w-8 h-8 rounded-full bg-gradient-to-br from-blue-500/20 to-purple-500/20 border flex items-center justify-center shrink-0 overflow-hidden transition-all",
                            (!targetCharacterId || targetCharacterId === linkedCharacter?.id)
                                ? "ring-2 ring-cyan-500/70 border-cyan-400/80 z-10"
                                : "border-white/10 opacity-75 hover:opacity-100"
                        )}
                        title={linkedCharacter ? `${linkedCharacter.name} (Primary — Click to focus)` : 'Narrator / World'}
                    >
                        {linkedCharacter?.avatar_path && !failedAvatars[linkedCharacter.id]
                            ? <img src={getAvatarUrl(linkedCharacter.id)} alt="" onError={() => markAvatarFailed(linkedCharacter.id)} className="w-full h-full object-cover object-top" />
                            : <span className="text-xs font-bold text-cyan-300">{linkedCharacter?.name ? linkedCharacter.name.charAt(0).toUpperCase() : <MessageSquare className="text-cyan-400" size={14} />}</span>
                        }
                    </button>

                    {/* Additional Companion Avatars (hidden on narrow mobile to keep title legible) */}
                    {activeChat?.additional_character_ids?.map((companionId) => {
                        const companion = characters.find(c => c.id === companionId);
                        if (!companion) return null;
                        const isTargeted = targetCharacterId === companion.id;
                        return (
                            <button
                                key={companion.id}
                                type="button"
                                aria-label={`Target companion ${companion.name}`}
                                onClick={() => setTargetCharacterId?.(isTargeted ? '' : companion.id)}
                                className={clsx(
                                    "hidden sm:flex w-7 h-7 sm:w-8 sm:h-8 rounded-full bg-[var(--atelier-sunken)] border items-center justify-center shrink-0 overflow-hidden transition-all",
                                    isTargeted
                                        ? "ring-2 ring-purple-500 border-purple-400 z-10"
                                        : "border-[var(--atelier-border)] opacity-75 hover:opacity-100"
                                )}
                                title={`${companion.name} (Companion — Click to target)`}
                            >
                                {companion.avatar_path && !failedAvatars[companion.id] ? (
                                    <img src={getAvatarUrl(companion.id)} alt="" onError={() => markAvatarFailed(companion.id)} className="w-full h-full object-cover object-top" />
                                ) : (
                                    <span className="text-2xs font-bold text-[var(--atelier-text)]">{companion.name.charAt(0).toUpperCase()}</span>
                                )}
                            </button>
                        );
                    })}

                    {/* Add Companion Button */}
                    {activeChatId && (
                        <button
                            type="button"
                            onClick={() => setShowCompanionModal(true)}
                            aria-label="Manage companions in party"
                            className="hidden sm:flex w-7 h-7 rounded-full border border-dashed border-[var(--atelier-border-strong)] hover:border-[var(--atelier-accent)] bg-[var(--atelier-sunken)] text-[var(--atelier-text-muted)] hover:text-[var(--atelier-accent)] items-center justify-center transition-all ml-1 shrink-0"
                            title="Manage companions in party"
                        >
                            <UserPlus size={12} />
                        </button>
                    )}
                </div>
                <div className="min-w-[120px] flex-1">
                    <h2 className="font-semibold text-[var(--atelier-text)] flex items-center gap-1.5 text-sm leading-tight">
                        <span className="truncate">{activeChat?.name || 'Roleplay Session'}</span>
                        <button
                            type="button"
                            onClick={triggerAutoTitle}
                            disabled={isGeneratingTitle}
                            className="hidden sm:inline-flex text-2xs bg-blue-500/10 text-blue-300 px-1.5 py-0.5 rounded hover:bg-blue-500/20 transition-colors items-center gap-1 disabled:opacity-50 shrink-0"
                            title="Auto-generate title"
                        >
                            {isGeneratingTitle ? <Loader2 size={10} className="animate-spin" /> : <Sparkles size={10} />}
                        </button>
                    </h2>
                    <p className="text-2xs text-gray-400 truncate leading-tight">
                        {linkedCharacter ? linkedCharacter.name : (activeChatId ? 'Narrator / World' : 'Select a chat')}
                        {activeChat?.persona_name && ` · as ${activeChat.persona_name}`}
                        {activeChat?.world_role && ` · ${activeChat.world_role}`}
                    </p>
                </div>
            </div>

            <div className="flex items-center gap-1 sm:gap-1.5 shrink-0">
                {searchOpen && (
                    <div className="relative hidden md:block">
                        <input
                            type="text"
                            value={searchQuery}
                            onChange={handleSearchInput}
                            aria-label="Search messages" placeholder="Search messages..."
                            className="w-36 xl:w-48 px-3 py-1 pl-7 bg-gray-800/90 border border-white/10 rounded-lg text-xs text-gray-200 placeholder-gray-500 focus:outline-none focus:border-cyan-500/50"
                            autoFocus
                        />
                        <Search size={12} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-gray-500" />
                    </div>
                )}
                {activeChat?.id && (
                    <WorldStagePill
                        worldId={activeChat.world_id}
                        worlds={worlds}
                        timelineId={activeChat.timeline_id}
                        locationId={activeChat.location_id}
                        locationLabel={activeChat.story_location || activeChat.state_snapshot?.location || activeChat.state_snapshot?.story_location}
                        storyTime={activeChat.story_time}
                        stateSnapshot={activeChat.state_snapshot}
                        ownerKind="chat"
                        ownerId={activeChatId}
                        onMentionCharacter={onMentionCharacter}
                        className="hidden xl:inline-flex max-w-[240px] 2xl:max-w-[380px]"
                    />
                )}
                {activeChatId && onToggleBookView && (
                    <div
                        className="inline-flex items-center rounded-lg bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] p-0.5 shrink-0"
                        role="group"
                        aria-label="Chronicle view mode"
                    >
                        <button
                            type="button"
                            onClick={() => bookViewOpen && onToggleBookView()}
                            data-testid="chronicle-play-view-btn"
                            className={clsx(
                                'px-2 py-1 rounded-md text-2xs font-medium transition-colors',
                                !bookViewOpen
                                    ? 'bg-[var(--atelier-accent-soft)] text-[var(--atelier-accent)]'
                                    : 'text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)]'
                            )}
                            title="Interactive Play & Chronicle timeline"
                        >
                            Play
                        </button>
                        <button
                            type="button"
                            onClick={() => !bookViewOpen && onToggleBookView()}
                            data-testid="chronicle-book-view-btn"
                            className={clsx(
                                'inline-flex items-center gap-1 px-2 py-1 rounded-md text-2xs font-medium transition-colors',
                                bookViewOpen
                                    ? 'bg-[var(--atelier-accent-soft)] text-[var(--atelier-accent)]'
                                    : 'text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)]'
                            )}
                            title="Typeset Book View & Chapter Novelization"
                        >
                            <BookOpen size={11} />
                            <span className="hidden sm:inline">Book</span>
                        </button>
                    </div>
                )}
                {activeChatId && onOpenChapterOutline && (
                    <button
                        type="button"
                        onClick={onOpenChapterOutline}
                        data-testid="chronicle-chapters-btn"
                        aria-label="Open chapter outline"
                        title="Chapter Outline & Dividers"
                        className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] text-2xs font-medium text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] hover:border-[var(--atelier-accent)] transition-colors shrink-0"
                    >
                        <BookMarked size={12} className="text-[var(--atelier-accent)]" />
                        {chapterCount > 0 && <span className="hidden sm:inline">{chapterCount}</span>}
                    </button>
                )}
                {activeChatId && onOpenLedger && (
                    <button
                        type="button"
                        onClick={onOpenLedger}
                        className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-white/[0.05] hover:bg-white/[0.1] text-gray-100 text-2xs font-medium transition-colors shrink-0"
                        style={{ boxShadow: 'inset 0 0 0 1px var(--world-accent-border, rgba(255,255,255,0.12))' }}
                        title="Open World drawer, time controls & active threads"
                    >
                        <Clock size={12} style={{ color: 'var(--world-accent, #22d3ee)' }} />
                        <span className="hidden sm:inline">World</span>
                        {consequenceThreadCount > 0 && (
                            <span className="inline-flex items-center gap-0.5 px-1.5 py-0.2 rounded-full bg-amber-500/20 text-amber-200 text-3xs font-semibold">
                                <Flame size={9} />{consequenceThreadCount}
                            </span>
                        )}
                        {nearbyExtraCount > 0 && (
                            <span className="hidden xl:inline px-1.5 py-0.2 rounded-full bg-white/10 text-gray-200 text-3xs font-medium">
                                +{nearbyExtraCount}
                            </span>
                        )}
                    </button>
                )}
                {onToggleFocusMode && (
                    <button
                        type="button"
                        onClick={onToggleFocusMode}
                        className={clsx(
                            "p-1.5 rounded-lg transition-colors shrink-0 hidden sm:flex",
                            focusMode ? "text-white bg-white/15" : "text-gray-400 hover:text-white hover:bg-white/5"
                        )}
                        title={focusMode ? "Exit Focus Mode (Shift+F)" : "Focus Mode (Shift+F)"}
                        aria-label={focusMode ? "Exit Focus Mode" : "Enter Focus Mode"}
                    >
                        {focusMode ? <Minimize2 size={15} /> : <Maximize2 size={15} />}
                    </button>
                )}
                <div className="relative hidden md:block">
                    <button
                        type="button"
                        onClick={() => { setDisplayOpen((v) => !v); setMenuOpen(false); }}
                        className={clsx(
                            "p-1.5 rounded-lg transition-colors shrink-0",
                            displayOpen ? "text-cyan-200 bg-cyan-500/15" : "text-gray-400 hover:text-white hover:bg-white/5"
                        )}
                        title="Reading width, text size & layout"
                    >
                        <Type size={15} />
                    </button>
                    {displayOpen && (
                        <>
                            <div className="fixed inset-0 z-30" onClick={() => setDisplayOpen(false)} />
                            <div className="absolute right-0 mt-1.5 w-56 rounded-xl bg-gray-900/95 backdrop-blur-xl border border-white/15 p-3 shadow-2xl space-y-3 z-50">
                                <div>
                                    <div className="text-2xs font-semibold uppercase tracking-wider text-gray-400 mb-1.5">Reading Width</div>
                                    <div className="grid grid-cols-3 gap-1">
                                        {[['compact', 'Compact'], ['standard', 'Standard'], ['wide', 'Wide']].map(([val, lbl]) => (
                                            <button
                                                key={val}
                                                type="button"
                                                onClick={() => onChangeChatWidth?.(val)}
                                                className={clsx(
                                                    "px-2 py-1 rounded-lg text-2xs font-medium border transition-colors",
                                                    chatWidth === val
                                                        ? "bg-cyan-500/20 border-cyan-400/40 text-cyan-100"
                                                        : "bg-white/5 border-white/10 text-gray-400 hover:text-white"
                                                )}
                                            >
                                                {lbl}
                                            </button>
                                        ))}
                                    </div>
                                </div>
                                <div>
                                    <div className="text-2xs font-semibold uppercase tracking-wider text-gray-400 mb-1.5">Text Size</div>
                                    <div className="grid grid-cols-3 gap-1">
                                        {[['sm', 'S'], ['md', 'M'], ['lg', 'L']].map(([val, lbl]) => (
                                            <button
                                                key={val}
                                                type="button"
                                                onClick={() => onChangeChatFontSize?.(val)}
                                                className={clsx(
                                                    "px-2 py-1 rounded-lg text-2xs font-medium border transition-colors",
                                                    chatFontSize === val
                                                        ? "bg-cyan-500/20 border-cyan-400/40 text-cyan-100"
                                                        : "bg-white/5 border-white/10 text-gray-400 hover:text-white"
                                                )}
                                            >
                                                {lbl}
                                            </button>
                                        ))}
                                    </div>
                                </div>
                                {onResetLayout && (
                                    <div className="pt-1.5 border-t border-white/10 flex justify-end">
                                        <button
                                            type="button"
                                            onClick={() => { onResetLayout(); setDisplayOpen(false); }}
                                            className="inline-flex items-center gap-1 text-2xs text-gray-400 hover:text-white"
                                        >
                                            <RotateCcw size={11} /> Reset layout
                                        </button>
                                    </div>
                                )}
                            </div>
                        </>
                    )}
                </div>
                <div className="relative hidden lg:block">
                    <button
                        type="button"
                        onClick={() => { setMenuOpen((v) => !v); setDisplayOpen(false); }}
                        aria-label="More chat actions"
                        aria-expanded={menuOpen}
                        className="p-1.5 text-gray-400 hover:text-white rounded-lg hover:bg-white/5 transition-colors shrink-0"
                        title="More actions"
                    >
                        <MoreHorizontal size={16} />
                    </button>
                    {menuOpen && (
                        <>
                            <div className="fixed inset-0 z-30" onClick={() => setMenuOpen(false)} />
                            <div className="absolute right-0 mt-1.5 w-56 rounded-xl bg-gray-900 border border-white/10 shadow-2xl py-1.5 z-40 text-xs">
                                <button
                                    type="button"
                                    onClick={() => { setMenuOpen(false); handleSearchToggle(); }}
                                    className="w-full px-3 py-2 text-left flex items-center gap-2 text-gray-200 hover:bg-white/5"
                                >
                                    <Search size={13} /> {searchOpen ? 'Close search' : 'Search messages'}
                                </button>
                                <button
                                    type="button"
                                    onClick={() => { setMenuOpen(false); setTimelineVisible(true); }}
                                    className="w-full px-3 py-2 text-left flex items-center gap-2 text-gray-200 hover:bg-white/5"
                                >
                                    <GitBranch size={13} /> Branch timeline
                                </button>
                                {canToggleStageCard && onTogglePortrait && (
                                    <button
                                        type="button"
                                        onClick={() => { setMenuOpen(false); onTogglePortrait(); }}
                                        className="w-full px-3 py-2 text-left flex items-center gap-2 text-gray-200 hover:bg-white/5"
                                    >
                                        {portraitCollapsed ? <Eye size={13} /> : <EyeOff size={13} />}
                                        {portraitCollapsed ? 'Show stage card' : `Hide ${isInterfacePrimary ? 'console' : 'portrait'} card`}
                                    </button>
                                )}
                                {onToggleStageMode && (
                                    <button
                                        type="button"
                                        onClick={() => { setMenuOpen(false); onToggleStageMode(); }}
                                        className="w-full px-3 py-2 text-left flex items-center gap-2 text-purple-200 hover:bg-white/5"
                                    >
                                        <Tv size={13} /> {isStageMode ? 'Exit Stage Mode' : 'Visual Novel Stage Mode'}
                                    </button>
                                )}
                                {canGenerateSceneArt && onGenerateSceneArt && (
                                    <button
                                        type="button"
                                        disabled={generatingSceneArt}
                                        onClick={() => { setMenuOpen(false); onGenerateSceneArt(); }}
                                        className="w-full px-3 py-2 text-left flex items-center gap-2 text-purple-300 hover:bg-white/5 disabled:opacity-40"
                                    >
                                        <Sparkles size={13} /> {generatingSceneArt ? 'Painting scene…' : 'Generate scene art'}
                                    </button>
                                )}
                                <div className="my-1 border-t border-white/10" />
                                {onToggleBookView ? (
                                    <button
                                        type="button"
                                        onClick={() => { setMenuOpen(false); onToggleBookView(); }}
                                        disabled={!activeChatId}
                                        className="w-full px-3 py-2 text-left flex items-center gap-2 text-[var(--atelier-accent)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_6%,transparent)] disabled:opacity-40"
                                    >
                                        <BookOpen size={13} />
                                        {bookViewOpen ? 'Return to Interactive Timeline' : 'Open Typeset Book View'}
                                    </button>
                                ) : (
                                    <button
                                        type="button"
                                        onClick={() => { setMenuOpen(false); handleExportToStory(); }}
                                        disabled={!activeChatId || !messages.length || exportToStoryMutation?.isPending}
                                        className="w-full px-3 py-2 text-left flex items-center gap-2 text-indigo-300 hover:bg-white/5 disabled:opacity-40"
                                    >
                                        {exportToStoryMutation?.isPending ? <Loader2 size={13} className="animate-spin" /> : <BookOpen size={13} />}
                                        Open copy in Story Sandbox
                                    </button>
                                )}
                                <button
                                    type="button"
                                    onClick={() => { setMenuOpen(false); handleExportChat(); }}
                                    disabled={!activeChatId || !messages.length}
                                    className="w-full px-3 py-2 text-left flex items-center gap-2 text-gray-300 hover:bg-white/5 disabled:opacity-40"
                                >
                                    <Download size={13} /> Export Markdown
                                </button>
                                <button
                                    type="button"
                                    onClick={() => { setMenuOpen(false); handleExportChatJsonl(); }}
                                    disabled={!activeChatId || !messages.length}
                                    className="w-full px-3 py-2 text-left flex items-center gap-2 text-gray-300 hover:bg-white/5 disabled:opacity-40"
                                >
                                    <FileJson size={13} /> Export JSONL (ST)
                                </button>
                            </div>
                        </>
                    )}
                </div>
                {contextCollapsed && (
                    <button
                        type="button"
                        onClick={() => setContextCollapsed(false)}
                        className="hidden lg:inline-flex items-center gap-1 px-2 py-1 text-2xs font-semibold text-gray-300 hover:text-white bg-white/5 hover:bg-white/10 border border-white/10 rounded-lg transition-colors shrink-0"
                        title="Show Context & Settings panel"
                    >
                        <PanelRightOpen size={14} />
                        <span className="hidden xl:inline">GM</span>
                    </button>
                )}
            </div>

            <CompanionPickerModal
                isOpen={showCompanionModal}
                onClose={() => setShowCompanionModal(false)}
                characters={characters}
                primaryCharacterId={linkedCharacter?.id}
                additionalCharacterIds={activeChat?.additional_character_ids || []}
                onSave={(ids) => handleChatUpdate?.({ additional_character_ids: ids })}
            />
        </div>
    );
}
