import React, { useCallback, useEffect, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import toast from 'react-hot-toast';
import { AnimatePresence, motion } from 'framer-motion';
import clsx from 'clsx';
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { MessageSquare, Activity, Settings, ImageIcon, X, GitBranch, Volume2 } from 'lucide-react';
import { settingsApi, TTS_ENABLE_PAYLOAD } from '../api/settingsApi';
import useSettingsStore, { useUpdateSettings } from '../store/settingsStore';
import SceneGallery from '../components/SceneGallery';
import BottomTabBar from '../components/BottomTabBar';
import NewChatModal from '../components/chat/NewChatModal';
import GreetingPickerModal from '../components/chat/GreetingPickerModal';
import CharacterDetailsModal from '../components/chat/CharacterDetailsModal';
import { CharacterModal } from './Characters';
import { LorebookModal } from '../components/story/LorebookModal';
import { LocationModal } from '../components/story/LocationModal';
import ChatSidebar from '../components/chat/ChatSidebar';
import ChatWorkspaceHeader from '../components/chat/ChatWorkspaceHeader';
import ChatInputContainer from '../components/chat/ChatInputContainer';
import ChatContextPanel from '../components/chat/ChatContextPanel';
import TimelineSpine from '../components/chat/TimelineSpine';
import MessageTimeline from '../components/chat/MessageTimeline';
import CharacterAffinityHUD from '../components/chat/CharacterAffinityHUD';
import EmptyState from '../components/EmptyState';
import StageModeView from '../components/chat/StageModeView';
import { ChatWorkspaceProvider, useChatWorkspace } from '../contexts/ChatWorkspaceContext';
import { useLocations } from '../hooks/useLocations';
import ModalOverlay from '../components/common/ModalOverlay';

export default function ChatWorkspace() {
    return (
        <ChatWorkspaceProvider>
            <ChatWorkspaceLayout />
        </ChatWorkspaceProvider>
    );
}

function ChatWorkspaceLayout() {
    const context = useChatWorkspace();
    const [searchParams, setSearchParams] = useSearchParams();
    const location = useLocation();
    const navigate = useNavigate();
    // Only for the new-chat wizard's Location picker, like the world list it
    // already takes as a prop. Deliberately not in the ~210-dependency context
    // memo: nothing in the open chat reads it.
    const { data: locations = [] } = useLocations();
    const { updateSetting } = useUpdateSettings();
    const ttsEnabled = useSettingsStore((s) => s.settings?.ai?.ttsEnabled);
    const [ttsBannerDismissed, setTtsBannerDismissed] = useState(false);
    const [isStageMode, setIsStageMode] = useState(false);

    const queryClient = useQueryClient();
    const enableTtsMutation = useMutation({
        mutationFn: () => settingsApi.update(TTS_ENABLE_PAYLOAD),
        // Every other `settingsApi.update` caller invalidates `settings_config`.
        // This one only wrote the Zustand mirror, so the Settings page kept the
        // pre-change value of `ai.ttsEnabled` until it was refetched.
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['settings_config'] });
        },
        onError: () => {
            // Revert the optimistic mirror: leaving it set hid the banner
            // and showed TTS as on while the backend never enabled it
            // (and the banner mysteriously returned on reload).
            updateSetting('ai', 'ttsEnabled', false);
            toast.error('Could not enable voice narration — the setting was not saved. Please try again.');
        }
    });

    const handleEnableTts = () => {
        updateSetting('ai', 'ttsEnabled', true);
        enableTtsMutation.mutate();
    };
    const {
        mobileTab = 'chat', setMobileTab = () => {},
        activeChatId = null, messages = [], setMessageSearch = () => {},
        setTimelineVisible = () => {}, listContainerRef = { current: null },
        showNewChatModal = false, characters = [], lorebooks = [], worlds = [], personas: personasCtx = [], confirmCreateChat = () => {}, setShowNewChatModal = () => {},
        newChatPreseed = null, setNewChatPreseed = () => {}, closeNewChatWizard = () => setShowNewChatModal(false),
        showCharacterDetails = false, linkedCharacter = null, setShowCharacterDetails = () => {},
        editingCharacter = null, setEditingCharacter = () => {}, handleSaveCharacter = () => {},
        editingLorebook = null, showLorebookModal = false, closeLorebookModal = () => {},
        editingLocation = null, showLocationModal = false, closeLocationModal = () => {},
        greetingModal = null, setGreetingModal = () => {}, hasCreatedChatRef = { current: false },
        showScenesModal = false, setShowScenesModal = () => {}, sceneTab = 'chat', setSceneTab = () => {}, chatImages = [],
        chatCollection = null, handleSaveImageToCollection = () => {}, collectionsList = [],
        avatarModalSrc = null, setAvatarModalSrc = () => {}, contextCollapsed = false,
        timelineVisible = false, selectChat = () => {},
        queryErrors = {},
    } = context || {};

    const closeScenesModal = useCallback(() => setShowScenesModal(false), [setShowScenesModal]);
    const closeAvatarViewer = useCallback(() => setAvatarModalSrc(null), [setAvatarModalSrc]);

    // Escape for the Scenes gallery now comes from the <ModalOverlay> it is
    // built on, which registers through the same topmost-wins registry as every
    // other dialog. The hand-rolled `useEscapeKey` that used to sit here was a
    // second owner for one dialog; `KeyboardShortcutsModal`'s advertised
    // "Esc → Close modals" is unchanged.

    useEffect(() => {
        if (searchParams.get('new') === '1') {
            setShowNewChatModal(true);
            setSearchParams({}, { replace: true });
        }
    }, [searchParams, activeChatId, setShowNewChatModal, setSearchParams]);
    // Worlds page "New Chat" lands here with {newChat: true, worldId}: open
    // the wizard preseeded to that world instead of dropping the intent.
    useEffect(() => {
        if (location.state?.newChat) {
            setNewChatPreseed({ characterId: null, worldId: location.state.worldId || null });
            setShowNewChatModal(true);
            navigate(location.pathname, { replace: true, state: null });
        }
    }, [location.state, location.pathname, navigate, setNewChatPreseed, setShowNewChatModal]);

    useEffect(() => {
        const onKeyDown = (e) => {
            if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'n') {
                const target = e.target;
                const typing =
                    target instanceof HTMLElement &&
                    (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable);
                if (typing) return;
                e.preventDefault();
                setShowNewChatModal(true);
            }
        };
        window.addEventListener('keydown', onKeyDown);
        return () => window.removeEventListener('keydown', onKeyDown);
    }, [setShowNewChatModal]);

    return (
        <motion.div 
            className="h-full flex flex-col bg-[#0B0E14] overflow-hidden font-sans"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
        >
            <div className="flex flex-1 flex-row min-h-0 overflow-hidden">
                <ChatSidebar {...context} />
                
                <div className={clsx("flex-col min-w-0 bg-[#0B0E14] relative flex-1 lg:flex-auto", mobileTab === 'chat' ? "flex" : "hidden lg:flex")}>
                    <ChatWorkspaceHeader
                        {...context}
                        onSearchChange={(q) => setMessageSearch(q)}
                        isStageMode={isStageMode}
                        onToggleStageMode={() => setIsStageMode(v => !v)}
                    />

                    {activeChatId && <CharacterAffinityHUD />}

                    <AnimatePresence>
                        {!ttsEnabled && !ttsBannerDismissed && (
                            <motion.div
                                initial={{ opacity: 0, height: 0 }}
                                animate={{ opacity: 1, height: 'auto' }}
                                exit={{ opacity: 0, height: 0 }}
                                className="px-3 sm:px-4 lg:px-6 pt-3"
                            >
                                <div className="flex items-center gap-3 rounded-xl border border-purple-500/30 bg-purple-500/10 px-4 py-2.5">
                                    <Volume2 size={16} className="text-purple-300 shrink-0" />
                                    <span className="flex-1 text-sm text-purple-100">
                                        Enable voice narration to hear character replies read aloud.
                                    </span>
                                    <button
                                        onClick={handleEnableTts}
                                        className="px-3 py-1.5 text-xs font-medium rounded-lg bg-purple-500/30 text-purple-100 hover:bg-purple-500/40 transition-colors"
                                    >
                                        Enable voice
                                    </button>
                                    <button
                                        onClick={() => setTtsBannerDismissed(true)}
                                        aria-label="Dismiss voice narration banner"
                                        className="p-1.5 text-purple-200/70 hover:text-white rounded-lg hover:bg-white/10 transition-colors"
                                    >
                                        <X size={14} />
                                    </button>
                                </div>
                            </motion.div>
                        )}
                    </AnimatePresence>

                    <div className="flex-1 overflow-y-auto p-3 sm:p-4 lg:p-6 custom-scrollbar" ref={listContainerRef}>
                        {!activeChatId && messages.length === 0 ? (
                            <div className="h-full flex flex-col items-center justify-center px-4">
                                <EmptyState
                                    type="roleplay"
                                    icon={MessageSquare}
                                    title="Welcome to Roleplay"
                                    description="Select a chat or create a new one to begin your roleplay."
                                    primaryLabel="New chat"
                                    primaryAction={() => setShowNewChatModal(true)}
                                    secondaryLabel="Browse scenarios"
                                    secondaryAction={() => navigate('/scenarios')}
                                />
                                {characters.length > 0 && (
                                    <div className="mt-2 flex flex-wrap justify-center gap-2">
                                        {characters.slice(0, 3).map((c) => (
                                            <button
                                                key={c.id}
                                                type="button"
                                                onClick={() => setShowNewChatModal(true)}
                                                className="rounded-full border border-white/10 bg-white/5 px-3 py-1.5 text-xs text-gray-300 hover:bg-white/10 hover:text-white transition-colors"
                                            >
                                                {c.name}
                                            </button>
                                        ))}
                                    </div>
                                )}
                            </div>
                        ) : (
                            <MessageTimeline />
                        )}
                    </div>
                    
                    <ChatInputContainer {...context} />
                </div>
                
                <div className={clsx(
                    "flex-col shrink-0 border-l border-white/5 bg-gray-900 lg:bg-gray-900/70 flex-1 lg:flex-none overflow-hidden min-w-0",
                    "w-full",
                    contextCollapsed ? "lg:w-0 lg:border-l-0" : "lg:w-88 xl:w-96",
                    mobileTab === 'context' ? "flex" : "hidden lg:flex"
                )}>
                    <div className="h-12 lg:h-16 border-b border-white/5 flex items-center justify-between px-4 shrink-0 bg-gray-900/60 backdrop-blur-md">
                        <h3 className="font-semibold text-gray-200 flex items-center gap-2 text-sm">
                            <Settings size={14} className="text-gray-400" />
                            Context & Settings
                        </h3>
                        <button
                            onClick={() => setMobileTab('chat')}
                            aria-label="Close context panel"
                            className="lg:hidden p-2 -mr-2 text-gray-400 hover:text-white rounded-xl hover:bg-white/10"
                        >
                            <X size={18} />
                        </button>
                    </div>
                    <div className="flex-1 overflow-y-auto custom-scrollbar relative bg-gray-900/40">
                        {activeChatId ? (
                            <ChatContextPanel activeChatId={activeChatId} />
                        ) : (
                            <div className="p-6 text-center text-sm text-gray-500">
                                Select a chat to view context
                            </div>
                        )}
                    </div>
                </div>
            </div>

            {/* === TIMELINE PANEL (Overlay on desktop) === */}
            <AnimatePresence>
                {timelineVisible && (
                    <motion.div
                        initial={{ x: 360, opacity: 0 }}
                        animate={{ x: 0, opacity: 1 }}
                        exit={{ x: 360, opacity: 0 }}
                        transition={{ duration: 0.3, ease: 'easeInOut' }}
                        className="fixed lg:absolute inset-y-0 right-0 z-40 w-80 bg-gray-900 border-l border-white/10 overflow-hidden flex flex-col"
                    >
                        <div className="h-14 border-b border-white/5 flex items-center justify-between px-4 shrink-0 bg-gray-900/60 backdrop-blur-md">
                            <h3 className="font-semibold text-gray-200 flex items-center gap-2 text-sm">
                                <GitBranch size={14} className="text-gray-400" />
                                Timeline
                            </h3>
                            <button
                                onClick={() => setTimelineVisible(false)}
                                className="p-2 text-gray-400 hover:text-white rounded-xl hover:bg-white/5 transition-colors"
                                title="Close timeline"
                            >
                                <X size={16} />
                            </button>
                        </div>
                        <div className="flex-1 overflow-y-auto p-4 custom-scrollbar">
                            {activeChatId && (
                                <TimelineSpine
                                    kind="chat"
                                    ownerId={activeChatId}
                                    onForkCreated={(data) => {
                                        if (data?.chat_id) {
                                            selectChat(data.chat_id, data.branch_id);
                                            setTimelineVisible(false);
                                        }
                                    }}
                                />
                            )}
                        </div>
                    </motion.div>
                )}
            </AnimatePresence>

            <AnimatePresence>
                {showNewChatModal && (
                    <NewChatModal
                        characters={characters}
                        lorebooks={lorebooks}
                        locations={locations}
                        worlds={worlds}
                        personas={personasCtx}
                        lorebooksError={queryErrors.lorebooks?.error}
                        onRetryLorebooks={queryErrors.lorebooks?.refetch}
                        onCreate={confirmCreateChat}
                        onClose={closeNewChatWizard}
                        initialWorldId={newChatPreseed?.worldId || null}
                        initialCharacterId={newChatPreseed?.characterId || null}
                    />
                )}
                {showCharacterDetails && (
                    <CharacterDetailsModal
                        character={linkedCharacter}
                        onClose={() => setShowCharacterDetails(false)}
                    />
                )}
                {/* The three editors the context panel's `+` and the shared
                    entity inspector's pencils open. Mounted here, in the same
                    place and the same way `StorySandbox` mounts its own, so the
                    chat and story surfaces cannot drift apart again. */}
                <LorebookModal
                    isOpen={showLorebookModal}
                    onClose={closeLorebookModal}
                    lorebook={editingLorebook}
                />
                <LocationModal
                    isOpen={showLocationModal}
                    onClose={closeLocationModal}
                    location={editingLocation}
                />
                {/* Must live outside the AnimatePresence block above: it is
                    opened from the context panel, which renders on a different
                    branch of the tree. */}
                {editingCharacter && (
                    <CharacterModal
                        isOpen
                        onClose={() => setEditingCharacter(null)}
                        character={editingCharacter}
                        onSave={handleSaveCharacter}
                    />
                )}
                {greetingModal && (
                    <GreetingPickerModal
                        character={greetingModal.character}
                        onSelect={greetingModal.onCreate}
                        onClose={() => { setGreetingModal(null); if(hasCreatedChatRef) hasCreatedChatRef.current = false; }}
                    />
                )}
            </AnimatePresence>

            {showScenesModal && (
                /* Was a bare `fixed inset-0` div with no `onClick` on the
                   backdrop, so the only ways out were its own close button and
                   Escape — unlike every other dialog in the app. `<ModalOverlay>`
                   brings the backdrop click and the Escape registry with it.
                   `z-[60]` is kept: the scenes dialog has to sit above the chat
                   column's own overlays and below the avatar viewer's `z-[100]`. */
                <ModalOverlay onClose={closeScenesModal} className="z-[60] bg-black/80 backdrop-blur-sm">
                    <motion.div
                        initial={{ scale: 0.95, opacity: 0 }}
                        animate={{ scale: 1, opacity: 1 }}
                        exit={{ scale: 0.95, opacity: 0 }}
                        className="w-full max-w-5xl bg-gray-900 border border-white/10 rounded-3xl shadow-2xl flex flex-col h-[85vh]"
                    >
                        <div className="flex items-center justify-between px-6 py-4 border-b border-white/5 shrink-0">
                            <h3 className="font-bold text-gray-100 flex items-center gap-2">
                                <ImageIcon size={16} className="text-purple-400" />
                                {linkedCharacter?.name || 'Character'} Scenes
                            </h3>
                            <button type="button" aria-label="Close scenes gallery" onClick={() => setShowScenesModal(false)} className="p-2 text-gray-500 hover:text-white rounded-xl hover:bg-white/5 transition-colors">
                                <X size={18} />
                            </button>
                        </div>
                        <div className="flex gap-2 px-6 pt-4 shrink-0">
                            <button
                                onClick={() => setSceneTab('chat')}
                                className={clsx('px-4 py-1.5 rounded-xl text-xs font-medium transition-colors', sceneTab === 'chat' ? 'bg-purple-500/20 text-purple-300' : 'bg-gray-800/60 text-gray-400 hover:text-gray-200')}
                            >
                                This chat ({chatImages?.length || 0})
                            </button>
                            <button
                                onClick={() => setSceneTab('collection')}
                                className={clsx('px-4 py-1.5 rounded-xl text-xs font-medium transition-colors', sceneTab === 'collection' ? 'bg-purple-500/20 text-purple-300' : 'bg-gray-800/60 text-gray-400 hover:text-gray-200')}
                            >
                                Character collection ({chatCollection?.image_count || 0})
                            </button>
                        </div>
                        <div className="flex-1 overflow-y-auto p-6 custom-scrollbar">
                            {sceneTab === 'chat' ? (
                                <SceneGallery
                                    title={`${linkedCharacter?.name || 'Character'} chat scenes`}
                                    images={chatImages?.map(img => img.path) || []}
                                    imagesError={queryErrors.chatImages?.error}
                                    onRetryImages={queryErrors.chatImages?.refetch}
                                    lightboxAction={(path) => (
                                        <select
                                            value=""
                                            onChange={(e) => {
                                                if (e.target.value) {
                                                    handleSaveImageToCollection(e.target.value, path);
                                                    e.target.value = '';
                                                }
                                            }}
                                            className="bg-gray-800 border border-white/10 rounded-lg text-xs text-gray-200 px-2 py-1.5 cursor-pointer hover:border-blue-500/40 transition-colors"
                                            title="Save to collection"
                                        >
                                            <option value="">Save to…</option>
                                            {collectionsList?.map(c => (
                                                <option key={c.id} value={c.id}>{c.name}</option>
                                            ))}
                                        </select>
                                    )}
                                />
                            ) : (
                                <SceneGallery
                                    title={`${linkedCharacter?.name || 'Character'} scenes`}
                                    images={chatCollection?.images || []}
                                    imagesError={queryErrors.chatCollection?.error}
                                    onRetryImages={queryErrors.chatCollection?.refetch}
                                />
                            )}
                        </div>
                    </motion.div>
                </ModalOverlay>
            )}
            {avatarModalSrc && (
                /* Was a hand-rolled `fixed inset-0` with a backdrop click but no
                   `useEscapeKey`, so the one dismissal every dialog in this app
                   answers to did nothing here and the viewer could only be closed
                   with the mouse. `z-[100]` is deliberately kept — it is the
                   top-most layer in the chat surface, above the Scenes dialog
                   at `z-[60]`. */
                <ModalOverlay onClose={closeAvatarViewer} className="z-[100] bg-black/85 backdrop-blur-sm">
                    <div className="flex items-center justify-between w-full absolute top-0 left-0 right-0 px-4 py-3">
                        <span className="text-xs text-gray-400">{linkedCharacter?.name || 'Avatar'}</span>
                        <button className="p-2 text-gray-300 hover:text-white rounded-xl hover:bg-white/10 transition-colors" onClick={closeAvatarViewer} aria-label="Close avatar">
                            <X size={18} />
                        </button>
                    </div>
                    <div
                        role="dialog"
                        aria-modal="true"
                        aria-label={`${linkedCharacter?.name || 'Character'} avatar`}
                        className="max-h-full max-w-full"
                        onClick={(e) => e.stopPropagation()}
                    >
                        <img
                            src={avatarModalSrc}
                            alt="Avatar"
                            className="max-h-[85vh] max-w-full rounded-xl shadow-2xl object-contain"
                        />
                    </div>
                </ModalOverlay>
            )}

            <StageModeView
                isOpen={isStageMode}
                onClose={() => setIsStageMode(false)}
                messages={messages}
                activeChat={context.activeChat}
                linkedCharacter={linkedCharacter}
                characters={characters}
                chatImages={chatImages}
                activeStreams={context.activeStreams}
                onSendMessage={context.handleSendMessage}
                onGenerateTTS={context.handleGenerateTTS}
                ttsEnabled={ttsEnabled}
            />

            <BottomTabBar
                inline
                tabs={[
                    { id: 'chats', label: 'Chats', icon: MessageSquare, color: 'text-blue-400' },
                    { id: 'chat', label: 'Roleplay', icon: Activity, color: 'text-purple-400' },
                    { id: 'context', label: 'Context', icon: Settings, color: 'text-amber-400' },
                ]}
                value={mobileTab}
                onChange={setMobileTab}
                label="Chat workspace navigation"
            />
        </motion.div>
    );
}
