import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
    PanelLeftOpen, PanelLeftClose, PanelRightOpen, MessageSquare, Sparkles,
    Loader2, Download, FileJson, BookOpen, BookMarked, GitBranch, Search,
    X, UserPlus, Tv, MoreHorizontal, ArrowLeft, Eye, EyeOff, Type, RotateCcw, Maximize2, Minimize2
} from 'lucide-react';
import clsx from 'clsx';
import { getAvatarUrl } from '../../hooks/useWorldVault';
import CompanionPickerModal from './CompanionPickerModal';
import { formatWorldClock } from '../../utils/worldClock';
import { useForkHere, useRewindTimeline } from '../../hooks/useTimeline';
import { useConfirmation } from '../../store/confirmationStore';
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
    scene, view = 'play', directorOpen, onDirector, onReturnToPlay, onOwnerChange, setShowScenesModal,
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
    const fork = useForkHere();
    const rewind = useRewindTimeline();
    const { confirm } = useConfirmation();
    const [problem, setProblem] = useState('');
    const clock = scene?.world_clock;
    const present = scene?.present || [];
    const handlePath = async (restore) => {
        if (restore && !await confirm({ title: 'Return to the original future?', message: 'Resume the latest moment on this path.', confirmText: 'Return' })) return;
        const common = { timelineId: scene.timeline_id, playVersion: scene.play_version };
        setProblem('');
        try {
            onOwnerChange(restore ? await rewind.mutateAsync({ ...common, commitId: scene.tip_commit_id }) : await fork.mutateAsync(common));
        } catch (err) { setProblem(err.data?.error || err.message); }
    };
    return <header className="relative z-20 border-b border-[var(--atelier-border)] atelier-glass-strong">
        <div className="h-12 lg:h-14 flex items-center justify-between px-2 sm:px-4 shrink-0 gap-1 sm:gap-2 relative">
            <div className="flex items-center gap-2 sm:gap-2.5 min-w-0 flex-1 overflow-hidden">
                <button
                    type="button"
                    onClick={() => setChatsCollapsed(c => !c)}
                    className="hidden lg:flex p-1.5 text-gray-400 hover:text-white rounded-lg hover:bg-white/5 transition-colors shrink-0"
                    title={chatsCollapsed ? 'Show chats panel' : 'Hide chats panel'}
                >
                    {chatsCollapsed ? <PanelLeftOpen size={17} /> : <PanelLeftClose size={17} />}
                </button>
                {activeChat?.id === activeChatId && activeChat?.world_id && (
                    <button
                        type="button"
                        onClick={() => navigate(`/worlds/${activeChat.world_id}${activeChat.timeline_id ? `?timeline=${activeChat.timeline_id}` : ''}`)}
                        className="inline-flex min-h-11 min-w-11 justify-center items-center rounded-lg text-gray-300 hover:bg-white/5 shrink-0"
                        title="Back to World Hub"
                        aria-label="Back to World Hub"
                    >
                        <ArrowLeft size={13} />
                    </button>
                )}
                {/* Companion & Character Roster Tray */}
                <div className={clsx("items-center -space-x-1.5 sm:space-x-1 shrink-0", activeChat?.timeline_id && !directorOpen ? "hidden" : "flex")}>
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
                <div className="min-w-0 flex-1">
                    <h2 className="font-semibold text-[var(--atelier-text)] flex items-center gap-1.5 text-sm leading-tight">
                        <span className="truncate">{scene?.name || activeChat?.name || 'Roleplay Session'}</span>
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
                    {!activeChat?.timeline_id && <p className="text-2xs text-gray-400 truncate leading-tight">
                        {linkedCharacter ? linkedCharacter.name : (activeChatId ? 'Narrator / World' : 'Select a chat')}
                        {activeChat?.persona_name && ` · as ${activeChat.persona_name}`}
                        {activeChat?.world_role && ` · ${activeChat.world_role}`}
                    </p>}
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
                {activeChatId && onToggleBookView && (
                    <div
                        className="inline-flex items-center rounded-lg bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] p-0.5 shrink-0"
                        role="group"
                        aria-label="Chronicle view mode"
                    >
                        <button
                            type="button"
                            onClick={onReturnToPlay}
                            data-testid="chronicle-play-view-btn"
                            className={clsx(
                                'min-h-11 min-w-11 px-2 rounded-md text-xs font-medium transition-colors',
                                !bookViewOpen && view === 'play'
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
                            data-testid="chronicle-book-view-btn" aria-label="Book"
                            className={clsx(
                                'inline-flex items-center gap-1 min-h-11 min-w-11 px-2 rounded-md text-xs font-medium transition-colors',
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
                        className="hidden sm:inline-flex items-center gap-1 px-2 min-h-11 rounded-lg bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] text-2xs font-medium text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] hover:border-[var(--atelier-accent)] transition-colors shrink-0"
                    >
                        <BookMarked size={12} className="text-[var(--atelier-accent)]" />
                        {chapterCount > 0 && <span className="hidden sm:inline">{chapterCount}</span>}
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
                                    onClick={() => { setMenuOpen(false); onDirector('lore'); setTimelineVisible(true); }}
                                    className="w-full px-3 py-2 text-left flex items-center gap-2 text-gray-200 hover:bg-white/5"
                                >
                                    <GitBranch size={13} /> Branch timeline
                                </button>
                                {directorOpen && canToggleStageCard && onTogglePortrait && (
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
                                ) : null}
                                {(directorOpen || !activeChat?.timeline_id) && (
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
                {activeChatId && !bookViewOpen && <button type="button"
                    onClick={() => onDirector?.('world')} className="hidden sm:inline-flex min-h-11 items-center gap-1 rounded-lg px-2 text-xs hover:bg-white/10">
                    <PanelRightOpen size={14} />Director
                </button>}
                {activeChatId && <button type="button" aria-label="Scenes gallery" title="Scenes gallery" onClick={() => setShowScenesModal?.(true)}
                    className="min-h-11 min-w-11 inline-flex items-center justify-center"><Tv size={16} /></button>}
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
        {scene && !bookViewOpen && <div className="max-w-5xl mx-auto px-3 sm:px-5 pb-1 text-xs">
            <div className="flex flex-wrap gap-x-3 items-center">
                <div className="min-w-0 flex-1 basis-56">
                    <span className="text-[var(--atelier-accent)] font-semibold">{scene.persona?.name || 'Traveler'}</span>
                    <span> · {[scene.location?.name, scene.location?.sub_location].filter(Boolean).join(' / ') || 'Place needs linking'}</span>
                    {clock && <span className="block text-[var(--atelier-text-muted)] mt-1">{formatWorldClock(scene.calendar, clock.day, clock.tick, clock.time_of_day)}</span>}
                </div>
                {present.length > 0 && <div className="flex items-center flex-wrap gap-x-2"><span className="text-[var(--atelier-text-muted)]">With you</span>
                    {present.map(person => <button key={person.id} className="min-h-11 hover:underline" aria-pressed={targetCharacterId === person.id}
                        onClick={() => setTargetCharacterId?.(targetCharacterId === person.id ? '' : person.id)}>{person.name}</button>)}
                </div>}
                <div className="flex items-center gap-1 ml-auto">
                    <button className="min-h-11 min-w-11 px-2 rounded-lg hover:bg-white/10" onClick={() => onOpenLedger('journal')}>Journal</button>
                    <button className="min-h-11 min-w-11 px-2 rounded-lg hover:bg-white/10" onClick={() => onOpenLedger('map')}>Map</button>
                    {directorOpen && <WorldStagePill worldId={scene.world_id} worlds={worlds} timelineId={scene.timeline_id}
                        locationId={scene.location?.id} ownerKind="chat" ownerId={activeChatId} onMentionCharacter={onMentionCharacter}
                        scene={scene} view="director" onOwnerChange={onOwnerChange} onOpenMap={() => onOpenLedger('map')} />}
                </div>
            </div>
            {scene.recap && <p className="truncate py-1 text-[var(--atelier-text-muted)]">{scene.recap}</p>}
            {scene.approximate && <p className="text-amber-200">Approximate scene</p>}
            {scene.needs_link && <button className="min-h-11 text-amber-200" onClick={() => onDirector('world')}>Place needs linking · Link place</button>}
            {scene.rewound && <div className="flex items-center flex-wrap gap-x-4 text-amber-100">
                <span>Rewound · Your original future is safe.</span>
                <button className="min-h-11 underline" disabled={fork.isPending || rewind.isPending} onClick={() => handlePath(false)}>Continue on a new path</button>
                <button className="min-h-11 underline" disabled={fork.isPending || rewind.isPending} onClick={() => handlePath(true)}>Return to original future</button>
                {problem && <span role="alert">{problem}</span>}
            </div>}
        </div>}
    </header>;
}
