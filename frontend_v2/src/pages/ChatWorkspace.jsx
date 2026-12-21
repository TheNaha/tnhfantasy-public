import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import toast from 'react-hot-toast';
import { AnimatePresence, motion } from 'framer-motion';
import clsx from 'clsx';
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { MessageSquare, Activity, Settings, ImageIcon, X, Volume2, CloudRain, Compass, Flame, Clock, Heart, Shield, Terminal, Sparkles, Users, BookOpen } from 'lucide-react';
import { api } from '../api';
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
import MessageTimeline from '../components/chat/MessageTimeline';
import WorldLedgerDrawer from '../components/chat/WorldLedgerDrawer';
import InterfaceStageCard from '../components/chat/InterfaceStageCard';
import ChronicleBookView from '../components/chronicle/ChronicleBookView';
import PreviouslyOnCard from '../components/chronicle/PreviouslyOnCard';
import ProseFocusEditorModal from '../components/chronicle/ProseFocusEditorModal';
import ChapterOutlineDrawer from '../components/chronicle/ChapterOutlineDrawer';
import { chronicleApi } from '../api/chronicleApi';
import { setStreamingJob } from '../hooks/useStreamingJobs';
import { JOB_STATUS } from '../utils/jobStatus';
import MacroText from '../components/common/MacroText';
import { buildMacroCtx } from '../utils/macroTokens';
import { resolveWorldMood } from '../utils/worldMood';
import PlayShell from '../components/workspace/PlayShell';
import EmptyState from '../components/EmptyState';
import { QueryErrorState } from '../components/common/QueryState';
import StageModeView from '../components/chat/StageModeView';
import { ChatWorkspaceProvider, useChatWorkspace } from '../contexts/ChatWorkspaceContext';
import { useLocations } from '../hooks/useLocations';
import { useStories } from '../hooks/useStories';
import { useWorldDashboard, useWorldTimelines } from '../hooks/useWorlds';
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
    const { data: legacyStoriesData = [] } = useStories();
    const legacyStories = useMemo(
        () => (Array.isArray(legacyStoriesData) ? legacyStoriesData : legacyStoriesData?.stories || []),
        [legacyStoriesData]
    );
    const { updateSetting } = useUpdateSettings();
    const ttsEnabled = useSettingsStore((s) => s.settings?.ai?.ttsEnabled);
    const [ttsBannerDismissed, setTtsBannerDismissed] = useState(false);
    const [isStageMode, setIsStageMode] = useState(false);
    const [bookViewOpen, setBookViewOpen] = useState(false);
    const [dismissedRecaps, setDismissedRecaps] = useState({});
    const [chapterOutlineOpen, setChapterOutlineOpen] = useState(false);
    const [focusEditorMessage, setFocusEditorMessage] = useState(null);
    const [composerModeOverride, setComposerModeOverride] = useState(null);
    const urlComposerMode = searchParams.get('mode') === 'write'
        ? 'write'
        : searchParams.get('mode') === 'direct'
            ? 'direct'
            : null;
    const initialComposerMode = composerModeOverride || urlComposerMode;
    const wizardInitialMode =
        searchParams.get('mode') === 'write' || location.state?.startMode === 'prose' || location.state?.startMode === 'write'
            ? 'write'
            : 'speak';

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
        setContextPanelTab = () => {}, openContextTab = () => {},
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
            const next = new URLSearchParams(searchParams);
            next.delete('new');
            setSearchParams(next, { replace: true });
        }
    }, [searchParams, activeChatId, setShowNewChatModal, setSearchParams]);
    // Worlds page "New Run" / "Write Prose" lands here with {newChat: true, worldId, startMode}.
    useEffect(() => {
        if (location.state?.newChat) {
            setNewChatPreseed({
                characterId: null,
                worldId: location.state.worldId || null,
                startMode: location.state.startMode || null,
            });
            setShowNewChatModal(true);
            navigate(location.pathname + location.search, { replace: true, state: null });
        }
    }, [location.state, location.pathname, location.search, navigate, setNewChatPreseed, setShowNewChatModal]);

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
    const parentLocTag = Array.isArray(activeLocationObj?.tags)
        ? activeLocationObj.tags.find((t) => String(t || '').toLowerCase().startsWith('parent:'))
        : null;
    const parentLocationObj = parentLocTag
        ? locations.find((l) => l.id === String(parentLocTag).split(':')[1]?.trim()) || null
        : null;
    const activeWorldObj = (worlds || []).find((w) => w.id === context?.activeChat?.world_id) || null;
    const { data: activeWorldDashboard } = useWorldDashboard(
        context?.activeChat?.world_id || null,
        context?.activeChat?.timeline_id || 'latest',
    );
    const rawBackdropPath = activeLocationObj?.image_path || parentLocationObj?.image_path || activeWorldObj?.cover_image_path || null;
    const activeBackdropUrl = rawBackdropPath
        ? (rawBackdropPath.startsWith('/static') ? rawBackdropPath : assetUrl(rawBackdropPath))
        : null;
    const snap = context?.activeChat?.state_snapshot || {};
    const liveClock = snap.world_clock || {};
    const livePhaseLabel = liveClock.time_of_day || context?.activeChat?.story_time || null;
    const liveWeather = snap.weather || null;
    const liveMood = snap.character_mood || null;
    const liveExpr = snap.character_expression || null;
    const liveExprAvatar = snap.character_expression_avatar || null;
    const livePortraitUrl = liveExprAvatar
        ? (liveExprAvatar.startsWith('/static') || liveExprAvatar.startsWith('/api') ? liveExprAvatar : assetUrl(liveExprAvatar))
        : (linkedCharacter?.id ? getAvatarUrl(linkedCharacter.id) : null);
    const isInterfacePrimary = ['entity', 'interface', 'object'].includes(linkedCharacter?.presence_kind);
    const isNonLivingPrimary = ['entity', 'interface', 'object', 'place', 'setting'].includes(linkedCharacter?.presence_kind);
    const isNarratorPrimary = !linkedCharacter || ['place', 'setting'].includes(linkedCharacter?.presence_kind);
    const activeLenses = (() => {
        if (Array.isArray(activeWorldObj?.simulation_lenses) && activeWorldObj.simulation_lenses.length > 0) {
            return activeWorldObj.simulation_lenses;
        }
        if (Array.isArray(activeWorldDashboard?.effective_simulation_lenses) && activeWorldDashboard.effective_simulation_lenses.length > 0) {
            return activeWorldDashboard.effective_simulation_lenses;
        }
        if (isInterfacePrimary) return ['interface_sandbox', 'ttrpg_mechanics'];
        if (isNonLivingPrimary) return ['ttrpg_mechanics'];
        return ['dating_affinity'];
    })();
    const invCount = Array.isArray(snap.inventory) ? snap.inventory.length : 0;
    const questCount = Array.isArray(snap.quests_and_goals) ? snap.quests_and_goals.length : 0;
    const lensState = snap.lens_state && typeof snap.lens_state === 'object' ? snap.lens_state : {};
    const primaryRel = Array.isArray(snap.relationships)
        ? snap.relationships.find((r) => String(r?.target_type || '').toLowerCase() === 'user')
        : null;
    const ifaceEffectsCount = Array.isArray(lensState?.interface_sandbox?.active_effects)
        ? lensState.interface_sandbox.active_effects.length
        : 0;
    const macroCtx = buildMacroCtx({
        char: linkedCharacter?.name || '',
        user: context?.activeChat?.persona_name || 'Traveler',
    });
    const [generatingSceneArt, setGeneratingSceneArt] = useState(false);
    const handleGenerateSceneArt = async () => {
        if (!activeLocationObj?.id || generatingSceneArt) return;
        setGeneratingSceneArt(true);
        try {
            await api.post(`/api/v2/locations/${activeLocationObj.id}/generate-image`, {});
            toast.success(`Generating backdrop for ${activeLocationObj.name}`);
            setTimeout(() => queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.LOCATIONS) }), 4000);
        } catch (err) {
            toast.error(err?.message || 'Could not generate location art');
        } finally {
            setGeneratingSceneArt(false);
        }
    };
    const discoveredNpcs = Array.isArray(snap.discovered_npcs) ? snap.discovered_npcs : [];
    const sceneExtras = Array.isArray(snap.scene_extras) ? snap.scene_extras : [];
    const consequenceThreads = Array.isArray(snap.consequence_threads)
        ? snap.consequence_threads.filter((t) => t?.status !== 'resolved')
        : [];
    const [portraitFailed, setPortraitFailed] = useState(false);
    const [statusExpanded, setStatusExpanded] = useState(false);
    useEffect(() => { setPortraitFailed(false); }, [linkedCharacter?.id, linkedCharacter?.avatar_path]);
    const refreshRunData = useCallback(() => {
        if (activeChatId) {
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS, activeChatId) });
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.MESSAGES, activeChatId) });
            queryClient.invalidateQueries({ queryKey: ['chronicle-book', activeChatId] });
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

    const chapterCount = useMemo(
        () => (Array.isArray(messages) ? messages.filter((m) => m.kind === 'chapter_divider').length : 0),
        [messages]
    );

    const handleProseJobCreated = useCallback((res) => {
        if (res?.job_id && activeChatId) {
            setStreamingJob(queryClient, res.job_id, {
                text: '',
                status: JOB_STATUS.SENT_TO_PROVIDER,
                chatId: activeChatId,
                type: 'llm',
            });
        }
        refreshRunData();
    }, [activeChatId, queryClient, refreshRunData]);

    const handleContinueFromProse = useCallback(async (msg) => {
        if (!activeChatId || !msg) return;
        const meta = msg.message_metadata || {};
        try {
            const res = await chronicleApi.createProse(activeChatId, {
                mode: 'continue',
                prose_pov: meta.prose_pov || 'third_person',
                is_cutaway: Boolean(meta.is_cutaway),
                cutaway_location_id: meta.cutaway_location_id || undefined,
                cutaway_location_label: meta.cutaway_location_label || undefined,
                cutaway_character_ids: Array.isArray(meta.cutaway_character_ids) ? meta.cutaway_character_ids : [],
            });
            toast.success('Continuing Chronicle prose…');
            handleProseJobCreated(res);
        } catch (err) {
            toast.error(err?.message || 'Failed to continue prose');
        }
    }, [activeChatId, handleProseJobCreated]);

    const handleJumpToMessage = useCallback((msgId) => {
        if (!msgId) return;
        setBookViewOpen(false);
        const items = context?.listItems || [];
        const idx = items.findIndex((entry) => entry?.item?.id === msgId);
        if (idx >= 0 && context?.rowVirtualizer?.scrollToIndex) {
            setTimeout(() => {
                try {
                    context.rowVirtualizer.scrollToIndex(idx, { align: 'start' });
                } catch {
                    /* ignore */
                }
            }, 40);
        }
    }, [context?.listItems, context?.rowVirtualizer]);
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
    const [focusMode, setFocusMode] = useState(false);

    useEffect(() => {
        const onKey = (e) => {
            if (!e.shiftKey || e.metaKey || e.ctrlKey || e.altKey || e.key.toLowerCase() !== 'f') return;
            const tag = (document.activeElement?.tagName || '').toLowerCase();
            if (tag === 'input' || tag === 'textarea' || document.activeElement?.isContentEditable) return;
            e.preventDefault();
            setFocusMode((v) => !v);
        };
        window.addEventListener('keydown', onKey);
        return () => window.removeEventListener('keydown', onKey);
    }, []);

    const worldMood = useMemo(() => resolveWorldMood(activeWorldObj), [activeWorldObj]);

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
        ? 'max-w-3xl'
        : chatWidth === 'wide'
            ? 'max-w-none'
            : 'max-w-4xl';

    return (
        <motion.div 
            className="h-full flex flex-col atelier-canvas overflow-hidden font-sans"
            style={worldMood.cssVars}
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
        >
            <div className="flex flex-1 flex-row min-h-0 overflow-hidden">
                {!focusMode && (
                    <ChatSidebar
                        {...context}
                        legacyStories={legacyStories}
                        onOpenLegacyStory={(storyId) => navigate(`/story/${storyId}`)}
                        sidebarWidth={sidebarWidth}
                        onSidebarWidthChange={updateSidebarWidth}
                    />
                )}
                
                <PlayShell
                    mood={worldMood}
                    backdropUrl={activeBackdropUrl}
                    tintClass={phaseTintClass}
                    className={clsx("min-w-0 flex-1 lg:flex-auto", mobileTab === 'chat' ? "flex" : "hidden lg:flex")}
                >

                    {focusMode ? (
                        <div className="relative z-20 flex items-center justify-end px-4 pt-3 pb-1">
                            <button
                                type="button"
                                onClick={() => setFocusMode(false)}
                                className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-black/45 hover:bg-black/65 backdrop-blur-md border border-white/10 text-2xs font-medium text-gray-300 hover:text-white transition-colors"
                                title="Exit Focus Mode (Shift+F)"
                                aria-label="Exit Focus Mode"
                            >
                                <span>Exit Focus</span>
                                <span className="text-3xs text-gray-500">⇧F</span>
                            </button>
                        </div>
                    ) : (
                    <div className="relative z-20">
                        <ChatWorkspaceHeader
                            {...context}
                            onSearchChange={(q) => setMessageSearch(q)}
                            isStageMode={isStageMode}
                            onToggleStageMode={() => setIsStageMode(v => !v)}
                            focusMode={focusMode}
                            onToggleFocusMode={() => setFocusMode(v => !v)}
                            onMentionCharacter={handleMentionCharacter}
                            onOpenLedger={() => { setInspectorTab('ledger'); setTimelineVisible(false); setContextCollapsed(false); }}
                            consequenceThreadCount={consequenceThreads.length}
                            nearbyExtraCount={discoveredNpcs.length + sceneExtras.length}
                            portraitCollapsed={portraitCollapsed}
                            onTogglePortrait={togglePortraitCollapsed}
                            isInterfacePrimary={isInterfacePrimary}
                            canToggleStageCard={Boolean(activeChatId && (isInterfacePrimary || isNarratorPrimary || (linkedCharacter?.avatar_path && !portraitFailed)))}
                            chatWidth={chatWidth}
                            onChangeChatWidth={updateChatWidth}
                            chatFontSize={chatFontSize}
                            onChangeChatFontSize={updateChatFontSize}
                            onResetLayout={resetWorkspaceLayout}
                            canGenerateSceneArt={Boolean(activeLocationObj && !activeLocationObj.image_path)}
                            generatingSceneArt={generatingSceneArt}
                            onGenerateSceneArt={handleGenerateSceneArt}
                            bookViewOpen={bookViewOpen}
                            onToggleBookView={() => setBookViewOpen((v) => !v)}
                            onOpenChapterOutline={() => setChapterOutlineOpen(true)}
                            chapterCount={chapterCount}
                        />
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

                    {/* Adaptive Visual Novel Stage Body OR Typeset Chronicle Book View */}
                    {bookViewOpen && activeChatId ? (
                        <div className="relative z-10 flex-1 flex flex-col min-h-0 overflow-hidden bg-[var(--atelier-canvas)]">
                            <ChronicleBookView
                                chatId={activeChatId}
                                onExitBookView={() => setBookViewOpen(false)}
                            />
                        </div>
                    ) : (
                    <>
                    <div className="relative z-10 flex-1 flex min-h-0 overflow-hidden">
                        {!focusMode && activeChatId && !portraitCollapsed && (isInterfacePrimary || isNarratorPrimary || (linkedCharacter?.avatar_path && !portraitFailed)) && (
                            <>
                                <aside
                                    style={{ width: `${portraitWidth}px` }}
                                    className="hidden lg:flex flex-col justify-end shrink-0 p-4 pr-2 select-none"
                                >
                                    {isInterfacePrimary ? (
                                        <InterfaceStageCard
                                            entity={linkedCharacter}
                                            lensState={lensState}
                                            onInspect={() => setShowCharacterDetails(true)}
                                            onInsertCommand={(cmd) => {
                                                setMessage((prev) => (prev ? `${prev.trimEnd()} ${cmd}` : `${cmd} `));
                                                setTimeout(() => textareaRef.current?.focus(), 0);
                                            }}
                                        />
                                    ) : isNarratorPrimary ? (
                                        <div className="w-full max-h-[580px] rounded-3xl overflow-hidden border border-white/12 bg-gray-950/60 backdrop-blur-xl shadow-2xl flex flex-col">
                                            {activeBackdropUrl && (
                                                <div className="h-44 relative overflow-hidden">
                                                    <img src={activeBackdropUrl} alt="" className="w-full h-full object-cover" />
                                                    <div className="absolute inset-0 bg-gradient-to-t from-gray-950 via-gray-950/30 to-transparent" />
                                                </div>
                                            )}
                                            <div className="p-4 space-y-2.5">
                                                <div className="flex items-center gap-1.5 text-2xs uppercase tracking-wider text-cyan-300/90 font-semibold">
                                                    <Compass size={12} /> {activeLocationObj?.name || context?.activeChat?.story_location || 'Current Scene'}
                                                </div>
                                                {liveWeather && (
                                                    <div className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-white/5 border border-white/10 text-2xs text-sky-200">
                                                        <CloudRain size={11} /> {liveWeather}
                                                    </div>
                                                )}
                                                <div className="flex flex-wrap gap-1.5 pt-1">
                                                    {activeLenses.includes('ttrpg_mechanics') && (
                                                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-amber-500/15 border border-amber-400/25 text-amber-200 text-3xs font-medium">
                                                            <Shield size={10} /> Tension {snap.scene_tension ?? 0}/5{invCount > 0 ? ` · ${invCount} items` : ''}
                                                        </span>
                                                    )}
                                                    {activeLenses.includes('interface_sandbox') && (
                                                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-emerald-500/15 border border-emerald-400/25 text-emerald-200 text-3xs font-medium">
                                                            <Terminal size={10} /> {ifaceEffectsCount} active
                                                        </span>
                                                    )}
                                                    {consequenceThreads.length > 0 && (
                                                        <button
                                                            type="button"
                                                            onClick={() => { setInspectorTab('ledger'); setTimelineVisible(false); setContextCollapsed(false); }}
                                                            className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-orange-500/15 border border-orange-400/30 text-orange-200 text-3xs font-semibold hover:bg-orange-500/25"
                                                        >
                                                            <Flame size={10} /> {consequenceThreads.length} thread{consequenceThreads.length === 1 ? '' : 's'}
                                                        </button>
                                                    )}
                                                </div>
                                                {liveMood && (
                                                    <p className="text-2xs text-gray-300 leading-relaxed pt-1">
                                                        <MacroText text={liveMood} ctx={macroCtx} />
                                                    </p>
                                                )}
                                                <button
                                                    type="button"
                                                    onClick={() => { setInspectorTab('ledger'); setTimelineVisible(false); setContextCollapsed(false); }}
                                                    className="w-full mt-1 py-1.5 rounded-xl bg-white/5 hover:bg-white/10 border border-white/10 text-2xs text-cyan-200 font-medium inline-flex items-center justify-center gap-1.5 transition-colors"
                                                >
                                                    <Clock size={11} /> Open World Ledger
                                                </button>
                                            </div>
                                        </div>
                                    ) : (
                                        <div className="w-full flex flex-col gap-2">
                                            <button
                                                type="button"
                                                onClick={() => setShowCharacterDetails(true)}
                                                className="group relative w-full h-[64vh] max-h-[540px] rounded-3xl overflow-hidden border border-white/15 bg-gray-950/40 backdrop-blur-md shadow-2xl text-left transition-transform hover:scale-[1.01]"
                                                title={`Inspect ${linkedCharacter.name}`}
                                            >
                                                <img
                                                    src={livePortraitUrl}
                                                    alt={linkedCharacter.name}
                                                    onError={() => setPortraitFailed(true)}
                                                    className="w-full h-full object-cover object-top"
                                                />
                                                {liveExpr && (
                                                    <span className="absolute top-3 left-3 px-2 py-0.5 rounded-full bg-gray-950/70 backdrop-blur-sm border border-white/15 text-2xs uppercase tracking-wider text-cyan-200">
                                                        {liveExpr}
                                                    </span>
                                                )}
                                                <div className="absolute inset-x-0 bottom-0 bg-gradient-to-t from-gray-950 via-gray-950/80 to-transparent p-4 pt-12">
                                                    <div className="text-base font-bold text-white drop-shadow truncate">
                                                        {linkedCharacter.name}
                                                    </div>
                                                    {liveMood && (
                                                        <p className="text-2xs text-cyan-200/90 line-clamp-2 mt-0.5 leading-snug">
                                                            <MacroText text={liveMood} ctx={macroCtx} />
                                                        </p>
                                                    )}
                                                </div>
                                            </button>
                                            {(activeLenses.includes('dating_affinity') && (primaryRel?.affinity != null || snap.relationship_status || lensState?.dating_affinity?.vibe_note)) || (activeLenses.includes('ttrpg_mechanics') && (snap.scene_tension != null || invCount > 0 || questCount > 0)) ? (
                                                <button
                                                    type="button"
                                                    onClick={() => setStatusExpanded((v) => !v)}
                                                    className="w-full rounded-2xl border border-white/10 bg-gray-950/65 backdrop-blur-md px-3 py-2 text-left text-2xs space-y-1 hover:border-white/20 transition-colors"
                                                    title="Click to expand full status"
                                                >
                                                    <div className="flex items-center gap-1.5 flex-wrap">
                                                        {activeLenses.includes('dating_affinity') && (primaryRel?.affinity != null || lensState?.dating_affinity?.vibe_note) && (
                                                            <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full bg-pink-500/15 border border-pink-400/25 text-pink-200 font-medium">
                                                                <Heart size={9} />
                                                                {primaryRel?.affinity != null ? (typeof primaryRel.affinity === 'number' ? `${primaryRel.affinity}%` : String(primaryRel.affinity)) : 'Affinity'}
                                                            </span>
                                                        )}
                                                        {activeLenses.includes('ttrpg_mechanics') && (snap.scene_tension != null || invCount > 0 || questCount > 0) && (
                                                            <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full bg-amber-500/15 border border-amber-400/25 text-amber-200 font-medium">
                                                                <Shield size={9} />
                                                                T{snap.scene_tension ?? 0}/5{invCount > 0 ? ` · ${invCount}i` : ''}{questCount > 0 ? ` · ${questCount}q` : ''}
                                                            </span>
                                                        )}
                                                    </div>
                                                    {activeLenses.includes('dating_affinity') && snap.relationship_status && (
                                                        <p className={clsx("text-gray-300 leading-snug", !statusExpanded && "line-clamp-2")}>
                                                            <MacroText text={snap.relationship_status} ctx={macroCtx} />
                                                        </p>
                                                    )}
                                                </button>
                                            ) : null}
                                        </div>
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
                                            title="Welcome to Chronicles"
                                            description="Open a living Chronicle to speak in dialogue, write literary prose, weave cutaways, and read it as a book."
                                            primaryLabel="New Chronicle"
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
                                    <>
                                        {activeChatId && messages.length >= 2 && !dismissedRecaps[activeChatId] && (
                                            <PreviouslyOnCard
                                                chatId={activeChatId}
                                                onDismiss={() => setDismissedRecaps((prev) => ({ ...prev, [activeChatId]: true }))}
                                                onOpenBookView={() => setBookViewOpen(true)}
                                            />
                                        )}
                                        <MessageTimeline
                                            fontSize={chatFontSize}
                                            onOpenFocusEditor={(msg) => setFocusEditorMessage(msg)}
                                            onContinueFromProse={handleContinueFromProse}
                                            onChronicleRefresh={refreshRunData}
                                        />
                                    </>
                                )}
                            </div>
                        </div>
                    </div>

                    <div className="relative z-10">
                        <ChatInputContainer
                            {...context}
                            maxWidthCls={chatColumnMaxWidthCls}
                            onOpenFullSettings={() => openContextTab('generation')}
                            onNarrativeBeatCreated={handleProseJobCreated}
                            locations={locations}
                            onChronicleRefresh={refreshRunData}
                            initialComposerMode={initialComposerMode}
                        />
                    </div>
                    </>
                    )}
                </PlayShell>
                
                <InspectorShell
                    open={!focusMode && (!contextCollapsed || timelineVisible || mobileTab === 'context')}
                    onClose={() => { setMobileTab('chat'); setTimelineVisible(false); setContextCollapsed(true); }}
                    title="Inspector"
                    width={inspectorWidth}
                    onWidthChange={updateInspectorWidth}
                    tabs={[
                        { id: 'world', label: 'World', icon: Compass },
                        { id: 'cast', label: 'Cast', icon: Users },
                        { id: 'lore', label: 'Lore', icon: BookOpen },
                        { id: 'gm', label: 'GM', icon: Sparkles },
                    ]}
                    activeTab={
                        timelineVisible
                            ? 'lore'
                            : (inspectorTab === 'cast' || inspectorTab === 'lore' || inspectorTab === 'gm')
                                ? inspectorTab
                                : (inspectorTab === 'state' ? 'gm' : 'world')
                    }
                    onTabChange={(id) => {
                        setInspectorTab(id);
                        setTimelineVisible(false);
                        if (id === 'cast') setContextPanelTab('cast');
                        else if (id === 'lore') setContextPanelTab('lore');
                        else if (id === 'gm') setContextPanelTab('generation');
                    }}
                >
                    {{
                        world: activeChatId ? (
                            <WorldLedgerDrawer
                                hideSubTabs
                                activeChat={context?.activeChat}
                                activeWorld={activeWorldObj}
                                linkedCharacter={linkedCharacter}
                                onRefreshRun={refreshRunData}
                                onUpdateChat={context?.handleChatUpdate}
                                onOpenBookView={() => setBookViewOpen(true)}
                                onSwitchToWriteMode={() => {
                                    setBookViewOpen(false);
                                    setComposerModeOverride('write');
                                    setMobileTab('chat');
                                }}
                            />
                        ) : (
                            <div className="p-6 text-center text-[var(--atelier-text-muted)] text-sm">Select a Chronicle to view its World.</div>
                        ),
                        cast: activeChatId ? (
                            <ChatContextPanel
                                hideTabs
                                hideClockAndTravel
                                activeChatId={activeChatId}
                                activeTab="cast"
                                onTabChange={setContextPanelTab}
                            />
                        ) : (
                            <div className="p-6 text-center text-[var(--atelier-text-muted)] text-sm">Select a Chronicle to view its Cast.</div>
                        ),
                        lore: activeChatId ? (
                            <ChatContextPanel
                                hideTabs
                                hideClockAndTravel
                                activeChatId={activeChatId}
                                activeTab="lore"
                                onTabChange={setContextPanelTab}
                            />
                        ) : (
                            <div className="p-6 text-center text-[var(--atelier-text-muted)] text-sm">Select a Chronicle to view its Lore &amp; Timeline.</div>
                        ),
                        gm: activeChatId ? (
                            <ChatContextPanel
                                hideTabs
                                hideClockAndTravel
                                activeChatId={activeChatId}
                                activeTab="gm"
                                onTabChange={setContextPanelTab}
                            />
                        ) : (
                            <div className="p-6 text-center text-[var(--atelier-text-muted)] text-sm">Select a Chronicle to configure GM &amp; AI.</div>
                        ),
                    }}
                </InspectorShell>
            </div>


            <AnimatePresence>
                {showNewChatModal && (
                    <EnterWorldModal
                        key="enter-world-modal"
                        isOpen={showNewChatModal}
                        onClose={closeNewChatWizard}
                        initialWorldId={newChatPreseed?.worldId || null}
                        initialMode={newChatPreseed?.startMode || wizardInitialMode}
                        onLaunched={(res) => {
                            if (res?.chat_id) {
                                const openWrite = res.opening_mode === 'write';
                                setComposerModeOverride(openWrite ? 'write' : 'speak');
                                selectChat(res.chat_id);
                                if (openWrite) {
                                    navigate(`/chat/${res.chat_id}?mode=write`, { replace: true });
                                }
                                setMobileTab('chat');
                            }
                        }}
                    />
                )}
                {showCharacterDetails && (
                    <CharacterDetailsModal
                        key="character-details-modal"
                        character={linkedCharacter}
                        onClose={() => setShowCharacterDetails(false)}
                    />
                )}
                {/* The three editors the context panel's `+` and the shared
                    entity inspector's pencils open. Mounted here, in the same
                    place and the same way `StorySandbox` mounts its own, so the
                    chat and story surfaces cannot drift apart again. */}
                <LorebookModal
                    key="lorebook-modal"
                    isOpen={showLorebookModal}
                    onClose={closeLorebookModal}
                    lorebook={editingLorebook}
                />
                <LocationModal
                    key="location-modal"
                    isOpen={showLocationModal}
                    onClose={closeLocationModal}
                    location={editingLocation}
                />
                {/* Must live outside the AnimatePresence block above: it is
                    opened from the context panel, which renders on a different
                    branch of the tree. */}
                {editingCharacter && (
                    <CharacterModal
                        key="character-modal"
                        isOpen
                        onClose={() => setEditingCharacter(null)}
                        character={editingCharacter}
                        onSave={handleSaveCharacter}
                    />
                )}
                {greetingModal && (
                    <GreetingPickerModal
                        key="greeting-picker-modal"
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

            <ProseFocusEditorModal
                open={Boolean(focusEditorMessage)}
                onOpenChange={(open) => { if (!open) setFocusEditorMessage(null); }}
                message={focusEditorMessage}
                chatId={activeChatId}
                onSaved={() => refreshRunData()}
            />

            <ChapterOutlineDrawer
                open={chapterOutlineOpen}
                onOpenChange={setChapterOutlineOpen}
                chatId={activeChatId}
                messages={messages}
                onJumpToMessage={handleJumpToMessage}
                onChapterCreated={() => refreshRunData()}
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
