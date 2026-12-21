import React, { useRef, useState } from 'react';
import { Plus, MessageSquare, BookOpen, ChevronDown, Edit3, Trash2, Loader2, Upload } from 'lucide-react';
import clsx from 'clsx';
import { getAvatarUrl } from '../../hooks/useWorldVault';
import { QueryErrorState } from '../common/QueryState';

export default function ChatSidebar({
    chatsCollapsed,
    mobileTab,
    handleCreateChat,
    chatSearchQuery,
    setChatSearchQuery,
    setChatOffset,
    isChatsLoading,
    isChatsError,
    chatsError,
    refetchChats,
    chats,
    activeChatList,
    renamingChatId,
    renameValue,
    setRenameValue,
    finishRename,
    selectChat,
    setMobileTab,
    activeChatId,
    characters,
    startRename,
    handleDeleteChat,
    handleImportChatFile,
    isImportingChat,
    hasMoreChats,
    CHAT_PAGE_SIZE,
    setRenamingChatId,
    sidebarWidth = 288,
    onSidebarWidthChange,
    legacyStories = [],
    onOpenLegacyStory,
}) {
    const importInputRef = useRef(null);
    const [legacyOpen, setLegacyOpen] = useState(false);

    const handleResizeMouseDown = (e) => {
        if (!onSidebarWidthChange) return;
        e.preventDefault();
        const startX = e.clientX;
        const startW = sidebarWidth;
        const onMove = (ev) => {
            const next = Math.max(220, Math.min(440, startW + (ev.clientX - startX)));
            onSidebarWidthChange(next);
        };
        const onUp = () => {
            window.removeEventListener('mousemove', onMove);
            window.removeEventListener('mouseup', onUp);
        };
        window.addEventListener('mousemove', onMove);
        window.addEventListener('mouseup', onUp);
    };

    const onImportFilePicked = (e) => {
        const file = e.target.files?.[0];
        e.target.value = '';
        if (file && handleImportChatFile) handleImportChatFile(file);
    };
    return (
        <div
            style={!chatsCollapsed && onSidebarWidthChange ? { '--chats-w': `${sidebarWidth}px` } : undefined}
            className={clsx(
                "relative flex-col shrink-0 border-b lg:border-r border-white/5 bg-gray-900 flex-1 lg:flex-none overflow-hidden min-w-0",
                "w-full",
                chatsCollapsed
                    ? "lg:w-0 lg:border-r-0"
                    : onSidebarWidthChange
                        ? "lg:w-[var(--chats-w)]"
                        : "lg:w-72",
                mobileTab === 'chats' ? "flex" : "hidden lg:flex"
            )}
        >
            {!chatsCollapsed && onSidebarWidthChange && (
                <div
                    role="separator"
                    aria-orientation="vertical"
                    aria-label="Resize Chats sidebar"
                    title="Drag to resize Chats sidebar"
                    onMouseDown={handleResizeMouseDown}
                    className="hidden lg:block absolute right-0 top-0 bottom-0 w-1.5 cursor-col-resize z-20 hover:bg-cyan-400/40 active:bg-cyan-400/70 transition-colors"
                />
            )}
            <div className="h-12 lg:h-16 flex items-center justify-between px-4 border-b border-[var(--atelier-border)] shrink-0">
                <h3 className="font-semibold text-[var(--atelier-text)] tracking-wide">Chronicles</h3>
                <div className="flex items-center gap-1">
                    <input
                        ref={importInputRef}
                        type="file"
                        accept=".jsonl,.json,application/x-ndjson,application/json"
                        className="hidden"
                        onChange={onImportFilePicked}
                    />
                    <button
                        onClick={() => importInputRef.current?.click()}
                        disabled={isImportingChat}
                        className="p-1.5 text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_8%,transparent)] rounded-lg transition-colors disabled:opacity-40"
                        title="Import Chronicle (SillyTavern JSONL or app JSON)"
                        aria-label="Import Chronicle"
                    >
                        {isImportingChat ? <Loader2 size={18} className="animate-spin" /> : <Upload size={18} />}
                    </button>
                    <button
                        onClick={() => handleCreateChat()}
                        className="p-1.5 text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_8%,transparent)] rounded-lg transition-colors"
                        title="New Chronicle"
                        aria-label="New Chronicle"
                    >
                        <Plus size={18} />
                    </button>
                </div>
            </div>

            <div className="px-3 py-2 border-b border-[var(--atelier-border)] shrink-0">
                <input
                    type="text"
                    value={chatSearchQuery}
                    onChange={(e) => { setChatSearchQuery(e.target.value); setChatOffset(0); }}
                    aria-label="Search chronicles" placeholder="Search chronicles..."
                    className="w-full bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] rounded-lg px-3 py-1.5 text-xs text-[var(--atelier-text)] placeholder-[var(--atelier-text-muted)] focus:outline-none focus:border-[var(--atelier-accent)]"
                />
            </div>

            <div className="flex-1 overflow-y-auto p-2 space-y-1 custom-scrollbar">
                {isChatsLoading ? (
                    <div className="flex justify-center p-4"><Loader2 className="animate-spin text-gray-500" size={20} /></div>
                ) : isChatsError ? (
                    // `useChats()` destructured `data` with a `= []` default and
                    // no `isError`, so a failed fetch rendered "No chats yet —
                    // Click + to create one" beside a **+** button. The user's
                    // own history was one click away from being duplicated.
                    <div className="p-2">
                        <QueryErrorState noun="chats" error={chatsError} onRetry={refetchChats} />
                    </div>
                ) : chats?.length === 0 ? (
                    <div className="text-center py-8 text-gray-600 text-sm px-4">
                        <MessageSquare size={28} className="mx-auto mb-2 opacity-40" />
                        <p>No chats yet</p>
                        <p className="text-xs mt-1">Click + to create one</p>
                    </div>
                 ) : activeChatList?.map(chat => (
                    <div key={chat.id} className="relative group">
                        {renamingChatId === chat.id ? (
                            <div className="flex items-center gap-1 px-1">
                                <input
                                    autoFocus
                                    value={renameValue}
                                    onChange={e => setRenameValue(e.target.value)}
                                    onKeyDown={e => { if (e.key === 'Enter') finishRename(); if (e.key === 'Escape') setRenamingChatId(null); }}
                                    onBlur={finishRename}
                                    aria-label="Chat name"
                                    placeholder="Chat name"
                                    className="flex-1 bg-gray-800 border border-blue-500/50 rounded px-2 py-1 text-sm text-gray-200 focus:outline-none"
                                />
                            </div>
                        ) : (
                            <div
                                role="button"
                                tabIndex={0}
                                onClick={() => { selectChat(chat.id); setMobileTab('chat'); }}
                                onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); selectChat(chat.id); setMobileTab('chat'); } }}
                                className={clsx(
                                    "w-full text-left px-3 py-2.5 rounded-xl text-sm transition-all flex items-center gap-2.5 cursor-pointer",
                                    activeChatId === chat.id
                                        ? "bg-blue-500/20 text-blue-300 border border-blue-500/20"
                                        : "text-gray-400 hover:bg-white/5 border border-transparent"
                                )}
                            >
                                {(() => {
                                    const c = characters.find(ch => ch.id === chat.character_id);
                                    return (
                                        <div className="w-6 h-6 rounded-full bg-gray-700/60 flex items-center justify-center shrink-0 overflow-hidden border border-white/5">
                                            {c?.avatar_path
                                                ? <img src={getAvatarUrl(c.id)} alt="" className="w-full h-full object-cover" />
                                                : <MessageSquare size={10} className="text-gray-500" />
                                            }
                                        </div>
                                    );
                                })()}
                                <span className="truncate flex-1">{chat.name || 'Unnamed Chronicle'}</span>
                                {chat.play_mode === 'narrative' && (
                                    <BookOpen
                                        size={11}
                                        className="shrink-0 text-[var(--atelier-accent)] opacity-75"
                                        title="Prose mode"
                                        aria-hidden="true"
                                    />
                                )}
                                <div className="flex items-center gap-0.5 opacity-0 group-hover:opacity-100 transition-opacity shrink-0">
                                    <button onClick={e => { e.stopPropagation(); startRename(chat); }} aria-label="Rename chat" className="p-1 min-w-6 min-h-6 inline-flex items-center justify-center hover:text-white text-gray-500 rounded"><Edit3 size={11} /></button>
                                    <button onClick={e => { e.stopPropagation(); handleDeleteChat(chat); }} aria-label="Delete chat" className="p-1 min-w-6 min-h-6 inline-flex items-center justify-center hover:text-red-400 text-gray-500 rounded"><Trash2 size={11} /></button>
                                </div>
                            </div>
                        )}
                    </div>
                ))}
                {hasMoreChats && (
                    <button
                        onClick={() => setChatOffset(o => o + CHAT_PAGE_SIZE)}
                        className="w-full py-2 text-xs text-gray-500 hover:text-blue-300 hover:bg-white/5 rounded-lg transition-colors"
                    >
                        Load more chronicles
                    </button>
                )}
            </div>

            {Array.isArray(legacyStories) && legacyStories.length > 0 && (
                <div className="border-t border-[var(--atelier-border)] bg-[var(--atelier-sunken)] shrink-0">
                    <button
                        type="button"
                        onClick={() => setLegacyOpen((v) => !v)}
                        aria-expanded={legacyOpen}
                        data-testid="sidebar-legacy-stories-toggle"
                        className="w-full px-3.5 py-2.5 flex items-center justify-between text-2xs font-semibold uppercase tracking-[0.12em] text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] transition-colors cursor-pointer"
                    >
                        <span className="inline-flex items-center gap-1.5">
                            <BookOpen size={11} aria-hidden="true" />
                            Legacy Stories ({legacyStories.length})
                        </span>
                        <ChevronDown
                            size={12}
                            className={clsx('transition-transform', legacyOpen && 'rotate-180')}
                            aria-hidden="true"
                        />
                    </button>
                    {legacyOpen && (
                        <div className="max-h-48 overflow-y-auto px-2 pb-2 space-y-0.5 custom-scrollbar">
                            {legacyStories.map((st) => (
                                <button
                                    key={st.id}
                                    type="button"
                                    onClick={() => onOpenLegacyStory?.(st.id)}
                                    className="w-full text-left px-2.5 py-1.5 rounded-lg text-xs text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_6%,transparent)] flex items-center gap-2 transition-colors cursor-pointer"
                                    title="Open legacy story (upgradeable to Unified Chronicle)"
                                >
                                    <BookOpen size={11} className="shrink-0 text-[var(--atelier-warning)] opacity-80" aria-hidden="true" />
                                    <span className="truncate flex-1">{st.title || 'Untitled Story'}</span>
                                </button>
                            ))}
                        </div>
                    )}
                </div>
            )}
        </div>
    );
}
