import React, { useCallback, useEffect, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import toast from 'react-hot-toast';
import { AnimatePresence, motion } from 'framer-motion';
import clsx from 'clsx';
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { MessageSquare, Activity, Settings, ImageIcon, X, GitBranch, Volume2, CloudRain, PanelLeft, Type, Eye, EyeOff, RotateCcw, Compass, Flame, Clock } from 'lucide-react';
import { settingsApi, TTS_ENABLE_PAYLOAD } from '../api/settingsApi';
import useSettingsStore, { useUpdateSettings } from '../store/settingsStore';
import SceneGallery from '../components/SceneGallery';
import BottomTabBar from '../components/BottomTabBar';
import EnterWorldModal from '../components/chat/EnterWorldModal';
import GreetingPickerModal from '../components/chat/GreetingPickerModal';
import CharacterDetailsModal from '../components/chat/CharacterDetailsModal';
import { CharacterModal } from '../components/characters/CharacterModal';
import { LorebookModal } from '../components/story/LorebookModal';
import { LocationModal } from '../components/story/LocationModal';
import ChatSidebar from '../components/chat/ChatSidebar';
import ChatWorkspaceHeader from '../components/chat/ChatWorkspaceHeader';
import ChatInputContainer from '../components/chat/ChatInputContainer';
import ChatContextPanel from '../components/chat/ChatContextPanel';
import TimelineSpine from '../components/chat/TimelineSpine';
import MessageTimeline from '../components/chat/MessageTimeline';
import WorldLedgerDrawer from '../components/chat/WorldLedgerDrawer';
import InterfaceStageCard from '../components/chat/InterfaceStageCard';
import MacroText from '../components/common/MacroText';
import { buildMacroCtx } from '../utils/macroTokens';
import EmptyState from '../components/EmptyState';
import { QueryErrorState } from '../components/common/QueryState';
import StageModeView from '../components/chat/StageModeView';
import { ChatWorkspaceProvider, useChatWorkspace } from '../contexts/ChatWorkspaceContext';
import { useLocations } from '../hooks/useLocations';
import { useWorldTimelines } from '../hooks/useWorlds';
import ModalOverlay from '../components/common/ModalOverlay';
import InspectorShell from '../components/common/InspectorShell';
import { assetUrl } from '../utils/assetUrl';
import { getAvatarUrl } from '../hooks/useWorldVault';
import { buildQueryKey, QUERY_KEYS } from '../constants/queryKeys';
import { invalidateVaultAggregates } from '../hooks/useWorldVaultResource';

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
        showNewChatModal = false, characters = [], worlds = [], setShowNewChatModal = () => {},
        newChatPreseed = null, setNewChatPreseed = () => {}, closeNewChatWizard = () => setShowNewChatModal(false),
        showCharacterDetails = false, linkedCharacter = null, setShowCharacterDetails = () => {},
        editingCharacter = null, setEditingCharacter = () => {}, handleSaveCharacter = () => {},
        editingLorebook = null, showLorebookModal = false, closeLorebookModal = () => {},
        editingLocation = null, showLocationModal = false, closeLocationModal = () => {},
        greetingModal = null, setGreetingModal = () => {}, hasCreatedChatRef = { current: false },
        showScenesModal = false, setShowScenesModal = () => {}, sceneTab = 'chat', setSceneTab = () => {}, chatImages = [],
        chatCollection = null, handleSaveImageToCollection = () => {}, collectionsList = [],
        avatarModalSrc = null, setAvatarModalSrc = () => {}, contextCollapsed = false, setContextCollapsed = () => {},
        timelineVisible = false, selectChat = () => {}, inspectorTab = 'state', setInspectorTab = () => {},
        contextPanelTab = 'scene', setContextPanelTab = () => {}, openContextTab = () => {},
        setMessage = () => {}, textareaRef = { current: null },
        queryErrors = {},
    } = context || {};
    // The wizard's "continue a timeline" strip: lanes of the preseeded
    // world, mapped to the modal's prop shape and filtered there by the
    // selected character. Bucket lanes when no world was preseeded.
    const bucketWorldId = (worlds || []).find((w) => w?.is_shared_bucket)?.id || null;
    useWorldTimelines(newChatPreseed?.worldId || bucketWorldId);

    const handleMentionCharacter = useCallback((char) => {
        if (!char?.name) return;
        setMessage((prev) => {
            const prefix = prev ? `${prev.trimEnd()} ` : '';
            return `${prefix}@${char.name} `;
        });
        setTimeout(() => textareaRef.current?.focus(), 0);
    }, [setMessage, textareaRef]);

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

    const activeLocationObj = locations.find((l) => l.id === context?.activeChat?.location_id) || null;
    const activeWorldObj = (worlds || []).find((w) => w.id === context?.activeChat?.world_id) || null;
    const rawBackdropPath = activeLocationObj?.image_path || activeWorldObj?.cover_image_path || null;
    const activeBackdropUrl = rawBackdropPath
        ? (rawBackdropPath.startsWith('/static') ? rawBackdropPath : assetUrl(rawBackdropPath))
        : null;
    const snap = context?.activeChat?.state_snapshot || {};
    const liveClock = snap.world_clock || {};
    const livePhaseLabel = liveClock.time_of_day || context?.activeChat?.story_time || null;
    const liveWeather = snap.weather || null;
    const liveMood = snap.character_mood || null;
    const discoveredNpcs = Array.isArray(snap.discovered_npcs) ? snap.discovered_npcs : [];
    const sceneExtras = Array.isArray(snap.scene_extras) ? snap.scene_extras : [];
    const consequenceThreads = Array.isArray(snap.consequence_threads)
        ? snap.consequence_threads.filter((t) => t?.status !== 'resolved')
        : [];
    const isInterfacePrimary = ['entity', 'interface', 'object'].includes(linkedCharacter?.presence_kind);
    const [portraitFailed, setPortraitFailed] = useState(false);
    useEffect(() => { setPortraitFailed(false); }, [linkedCharacter?.id, linkedCharacter?.avatar_path]);
    const refreshRunData = useCallback(() => {
        if (activeChatId) {
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS, activeChatId) });
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.MESSAGES, activeChatId) });
        }
        if (context?.activeChat?.world_id) {
            queryClient.invalidateQueries({
                queryKey: buildQueryKey(QUERY_KEYS.WORLDS, context.activeChat.world_id, 'dashboard'),
            });
            queryClient.invalidateQueries({
                queryKey: buildQueryKey(QUERY_KEYS.WORLDS, context.activeChat.world_id, 'timelines'),
            });
        }
        queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHARACTERS) });
        invalidateVaultAggregates(queryClient);
    }, [activeChatId, context?.activeChat?.world_id, queryClient]);
    const phaseLower = String(livePhaseLabel || '').toLowerCase();
    const phaseTintClass = phaseLower.includes('night')
        ? 'from-indigo-950/80 via-[#0B0E14]/70 to-[#0B0E14]/92'
        : phaseLower.includes('dawn') || phaseLower.includes('evening') || phaseLower.includes('dusk')
            ? 'from-amber-950/65 via-[#0B0E14]/68 to-[#0B0E14]/92'
            : 'from-slate-900/65 via-[#0B0E14]/65 to-[#0B0E14]/90';

    // Resizable & customizable workspace layout (persisted in localStorage)
    const readLsNum = (key, fallback, min, max) => {
        try {
            const v = Number(localStorage.getItem(key));
            return Number.isFinite(v) && v >= min && v <= max ? v : fallback;
        } catch {
            return fallback;
        }
    };
    const readLsStr = (key, fallback, allowed) => {
        try {
            const v = localStorage.getItem(key);
            return v && allowed.includes(v) ? v : fallback;
        } catch {
            return fallback;
        }
    };
    const [portraitWidth, setPortraitWidth] = useState(() => readLsNum('tnh_chat_portrait_w', 260, 170, 440));
    const [portraitCollapsed, setPortraitCollapsed] = useState(() => {
        try { return localStorage.getItem('tnh_chat_portrait_hidden') === '1'; } catch { return false; }
    });
    const [sidebarWidth, setSidebarWidth] = useState(() => readLsNum('tnh_chat_sidebar_w', 288, 220, 440));
    const [inspectorWidth, setInspectorWidth] = useState(() => readLsNum('tnh_chat_inspector_w', 360, 280, 580));
    const [chatWidth, setChatWidth] = useState(() => readLsStr('tnh_chat_col_width', 'standard', ['compact', 'standard', 'wide']));
    const [chatFontSize, setChatFontSize] = useState(() => readLsStr('tnh_chat_font_size', 'md', ['sm', 'md', 'lg']));
    const [showDisplayPopover, setShowDisplayPopover] = useState(false);

    const updateSidebarWidth = useCallback((w) => {
        setSidebarWidth(w);
        try { localStorage.setItem('tnh_chat_sidebar_w', String(Math.round(w))); } catch { /* ignore */ }
    }, []);
    const updateInspectorWidth = useCallback((w) => {
        setInspectorWidth(w);
        try { localStorage.setItem('tnh_chat_inspector_w', String(Math.round(w))); } catch { /* ignore */ }
    }, []);
    const togglePortraitCollapsed = useCallback(() => {
        setPortraitCollapsed((prev) => {
            const next = !prev;
            try { localStorage.setItem('tnh_chat_portrait_hidden', next ? '1' : '0'); } catch { /* ignore */ }
            return next;
        });
    }, []);
    const updateChatWidth = useCallback((val) => {
        setChatWidth(val);
        try { localStorage.setItem('tnh_chat_col_width', val); } catch { /* ignore */ }
    }, []);
    const updateChatFontSize = useCallback((val) => {
        setChatFontSize(val);
        try { localStorage.setItem('tnh_chat_font_size', val); } catch { /* ignore */ }
    }, []);
    const resetWorkspaceLayout = useCallback(() => {
        setPortraitWidth(260);
        setPortraitCollapsed(false);
        setSidebarWidth(288);
        setInspectorWidth(360);
        setChatWidth('standard');
        setChatFontSize('md');
        try {
            ['tnh_chat_portrait_w', 'tnh_chat_portrait_hidden', 'tnh_chat_sidebar_w', 'tnh_chat_inspector_w', 'tnh_chat_col_width', 'tnh_chat_font_size', 'tnh_chat_composer_h'].forEach((k) => localStorage.removeItem(k));
        } catch { /* ignore */ }
    }, []);

    const handlePortraitResizeMouseDown = useCallback((e) => {
        e.preventDefault();
        const startX = e.clientX;
        const startW = portraitWidth;
        const onMove = (ev) => {
            const raw = startW + (ev.clientX - startX);
            if (raw < 110) {
                setPortraitCollapsed(true);
                try { localStorage.setItem('tnh_chat_portrait_hidden', '1'); } catch { /* ignore */ }
                return;
            }
            const next = Math.max(170, Math.min(440, raw));
            setPortraitWidth(next);
            try { localStorage.setItem('tnh_chat_portrait_w', String(Math.round(next))); } catch { /* ignore */ }
        };
        const onUp = () => {
            window.removeEventListener('mousemove', onMove);
            window.removeEventListener('mouseup', onUp);
        };
        window.addEventListener('mousemove', onMove);
        window.addEventListener('mouseup', onUp);
    }, [portraitWidth]);

    const chatColumnMaxWidthCls = chatWidth === 'compact'
        ? 'max-w-2xl'
        : chatWidth === 'wide'
            ? 'max-w-5xl'
            : 'max-w-3xl';

    return (
        <motion.div 
            className="h-full flex flex-col bg-[#0B0E14] overflow-hidden font-sans"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
        >
            <div className="flex flex-1 flex-row min-h-0 overflow-hidden">
                <ChatSidebar
                    {...context}
                    sidebarWidth={sidebarWidth}
                    onSidebarWidthChange={updateSidebarWidth}
                />
                
                <div className={clsx("flex-col min-w-0 bg-[#0B0E14] relative flex-1 lg:flex-auto overflow-hidden", mobileTab === 'chat' ? "flex" : "hidden lg:flex")}>
                    {/* Full-bleed Visual Novel Stage Backdrop (Location -> World Cover -> Ambient) */}
                    <div className="pointer-events-none absolute inset-0 z-0 overflow-hidden" aria-hidden="true">
                        {activeBackdropUrl ? (
                            <img
                                src={activeBackdropUrl}
                                alt=""
                                className="w-full h-full object-cover opacity-35 scale-105 blur-[3px] transition-all duration-700"
                            />
                        ) : (
                            <div className="w-full h-full bg-[radial-gradient(circle_at_20%_20%,rgba(34,211,238,0.16),transparent_50%),radial-gradient(circle_at_80%_75%,rgba(168,85,247,0.16),transparent_50%)]" />
                        )}
                        <div className={clsx("absolute inset-0 bg-gradient-to-b", phaseTintClass)} />
                    </div>

                    <div className="relative z-10">
                        <ChatWorkspaceHeader
                            {...context}
                            onSearchChange={(q) => setMessageSearch(q)}
                            isStageMode={isStageMode}
                            onToggleStageMode={() => setIsStageMode(v => !v)}
                            onMentionCharacter={handleMentionCharacter}
                        />
                    </div>

                    {/* Compact Stage Utility Strip (non-duplicated controls: Chats, Portrait, Weather, New NPCs, Reading Layout) */}
                    {activeChatId && (
                        <div className="relative z-20 px-4 py-1 bg-gray-950/50 backdrop-blur-md border-b border-white/10 flex items-center justify-between gap-2 text-xs">
                            <div className="flex items-center gap-2 flex-wrap min-w-0">
                                {context?.chatsCollapsed && (
                                    <button
                                        type="button"
                                        onClick={() => context?.setChatsCollapsed?.(false)}
                                        className="hidden lg:inline-flex items-center gap-1 px-2 py-0.5 rounded-lg bg-white/5 hover:bg-white/10 border border-white/10 text-gray-300 hover:text-white transition-colors"
                                        title="Open Chats drawer"
                                    >
                                        <PanelLeft size={12} /> Chats
                                    </button>
                                )}
                                {(linkedCharacter?.avatar_path || isInterfacePrimary) && (
                                    <button
                                        type="button"
                                        onClick={togglePortraitCollapsed}
                                        className="hidden lg:inline-flex items-center gap-1 px-2 py-0.5 rounded-lg bg-white/5 hover:bg-white/10 border border-white/10 text-gray-300 hover:text-white transition-colors"
                                        title={portraitCollapsed ? 'Show stage card' : 'Hide stage card'}
                                    >
                                        {portraitCollapsed ? <Eye size={12} /> : <EyeOff size={12} />}
                                        {portraitCollapsed ? 'Show Stage' : (isInterfacePrimary ? 'Console' : 'Portrait')}
                                    </button>
                                )}
                                {liveWeather && (
                                    <span className="hidden md:inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-white/5 border border-white/10 text-gray-300 truncate max-w-[200px]">
                                        <CloudRain size={11} className="text-sky-400 shrink-0" />
                                        <span className="truncate">{liveWeather}</span>
                                    </span>
                                )}
                                {consequenceThreads.length > 0 && (
                                    <button
                                        type="button"
                                        onClick={() => { setInspectorTab('ledger'); setTimelineVisible(false); setContextCollapsed(false); }}
                                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-orange-500/15 border border-orange-400/30 text-orange-200 text-2xs font-semibold hover:bg-orange-500/25 transition-colors"
                                        title="View active consequences & rumors in World Ledger"
                                    >
                                        <Flame size={11} /> {consequenceThreads.length} Thread{consequenceThreads.length === 1 ? '' : 's'}
                                    </button>
                                )}
                                {(discoveredNpcs.length + sceneExtras.length) > 0 && (
                                    <button
                                        type="button"
                                        onClick={() => { setInspectorTab('ledger'); setTimelineVisible(false); setContextCollapsed(false); }}
                                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-amber-500/20 border border-amber-400/35 text-amber-200 text-2xs font-semibold hover:bg-amber-500/30 transition-colors"
                                    >
                                        ✦ {discoveredNpcs.length + sceneExtras.length} Nearby Extra{(discoveredNpcs.length + sceneExtras.length) === 1 ? '' : 's'}
                                    </button>
                                )}
                                <button
                                    type="button"
                                    onClick={() => { setInspectorTab('ledger'); setTimelineVisible(false); setContextCollapsed(false); }}
                                    className="inline-flex items-center gap-1 px-2 py-0.5 rounded-lg bg-cyan-500/10 hover:bg-cyan-500/20 border border-cyan-400/25 text-cyan-200 text-2xs font-medium transition-colors"
                                    title="Open World Ledger & World Pulse controls"
                                >
                                    <Clock size={11} /> Ledger &amp; Pulse
                                </button>
                            </div>
                            <div className="relative shrink-0">
                                <button
                                    type="button"
                                    onClick={() => setShowDisplayPopover((v) => !v)}
                                    className={clsx(
                                        "inline-flex items-center gap-1 px-2 py-0.5 rounded-lg border text-xs transition-colors",
                                        showDisplayPopover
                                            ? "bg-cyan-500/20 border-cyan-400/40 text-cyan-200"
                                            : "bg-white/5 hover:bg-white/10 border-white/10 text-gray-300 hover:text-white"
                                    )}
                                    title="Reading width, text size & layout"
                                >
                                    <Type size={12} />
                                    <span className="hidden sm:inline">Display</span>
                                </button>
                                {showDisplayPopover && (
                                    <div className="absolute right-0 mt-1.5 w-60 rounded-xl bg-gray-900/95 backdrop-blur-xl border border-white/15 p-3 shadow-2xl space-y-3 z-50">
                                        <div>
                                            <div className="text-2xs font-semibold uppercase tracking-wider text-gray-400 mb-1.5">Reading Width</div>
                                            <div className="grid grid-cols-3 gap-1">
                                                {[['compact', 'Compact'], ['standard', 'Standard'], ['wide', 'Wide']].map(([val, lbl]) => (
                                                    <button
                                                        key={val}
                                                        type="button"
                                                        onClick={() => updateChatWidth(val)}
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
                                                        onClick={() => updateChatFontSize(val)}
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
                                        <div className="pt-1.5 border-t border-white/10 flex justify-end">
                                            <button
                                                type="button"
                                                onClick={() => { resetWorkspaceLayout(); setShowDisplayPopover(false); }}
                                                className="inline-flex items-center gap-1 text-2xs text-gray-400 hover:text-white"
                                            >
                                                <RotateCcw size={11} /> Reset layout
                                            </button>
                                        </div>
                                    </div>
                                )}
                            </div>
                        </div>
                    )}

                    {/* Clean Diegetic Status Line (replaces truncated CharacterAffinityHUD pill soup) */}
                    {activeChatId && (liveMood || snap.relationship_status || context?.activeChat?.world_role) && (
                        <div className="relative z-10 px-4 py-1.5 bg-gray-950/35 backdrop-blur-sm border-b border-white/[0.06] flex items-center gap-3 text-xs text-gray-300 overflow-x-auto custom-scrollbar">
                            {context?.activeChat?.world_role && (
                                <span className="shrink-0 text-sky-200/90 font-medium">
                                    Role: <span className="text-white">{context.activeChat.world_role}</span>
                                </span>
                            )}
                            {liveMood && (
                                <span className="shrink-0 text-cyan-200/90">
                                    {linkedCharacter?.name || 'Scene'}:{' '}
                                    <span className="text-gray-200">
                                        <MacroText
                                            text={liveMood}
                                            ctx={buildMacroCtx({
                                                char: linkedCharacter?.name || '',
                                                user: context?.activeChat?.persona_name || 'Traveler',
                                            })}
                                        />
                                    </span>
                                </span>
                            )}
                            {snap.relationship_status && (
                                <span className="shrink-0 text-pink-200/90">
                                    Dynamic:{' '}
                                    <span className="text-gray-200">
                                        <MacroText
                                            text={snap.relationship_status}
                                            ctx={buildMacroCtx({
                                                char: linkedCharacter?.name || '',
                                                user: context?.activeChat?.persona_name || 'Traveler',
                                            })}
                                        />
                                    </span>
                                </span>
                            )}
                        </div>
                    )}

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

                    {/* Adaptive Visual Novel Stage Body: Portrait OR Interface Console + Frosted-Glass Dialogue Stream */}
                    <div className="relative z-10 flex-1 flex min-h-0 overflow-hidden">
                        {activeChatId && !portraitCollapsed && (isInterfacePrimary || (linkedCharacter?.avatar_path && !portraitFailed)) && (
                            <>
                                <aside
                                    style={{ width: `${portraitWidth}px` }}
                                    className="hidden lg:flex flex-col justify-end shrink-0 p-4 pr-2 select-none"
                                >
                                    {isInterfacePrimary ? (
                                        <InterfaceStageCard
                                            entity={linkedCharacter}
                                            lensState={snap.lens_state || {}}
                                            onInspect={() => setShowCharacterDetails(true)}
                                            onInsertCommand={(cmd) => {
                                                setMessage((prev) => (prev ? `${prev.trimEnd()} ${cmd}` : `${cmd} `));
                                                setTimeout(() => textareaRef.current?.focus(), 0);
                                            }}
                                        />
                                    ) : (
                                        <button
                                            type="button"
                                            onClick={() => setShowCharacterDetails(true)}
                                            className="group relative w-full h-[68vh] max-h-[580px] rounded-3xl overflow-hidden border border-white/15 bg-gray-950/40 backdrop-blur-md shadow-2xl text-left transition-transform hover:scale-[1.01]"
                                            title={`Inspect ${linkedCharacter.name}`}
                                        >
                                            <img
                                                src={getAvatarUrl(linkedCharacter.id)}
                                                alt={linkedCharacter.name}
                                                onError={() => setPortraitFailed(true)}
                                                className="w-full h-full object-cover object-top"
                                            />
                                            <div className="absolute inset-x-0 bottom-0 bg-gradient-to-t from-gray-950 via-gray-950/75 to-transparent p-4 pt-12">
                                                <div className="text-base font-bold text-white drop-shadow truncate">
                                                    {linkedCharacter.name}
                                                </div>
                                                {liveMood && (
                                                    <p className="text-2xs text-cyan-200/90 line-clamp-2 mt-0.5 leading-snug">
                                                        {liveMood}
                                                    </p>
                                                )}
                                            </div>
                                        </button>
                                    )}
                                </aside>
                                <div
                                    role="separator"
                                    aria-orientation="vertical"
                                    aria-label="Resize portrait stage"
                                    title="Drag to resize portrait stage (drag left to collapse)"
                                    onMouseDown={handlePortraitResizeMouseDown}
                                    className="hidden lg:flex items-center justify-center w-2 shrink-0 cursor-col-resize group/split select-none"
                                >
                                    <div className="w-0.5 h-16 rounded-full bg-white/10 group-hover/split:bg-cyan-400/70 transition-colors" />
                                </div>
                            </>
                        )}
                        <div className="flex-1 overflow-y-auto p-3 sm:p-4 lg:p-6 pb-16 custom-scrollbar" ref={listContainerRef}>
                            <div className={clsx(chatColumnMaxWidthCls, "mx-auto h-full transition-[max-width] duration-200")}>
                                {context?.isChatsError ? (
                                    <div className="h-full flex items-center justify-center px-4">
                                        <QueryErrorState
                                            noun="chats"
                                            error={context.chatsError}
                                            onRetry={() => context.refetchChats?.()}
                                        />
                                    </div>
                                ) : !activeChatId && messages.length === 0 ? (
                                    <div className="h-full flex flex-col items-center justify-center px-4">
                                        <EmptyState
                                            type="roleplay"
                                            icon={MessageSquare}
                                            title="Welcome to Roleplay"
                                            description="Select a chat or create a new one to begin your roleplay."
                                            primaryLabel="New chat"
                                            primaryAction={() => setShowNewChatModal(true)}
                                            secondaryLabel="Browse worlds"
                                            secondaryAction={() => navigate('/worlds')}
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
                                    <MessageTimeline fontSize={chatFontSize} />
                                )}
                            </div>
                        </div>
                    </div>

                    <div className="relative z-10">
                        <ChatInputContainer
                            {...context}
                            onOpenFullSettings={() => openContextTab('generation')}
                            onNarrativeBeatCreated={refreshRunData}
                        />
                    </div>
                </div>
                
                <InspectorShell
                    open={!contextCollapsed || timelineVisible || mobileTab === 'context'}
                    onClose={() => { setMobileTab('chat'); setTimelineVisible(false); setContextCollapsed(true); }}
                    title="World Ledger & GM"
                    width={inspectorWidth}
                    onWidthChange={updateInspectorWidth}
                    tabs={[
                        { id: 'ledger', label: 'Ledger', icon: Compass },
                        { id: 'timeline', label: 'Timeline', icon: GitBranch },
                        { id: 'state', label: 'GM & AI', icon: Settings },
                    ]}
                    activeTab={timelineVisible ? 'timeline' : (inspectorTab === 'state' ? 'state' : 'ledger')}
                    onTabChange={(id) => { setInspectorTab(id); setTimelineVisible(id === 'timeline'); }}
                >
                    {{
                        ledger: activeChatId ? (
                            <WorldLedgerDrawer
                                activeChat={context?.activeChat}
                                activeWorld={activeWorldObj}
                                linkedCharacter={linkedCharacter}
                                onRefreshRun={refreshRunData}
                                onUpdateChat={context?.handleChatUpdate}
                            />
                        ) : (
                            <div className="p-6 text-center text-gray-500 text-sm">Select a World Run to view its Ledger.</div>
                        ),
                        state: activeChatId ? (
                            <div className="space-y-3">
                                <ChatContextPanel
                                    activeChatId={activeChatId}
                                    activeTab={contextPanelTab}
                                    onTabChange={setContextPanelTab}
                                />
                            </div>
                        ) : (
                            <div className="p-6 text-center text-sm text-gray-500">
                                Select a chat to view context
                            </div>
                        ),
                        timeline: activeChatId ? (
                            <div className="p-4">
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
                            </div>
                        ) : (
                            <div className="p-6 text-center text-sm text-gray-500">
                                Select a chat to view its timeline
                            </div>
                        ),
                    }}
                </InspectorShell>
            </div>


            <AnimatePresence>
                {showNewChatModal && (
                    <EnterWorldModal
                        isOpen={showNewChatModal}
                        onClose={closeNewChatWizard}
                        initialWorldId={newChatPreseed?.worldId || null}
                        initialMode="chat"
                        onLaunched={(res) => {
                            if (res?.mode === 'story' && res.story_id) {
                                setShowNewChatModal(false);
                                navigate(`/story/${res.story_id}`);
                            } else if (res?.chat_id) {
                                selectChat(res.chat_id);
                                setMobileTab('chat');
                            }
                        }}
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
                fallbackBackdropUrl={activeBackdropUrl}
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
