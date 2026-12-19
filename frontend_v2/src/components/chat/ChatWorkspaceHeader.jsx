import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
    PanelLeftOpen, PanelLeftClose, PanelRightOpen, MessageSquare, Sparkles,
    Loader2, Download, FileJson, BookOpen, GitBranch, Search,
    X, UserPlus, Tv, MoreHorizontal, Globe2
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
    worlds = [],
    onMentionCharacter,
}) {
    const [showCompanionModal, setShowCompanionModal] = useState(false);
    const [searchQuery, setSearchQuery] = useState('');
    const [searchOpen, setSearchOpen] = useState(false);
    const [menuOpen, setMenuOpen] = useState(false);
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
        <div className="h-12 lg:h-16 border-b border-white/5 flex items-center justify-between px-3 sm:px-4 shrink-0 bg-gray-900/40 backdrop-blur-md z-20 gap-2 relative">
            <div className="flex items-center gap-2 sm:gap-3 min-w-[160px] flex-1 overflow-hidden">
                <button
                    type="button"
                    onClick={() => setChatsCollapsed(c => !c)}
                    className="hidden lg:flex p-2 text-gray-400 hover:text-white rounded-xl hover:bg-white/5 transition-colors shrink-0"
                    title={chatsCollapsed ? 'Show chats panel' : 'Hide chats panel'}
                >
                    {chatsCollapsed ? <PanelLeftOpen size={18} /> : <PanelLeftClose size={18} />}
                </button>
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
                            "w-8 h-8 sm:w-9 sm:h-9 rounded-full bg-gradient-to-br from-blue-500/20 to-purple-500/20 border flex items-center justify-center shrink-0 overflow-hidden transition-all",
                            (!targetCharacterId || targetCharacterId === linkedCharacter?.id)
                                ? "ring-2 ring-blue-500/80 border-blue-400 scale-105 z-10"
                                : "border-white/10 opacity-75 hover:opacity-100"
                        )}
                        title={linkedCharacter ? `${linkedCharacter.name} (Primary Character — Click to target)` : 'Primary Character'}
                    >
                        {linkedCharacter?.avatar_path && !failedAvatars[linkedCharacter.id]
                            ? <img src={getAvatarUrl(linkedCharacter.id)} alt="" onError={() => markAvatarFailed(linkedCharacter.id)} className="w-full h-full object-cover" />
                            : <span className="text-xs font-bold text-cyan-300">{linkedCharacter?.name ? linkedCharacter.name.charAt(0).toUpperCase() : <MessageSquare className="text-blue-400" size={15} />}</span>
                        }
                    </button>

                    {/* Additional Companion Avatars */}
                    {activeChat?.additional_character_ids?.map((companionId) => {
                        const companion = characters.find(c => c.id === companionId);
                        if (!companion) return null;
                        const isTargeted = targetCharacterId === companion.id;
                        return (
                            <button
                                key={companion.id}
                                type="button"
                                onClick={() => setTargetCharacterId?.(isTargeted ? '' : companion.id)}
                                className={clsx(
                                    "w-8 h-8 sm:w-9 sm:h-9 rounded-full bg-gray-800 border flex items-center justify-center shrink-0 overflow-hidden transition-all",
                                    isTargeted
                                        ? "ring-2 ring-purple-500 border-purple-400 scale-105 z-10"
                                        : "border-white/10 opacity-75 hover:opacity-100"
                                )}
                                title={`${companion.name} (Companion — Click to target)`}
                            >
                                {companion.avatar_path && !failedAvatars[companion.id] ? (
                                    <img src={getAvatarUrl(companion.id)} alt="" onError={() => markAvatarFailed(companion.id)} className="w-full h-full object-cover" />
                                ) : (
                                    <span className="text-2xs font-bold text-gray-200">{companion.name.charAt(0).toUpperCase()}</span>
                                )}
                            </button>
                        );
                    })}

                    {/* Add Companion Button */}
                    {activeChatId && (
                        <button
                            type="button"
                            onClick={() => setShowCompanionModal(true)}
                            className="w-7 h-7 sm:w-8 sm:h-8 rounded-full border border-dashed border-white/20 hover:border-blue-400/60 bg-white/5 hover:bg-blue-500/10 text-gray-400 hover:text-blue-300 flex items-center justify-center transition-all ml-1 shrink-0"
                            title="Manage companions in party"
                        >
                            <UserPlus size={13} />
                        </button>
                    )}
                </div>
                <div className="min-w-0 flex-1">
                    <h2 className="font-semibold text-gray-100 flex items-center gap-2 text-sm sm:text-base">
                        {activeChat?.world_id && (
                            <button
                                type="button"
                                onClick={() => navigate(`/worlds/${activeChat.world_id}`)}
                                className="hidden md:inline-flex items-center gap-1 px-2 py-0.5 rounded-lg bg-emerald-500/10 hover:bg-emerald-500/20 border border-emerald-400/25 text-2xs font-medium text-emerald-200 transition-colors shrink-0"
                                title="Open World Portal"
                            >
                                <Globe2 size={11} /> World
                            </button>
                        )}
                        <span className="truncate">{activeChat?.name || 'Roleplay Session'}</span>
                        <button
                            type="button"
                            onClick={triggerAutoTitle}
                            disabled={isGeneratingTitle}
                            className="text-xs bg-blue-500/10 text-blue-400 px-2 min-h-[24px] rounded hover:bg-blue-500/20 transition-colors inline-flex items-center gap-1 disabled:opacity-50 shrink-0"
                        >
                            {isGeneratingTitle ? <Loader2 size={10} className="animate-spin" /> : <Sparkles size={10} />}
                            <span className="hidden sm:inline">Title</span>
                        </button>
                    </h2>
                    <p className="text-xs text-gray-500 truncate">
                        {linkedCharacter ? `${linkedCharacter.name}` : (activeChatId ? 'No character' : 'Select a chat')}
                        {activeChat?.persona_name && ` · as ${activeChat.persona_name}`}
                    </p>
                    {activeChat?.story_id && (
                        <button
                            type="button"
                            onClick={() => navigate(`/story/${activeChat.story_id}`)}
                            className="text-xs text-indigo-300/90 hover:text-indigo-200 inline-flex items-center gap-1 mt-0.5 transition-colors"
                            title="This chat was started from that story — open it"
                        >
                            <BookOpen size={11} />
                            <span className="truncate max-w-[220px]">from story</span>
                        </button>
                    )}
                </div>
            </div>
            
            <div className="flex items-center gap-1.5 shrink-0">
                {searchOpen && (
                    <div className="relative hidden md:block">
                        <input
                            type="text"
                            value={searchQuery}
                            onChange={handleSearchInput}
                            aria-label="Search messages" placeholder="Search messages..."
                            className="w-36 xl:w-52 px-3 py-1.5 pl-8 bg-gray-800/80 border border-white/10 rounded-lg text-xs text-gray-200 placeholder-gray-500 focus:outline-none focus:border-blue-500/50"
                            autoFocus
                        />
                        <Search size={13} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-gray-500" />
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
                        className="hidden md:inline-flex"
                    />
                )}
                <button
                    type="button"
                    onClick={handleSearchToggle}
                    className={clsx(
                        "hidden md:flex p-1.5 rounded-xl transition-colors shrink-0",
                        searchOpen ? "text-blue-400 bg-blue-500/10" : "text-gray-400 hover:text-white hover:bg-white/5"
                    )}
                    title={searchOpen ? 'Close search' : 'Search messages'}
                >
                    {searchOpen ? <X size={16} /> : <Search size={16} />}
                </button>
                {onToggleStageMode && (
                    <button
                        type="button"
                        onClick={onToggleStageMode}
                        className={clsx(
                            "p-1.5 rounded-xl transition-colors shrink-0 hidden sm:flex",
                            isStageMode ? "text-purple-300 bg-purple-500/20 border border-purple-500/30" : "text-gray-400 hover:text-white hover:bg-white/5"
                        )}
                        title={isStageMode ? "Exit Stage Mode" : "Enter Visual Novel Stage Mode"}
                    >
                        <Tv size={16} />
                    </button>
                )}
                <button
                    type="button"
                    onClick={handleExportToStory}
                    disabled={!activeChatId || !messages.length || exportToStoryMutation?.isPending}
                    className="hidden lg:flex p-1.5 text-indigo-400 hover:text-indigo-200 rounded-xl hover:bg-indigo-500/10 transition-colors disabled:opacity-30 disabled:cursor-not-allowed shrink-0"
                    title="Export chat to Story Sandbox"
                >
                    {exportToStoryMutation?.isPending ? <Loader2 size={16} className="animate-spin" /> : <BookOpen size={16} />}
                </button>
                <button
                    type="button"
                    onClick={() => setTimelineVisible(true)}
                    className="hidden lg:flex p-1.5 text-gray-400 hover:text-white rounded-xl hover:bg-white/5 transition-colors shrink-0"
                    title="Show Branch Timeline"
                >
                    <GitBranch size={16} />
                </button>
                {/* Overflow menu for exports & Story mode handoff to keep the header clean */}
                <div className="relative hidden lg:block">
                    <button
                        type="button"
                        onClick={() => setMenuOpen((v) => !v)}
                        aria-label="More chat actions"
                        aria-expanded={menuOpen}
                        className="p-1.5 text-gray-400 hover:text-white rounded-xl hover:bg-white/5 transition-colors shrink-0"
                        title="Export & Story options"
                    >
                        <MoreHorizontal size={16} />
                    </button>
                    {menuOpen && (
                        <>
                            <div className="fixed inset-0 z-30" onClick={() => setMenuOpen(false)} />
                            <div className="absolute right-0 mt-1.5 w-52 rounded-xl bg-gray-900 border border-white/10 shadow-2xl py-1.5 z-40 text-xs">
                                <button
                                    type="button"
                                    onClick={() => { setMenuOpen(false); handleExportToStory(); }}
                                    disabled={!activeChatId || !messages.length || exportToStoryMutation?.isPending}
                                    className="w-full px-3 py-2 text-left flex items-center gap-2 text-indigo-300 hover:bg-white/5 disabled:opacity-40"
                                >
                                    {exportToStoryMutation?.isPending ? <Loader2 size={14} className="animate-spin" /> : <BookOpen size={14} />}
                                    Continue in Story Mode
                                </button>
                                <button
                                    type="button"
                                    onClick={() => { setMenuOpen(false); handleExportChat(); }}
                                    disabled={!activeChatId || !messages.length}
                                    className="w-full px-3 py-2 text-left flex items-center gap-2 text-gray-300 hover:bg-white/5 disabled:opacity-40"
                                >
                                    <Download size={14} /> Export Markdown
                                </button>
                                <button
                                    type="button"
                                    onClick={() => { setMenuOpen(false); handleExportChatJsonl(); }}
                                    disabled={!activeChatId || !messages.length}
                                    className="w-full px-3 py-2 text-left flex items-center gap-2 text-gray-300 hover:bg-white/5 disabled:opacity-40"
                                >
                                    <FileJson size={14} /> Export JSONL (ST)
                                </button>
                            </div>
                        </>
                    )}
                </div>
                {contextCollapsed && (
                    <button
                        type="button"
                        onClick={() => setContextCollapsed(false)}
                        className="hidden lg:inline-flex items-center gap-1.5 px-2.5 py-1.5 text-2xs font-semibold text-cyan-200 bg-cyan-500/10 hover:bg-cyan-500/20 border border-cyan-500/25 rounded-xl transition-colors shrink-0"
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
