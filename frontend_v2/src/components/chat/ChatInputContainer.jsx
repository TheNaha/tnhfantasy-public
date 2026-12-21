import React, { useState, useCallback, useEffect } from 'react';
import {
    X, ImageIcon, Loader2, Paperclip, Palette, Wand2,
    BookOpen, BookMarked, Ghost, Sparkles, Send, Square, Dices,
    Shield, Target, MessageSquare, Clock, Feather, SlidersHorizontal,
    Clapperboard, MapPin, Users, Plus
} from 'lucide-react';
import clsx from 'clsx';
import toast from 'react-hot-toast';
import { api } from '../../api';
import { chronicleApi } from '../../api/chronicleApi';
import CommandPalette from './CommandPalette';
import StreamingInput from './StreamingInput';
import TokenMeter from './TokenMeter';
import MentionPicker from '../story/MentionPicker';
import QuickTunePopover from '../workspace/QuickTunePopover';
import { hasOpenEscapeDialog, useEscapeKey } from '../../hooks/useEscapeKey';

export default function ChatInputContainer({
    pendingAttachment, setPendingAttachment, activeChat, targetCharacterId,
    setTargetCharacterId, characters, message, activeCommand, setActiveCommand,
    setMessage, handleSuggestClick, fileInputRef, handleAttachmentChange,
    textareaRef, handleTextChange, handleKeyDown, activeChatId,
    sendMessageMutation, isUploading, showMoreTools, setShowMoreTools,
    handleGenerateScene, isGeneratingScene, handleIllustrate, illustrateMutation,
    agenticMode, setAgenticMode, narrateMode, setNarrateMode,
    handleImpersonate, impersonateMutation, suggestReplyMutation, suggestJobId,
    handleSendMessage, canSend,
    isGeneratingReply, handleCancelStreaming,
    turnDirective, setTurnDirective,
    pendingFateRoll, setPendingFateRoll,
    handleChatUpdate,
    onOpenFullSettings,
    maxWidthCls = 'max-w-4xl',
    onNarrativeBeatCreated,
    locations = [],
    onChronicleRefresh,
    initialComposerMode = null,
}) {
    const handleSelectMention = useCallback((item, startIndex, endIndex) => {
        const textBefore = message.slice(0, startIndex);
        const textAfter = message.slice(endIndex);
        const mentionText = `@${item.name} `;
        setMessage(textBefore + mentionText + textAfter);

        if (item._type === 'character' && setTargetCharacterId && characters?.some(c => c.id === item.id)) {
            setTargetCharacterId(item.id);
        }

        setTimeout(() => {
            const textarea = textareaRef.current;
            if (!textarea) return;
            textarea.focus();
            textarea.selectionStart = textarea.selectionEnd = startIndex + mentionText.length;
        }, 0);
    }, [message, setMessage, setTargetCharacterId, characters, textareaRef]);

    const [showFateMenu, setShowFateMenu] = useState(false);
    const [fateDifficulty, setFateDifficulty] = useState(13);
    const [fateSkill, setFateSkill] = useState('Persuasion');
    const [showSteerBar, setShowSteerBar] = useState(false);
    const [steerDraft, setSteerDraft] = useState('');
    const [playMode, setPlayMode] = useState(activeChat?.play_mode === 'narrative' ? 'narrative' : 'live');
    const [composerMode, setComposerMode] = useState(() => {
        if (initialComposerMode === 'write' || initialComposerMode === 'direct') return initialComposerMode;
        return activeChat?.play_mode === 'narrative' ? 'write' : 'speak';
    });
    const [prosePov, setProsePov] = useState('third_person');
    const [isCutaway, setIsCutaway] = useState(false);
    const [cutawayLocationId, setCutawayLocationId] = useState('');
    const [cutawayLocationLabel, setCutawayLocationLabel] = useState('');
    const [cutawayCharacterIds, setCutawayCharacterIds] = useState([]);
    const [skipStateUpdate, setSkipStateUpdate] = useState(false);
    const [submittingProse, setSubmittingProse] = useState(false);
    const [chapterTitleDraft, setChapterTitleDraft] = useState('');
    const [insertingChapter, setInsertingChapter] = useState(false);
    const [narrativeSkipMins, setNarrativeSkipMins] = useState(0);
    const [submittingNarrative, setSubmittingNarrative] = useState(false);

    useEffect(() => {
        if (initialComposerMode === 'write' || initialComposerMode === 'direct' || initialComposerMode === 'speak') {
            setComposerMode(initialComposerMode);
        }
    }, [initialComposerMode]);

    useEffect(() => {
        if (activeChat?.play_mode === 'narrative' || activeChat?.play_mode === 'live') {
            setPlayMode(activeChat.play_mode);
        }
    }, [activeChat?.id, activeChat?.play_mode]);

    const handleSwitchPlayMode = useCallback((nextMode) => {
        setPlayMode(nextMode);
        setComposerMode(nextMode === 'narrative' ? 'write' : 'speak');
        if (activeChat?.id && handleChatUpdate) {
            handleChatUpdate({ play_mode: nextMode });
        }
    }, [activeChat?.id, handleChatUpdate]);

    const handleSwitchComposerMode = useCallback((next) => {
        setComposerMode(next);
        if (next === 'speak' && playMode !== 'live') {
            setPlayMode('live');
            if (activeChat?.id && handleChatUpdate) handleChatUpdate({ play_mode: 'live' });
        } else if (next === 'write' && playMode !== 'narrative') {
            setPlayMode('narrative');
            if (activeChat?.id && handleChatUpdate) handleChatUpdate({ play_mode: 'narrative' });
        }
    }, [playMode, activeChat?.id, handleChatUpdate]);

    const worldLocations = React.useMemo(() => {
        if (!Array.isArray(locations)) return [];
        if (activeChat?.world_id) {
            const scoped = locations.filter((l) => !l.world_id || l.world_id === activeChat.world_id);
            return scoped.length > 0 ? scoped : locations;
        }
        return locations;
    }, [locations, activeChat?.world_id]);

    const worldCast = React.useMemo(() => {
        if (!Array.isArray(characters)) return [];
        if (activeChat?.world_id) {
            const scoped = characters.filter((c) => c.world_id === activeChat.world_id);
            if (scoped.length > 0) return scoped.slice(0, 12);
        }
        return characters.slice(0, 12);
    }, [characters, activeChat?.world_id]);

    const toggleCutawayChar = useCallback((charId) => {
        setCutawayCharacterIds((prev) =>
            prev.includes(charId) ? prev.filter((id) => id !== charId) : [...prev, charId]
        );
    }, []);

    const handleSubmitProse = useCallback(async (requestedMode = 'auto') => {
        if (!activeChatId || submittingProse) return;
        const rawDraft = message || '';
        const trimmed = rawDraft.trim();
        const mode = requestedMode === 'author'
            ? 'author'
            : (trimmed ? 'author_and_continue' : 'continue');
        if (mode === 'author' && !trimmed) {
            toast.error('Write a passage first to add it directly.');
            return;
        }
        const selectedLoc = worldLocations.find((l) => l.id === cutawayLocationId);
        const resolvedLocLabel = selectedLoc?.name || cutawayLocationLabel.trim() || undefined;
        setSubmittingProse(true);
        setMessage('');
        try {
            const res = await chronicleApi.createProse(activeChatId, {
                mode,
                content: trimmed,
                prose_pov: prosePov,
                is_cutaway: isCutaway,
                cutaway_location_id: isCutaway && cutawayLocationId ? cutawayLocationId : undefined,
                cutaway_location_label: isCutaway ? resolvedLocLabel : undefined,
                cutaway_character_ids: isCutaway ? cutawayCharacterIds : [],
                skip_state_update: skipStateUpdate,
            });
            if (mode === 'author') {
                toast.success(isCutaway ? 'Cutaway passage added to Chronicle' : 'Prose passage added to Chronicle');
            } else {
                toast.success(isCutaway ? 'Writing off-screen cutaway…' : 'Continuing Chronicle prose…');
            }
            onChronicleRefresh?.();
            onNarrativeBeatCreated?.(res);
        } catch (err) {
            if (rawDraft) setMessage(rawDraft);
            toast.error(err?.message || 'Failed to write prose passage');
        } finally {
            setSubmittingProse(false);
        }
    }, [
        activeChatId, submittingProse, message, setMessage, worldLocations,
        cutawayLocationId, cutawayLocationLabel, prosePov, isCutaway,
        cutawayCharacterIds, skipStateUpdate, onChronicleRefresh, onNarrativeBeatCreated,
    ]);

    const handleInsertChapterDivider = useCallback(async () => {
        if (!activeChatId || !chapterTitleDraft.trim() || insertingChapter) return;
        setInsertingChapter(true);
        try {
            const created = await chronicleApi.createChapterDivider(activeChatId, {
                chapter_title: chapterTitleDraft.trim(),
            });
            setChapterTitleDraft('');
            toast.success(`Chapter divider "${created.content}" inserted`);
            onChronicleRefresh?.();
        } catch (err) {
            toast.error(err?.message || 'Failed to insert chapter divider');
        } finally {
            setInsertingChapter(false);
        }
    }, [activeChatId, chapterTitleDraft, insertingChapter, onChronicleRefresh]);

    const handleSendNarrativeBeat = useCallback(async () => {
        if (!activeChatId || submittingNarrative) return;
        const rawDraft = message || '';
        const promptText = rawDraft.trim();
        const skipMins = narrativeSkipMins;
        setSubmittingNarrative(true);
        setMessage('');
        setNarrativeSkipMins(0);
        try {
            await api.post(`/api/v2/chats/${activeChatId}/narrative-beat`, {
                prompt: promptText,
                minutes_advance: skipMins,
                run_pulse: skipMins > 0,
            });
            toast.success(skipMins > 0 ? 'Advancing timeline in Narrative Mode...' : 'Writing Narrative Beat...');
            onNarrativeBeatCreated?.();
        } catch (err) {
            if (rawDraft) setMessage(rawDraft);
            setNarrativeSkipMins(skipMins);
            toast.error(err?.message || 'Failed to advance narrative beat');
        } finally {
            setSubmittingNarrative(false);
        }
    }, [activeChatId, submittingNarrative, message, narrativeSkipMins, setMessage, onNarrativeBeatCreated]);

    const [lensActionChips, setLensActionChips] = useState([]);
    const [showLensChips, setShowLensChips] = useState(false);

    const handleToggleLensChips = useCallback(async () => {
        if (!activeChatId) return;
        const next = !showLensChips;
        setShowLensChips(next);
        if (next) {
            try {
                const res = await api.get(`/api/v2/chats/${activeChatId}/suggested-actions`);
                setLensActionChips(Array.isArray(res?.chips) ? res.chips : []);
            } catch {
                setLensActionChips([]);
            }
        }
    }, [activeChatId, showLensChips]);

    const handleComposerSubmit = useCallback(() => {
        if (composerMode === 'write') {
            handleSubmitProse('auto');
        } else if (composerMode === 'direct') {
            handleSendNarrativeBeat();
        } else {
            handleSendMessage();
        }
    }, [composerMode, handleSubmitProse, handleSendNarrativeBeat, handleSendMessage]);

    const handleComposerKeyDown = useCallback((e) => {
        if ((composerMode === 'write' || composerMode === 'direct') && e.key === 'Enter' && !e.shiftKey && !e.nativeEvent?.isComposing) {
            e.preventDefault();
            if (composerMode === 'write') {
                handleSubmitProse('auto');
            } else {
                handleSendNarrativeBeat();
            }
            return;
        }
        handleKeyDown?.(e);
    }, [composerMode, handleSubmitProse, handleSendNarrativeBeat, handleKeyDown]);
    const [composerHeight, setComposerHeight] = useState(() => {
        try {
            const raw = localStorage.getItem('tnh_chat_composer_h');
            const parsed = raw ? Number(raw) : null;
            return parsed && parsed >= 32 && parsed <= 340 ? parsed : null;
        } catch {
            return null;
        }
    });

    const handleComposerResizeMouseDown = useCallback((e) => {
        e.preventDefault();
        const startY = e.clientY;
        const startH = composerHeight || textareaRef?.current?.offsetHeight || 44;
        const onMove = (ev) => {
            const next = Math.max(32, Math.min(340, startH + (startY - ev.clientY)));
            setComposerHeight(next);
            try { localStorage.setItem('tnh_chat_composer_h', String(Math.round(next))); } catch { /* ignore */ }
        };
        const onUp = () => {
            window.removeEventListener('mousemove', onMove);
            window.removeEventListener('mouseup', onUp);
        };
        window.addEventListener('mousemove', onMove);
        window.addEventListener('mouseup', onUp);
    }, [composerHeight, textareaRef]);

    // Escape dismisses the tools popover through the shared dialog registry
    // (topmost-only), the same pattern every other overlay uses.
    useEscapeKey(() => setShowMoreTools(false), showMoreTools);

    const STEERING_PRESETS = [
        { label: '⚡ Escalate Drama', directive: 'Escalate emotional drama and heighten the stakes' },
        { label: '💖 Flustered & Shy', directive: 'Act noticeably flustered, shy, and stammering' },
        { label: '🚪 Sudden Twist', directive: 'Introduce an unexpected plot twist or interruption' },
        { label: '🔍 Sensory Detail', directive: 'Describe vivid sensory details, whispers, and ambiance' },
        { label: '⚔️ Tense Stand-off', directive: 'Shift into a tense, cautious stand-off with sharp dialogue' },
    ];

    const snapshot = activeChat?.state_snapshot || {};
    const actionChips = snapshot.last_director_decision?.suggested_action_chips || [];

    const handleRollFate = useCallback(() => {
        const roll = Math.floor(Math.random() * 20) + 1;
        let outcome = 'Failure';
        if (roll === 20) outcome = 'Critical Success!';
        else if (roll === 1) outcome = 'Critical Failure!';
        else if (roll >= fateDifficulty) outcome = 'Success!';
        else outcome = 'Failure';

        if (setPendingFateRoll) {
            setPendingFateRoll({ skill: fateSkill, dc: fateDifficulty, roll, outcome });
        } else {
            const fateText = `*Attempts a [${fateSkill}] check (DC ${fateDifficulty}) — Rolled ${roll} → ${outcome}* `;
            setMessage((prev) => (prev ? `${prev.trim()}\n${fateText}` : fateText));
        }
        setShowFateMenu(false);
        setTimeout(() => textareaRef.current?.focus(), 10);
    }, [fateDifficulty, fateSkill, setMessage, setPendingFateRoll, textareaRef]);

    const handleInsertFateGate = useCallback(() => {
        const gateText = `[Fate Check Gate: Require ${fateSkill} (DC ${fateDifficulty})] `;
        setMessage((prev) => (prev ? `${prev.trim()}\n${gateText}` : gateText));
        setShowFateMenu(false);
        setTimeout(() => textareaRef.current?.focus(), 10);
    }, [fateDifficulty, fateSkill, setMessage, textareaRef]);

    useEffect(() => {
        const handleKeyDownEsc = (e) => {
            if (e.key === 'Escape') {
                // A dialog owns Escape while it is open. Every other Escape
                // handler in the app checks this; without it, closing a modal
                // also collapsed the composer menus behind it.
                if (hasOpenEscapeDialog()) return;
                if (showMoreTools) setShowMoreTools(false);
                if (showFateMenu) setShowFateMenu(false);
                if (showSteerBar) setShowSteerBar(false);
            }
        };
        window.addEventListener('keydown', handleKeyDownEsc);
        return () => window.removeEventListener('keydown', handleKeyDownEsc);
    }, [showMoreTools, showFateMenu, showSteerBar, setShowMoreTools]);

    return (
        <div className="relative px-3 sm:px-4 lg:px-6 pt-2 sm:pt-2.5 pb-2.5 sm:pb-4 border-t border-[var(--atelier-border)] atelier-glass-strong shrink-0">
            {/* Draggable top-edge resize handle for composer height */}
            <div
                role="separator"
                aria-orientation="horizontal"
                aria-label="Resize message composer"
                title="Drag up/down to resize composer (double-click to reset)"
                onMouseDown={handleComposerResizeMouseDown}
                onDoubleClick={() => {
                    setComposerHeight(null);
                    try { localStorage.removeItem('tnh_chat_composer_h'); } catch { /* ignore */ }
                }}
                className="absolute inset-x-0 -top-1 h-2.5 cursor-ns-resize flex items-center justify-center group/resize z-20"
            >
                <div className="w-10 h-1 rounded-full bg-white/15 group-hover/resize:bg-cyan-400/70 transition-colors" />
            </div>
            <div className={clsx(maxWidthCls, 'mx-auto transition-[max-width] duration-200')}>
                {pendingAttachment && (
                    <div className="mb-2 flex items-center gap-2 px-3 py-2 bg-blue-500/10 border border-blue-500/20 rounded-xl text-sm text-blue-300">
                        <ImageIcon size={13} className="shrink-0" />
                        <span className="truncate flex-1 text-xs">{pendingAttachment.name}</span>
                        <button onClick={() => setPendingAttachment(null)} aria-label={`Remove attachment ${pendingAttachment.name}`} className="p-1 min-w-6 min-h-6 inline-flex items-center justify-center hover:text-red-400 transition-colors shrink-0">
                            <X size={13} />
                        </button>
                    </div>
                )}

                {/* In-Chat Suggested Action Chips */}
                {actionChips.length > 0 && (
                    <div className="flex items-center gap-1.5 mb-2 overflow-x-auto custom-scrollbar pb-1">
                        <span className="text-3xs text-gray-500 uppercase font-semibold shrink-0 flex items-center gap-1">
                            <Sparkles size={10} className="text-blue-400" /> Suggested:
                        </span>
                        {actionChips.map((chip, idx) => (
                            <button
                                key={idx}
                                type="button"
                                onClick={() => {
                                    setMessage(prev => (prev ? `${prev.trim()} ${chip}` : chip));
                                    setTimeout(() => textareaRef.current?.focus(), 10);
                                }}
                                className="shrink-0 text-xs px-2.5 py-1 rounded-full bg-gray-800/80 hover:bg-blue-600/20 border border-gray-700/60 hover:border-blue-500/40 text-gray-300 hover:text-blue-200 transition-colors"
                            >
                                {chip}
                            </button>
                        ))}
                    </div>
                )}

                {/* Staged Turn Directive Banner */}
                {turnDirective && (
                    <div className="mb-2 flex items-center justify-between gap-2 px-3 py-1.5 bg-purple-500/15 border border-purple-500/30 rounded-xl text-xs text-purple-200 animate-in fade-in">
                        <div className="flex items-center gap-1.5 truncate">
                            <Target size={13} className="text-purple-400 shrink-0" />
                            <span className="font-semibold text-3xs uppercase tracking-wider text-purple-300 shrink-0">Turn Directive:</span>
                            <span className="truncate italic text-purple-100">&ldquo;{turnDirective}&rdquo;</span>
                        </div>
                        <button
                            type="button"
                            onClick={() => setTurnDirective('')}
                            className="p-1 text-purple-300 hover:text-white hover:bg-white/10 rounded-lg transition-colors shrink-0"
                            title="Clear turn directive"
                            aria-label="Clear turn directive"
                        >
                            <X size={13} />
                        </button>
                    </div>
                )}

                {/* Steer Next Turn Bar */}
                {showSteerBar && (
                    <div className="mb-2 p-2.5 rounded-xl border border-purple-500/30 bg-gray-900/95 backdrop-blur-md space-y-2 text-xs shadow-xl animate-in fade-in slide-in-from-bottom-2">
                        <div className="flex items-center justify-between text-3xs font-semibold uppercase tracking-wider text-purple-300">
                            <span className="flex items-center gap-1.5">
                                <Target size={12} className="text-purple-400" />
                                Steer Next Turn (One-Shot Directive)
                            </span>
                            <button
                                type="button"
                                onClick={() => setShowSteerBar(false)}
                                className="text-gray-500 hover:text-white p-0.5"
                            >
                                ✕
                            </button>
                        </div>
                        <div className="flex items-center gap-1.5 overflow-x-auto custom-scrollbar pb-1">
                            {STEERING_PRESETS.map((preset, idx) => (
                                <button
                                    key={idx}
                                    type="button"
                                    onClick={() => {
                                        setTurnDirective(preset.directive);
                                        setShowSteerBar(false);
                                    }}
                                    className="shrink-0 px-2.5 py-1 rounded-full text-3xs font-medium bg-purple-500/15 hover:bg-purple-500/30 border border-purple-500/30 text-purple-200 transition-colors"
                                >
                                    {preset.label}
                                </button>
                            ))}
                        </div>
                        <div className="flex items-center gap-2">
                            <input
                                type="text"
                                value={steerDraft}
                                onChange={(e) => setSteerDraft(e.target.value)}
                                onKeyDown={(e) => {
                                    if (e.key === 'Enter') {
                                        e.preventDefault();
                                        if (steerDraft.trim()) {
                                            setTurnDirective(steerDraft.trim());
                                            setSteerDraft('');
                                            setShowSteerBar(false);
                                        }
                                    }
                                }}
                                placeholder="Custom directive: e.g. speak with quiet fury, sudden knock on door..."
                                className="flex-1 bg-gray-800/90 border border-white/10 rounded-lg px-2.5 py-1.5 text-xs text-gray-200 placeholder-gray-500 focus:outline-none focus:border-purple-500"
                            />
                            <button
                                type="button"
                                onClick={() => {
                                    if (steerDraft.trim()) {
                                        setTurnDirective(steerDraft.trim());
                                        setSteerDraft('');
                                        setShowSteerBar(false);
                                    }
                                }}
                                disabled={!steerDraft.trim()}
                                className="px-3 py-1.5 bg-purple-600 hover:bg-purple-500 disabled:opacity-40 text-white rounded-lg text-xs font-semibold transition-colors shrink-0"
                            >
                                Set Directive
                            </button>
                        </div>
                    </div>
                )}

                {/* Unified Chronicle 3-Mode Atelier Switcher (Speak · Write · Direct) */}
                {activeChatId && (
                    <div className="mb-2 space-y-2">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                            <div
                                className="inline-flex items-center rounded-xl bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] p-0.5"
                                role="tablist"
                                aria-label="Chronicle composer mode"
                            >
                                {[
                                    { id: 'speak', label: 'Speak', icon: MessageSquare, title: 'Live roleplay dialogue turn' },
                                    { id: 'write', label: 'Write', icon: Feather, title: 'Literary prose passage or off-screen cutaway' },
                                    { id: 'direct', label: 'Direct', icon: SlidersHorizontal, title: 'Chapter dividers, world beats & direction' },
                                ].map((m) => {
                                    const ModeIcon = m.icon;
                                    const active = composerMode === m.id;
                                    return (
                                        <button
                                            key={m.id}
                                            type="button"
                                            role="tab"
                                            aria-selected={active}
                                            data-testid={`composer-mode-${m.id}`}
                                            onClick={() => handleSwitchComposerMode(m.id)}
                                            title={m.title}
                                            className={clsx(
                                                'inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-2xs font-medium transition-colors',
                                                active
                                                    ? 'bg-[var(--atelier-accent-soft)] text-[var(--atelier-accent)]'
                                                    : 'text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)]'
                                            )}
                                        >
                                            <ModeIcon size={11} />
                                            <span>{m.label}</span>
                                        </button>
                                    );
                                })}
                            </div>

                            {composerMode === 'write' && (
                                <div className="flex flex-wrap items-center gap-1.5 text-2xs">
                                    <button
                                        type="button"
                                        onClick={() => setProsePov((p) => (p === 'third_person' ? 'second_person' : 'third_person'))}
                                        data-testid="chronicle-pov-toggle"
                                        className="px-2 py-1 rounded-lg bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] transition-colors"
                                        title="Toggle prose point of view"
                                    >
                                        POV: {prosePov === 'second_person' ? '2nd' : '3rd'}
                                    </button>
                                    <button
                                        type="button"
                                        onClick={() => setIsCutaway((v) => !v)}
                                        data-testid="chronicle-cutaway-toggle"
                                        className={clsx(
                                            'inline-flex items-center gap-1 px-2 py-1 rounded-lg border transition-colors',
                                            isCutaway
                                                ? 'bg-[color-mix(in_oklch,var(--atelier-warning)_16%,transparent)] border-[color-mix(in_oklch,var(--atelier-warning)_45%,transparent)] text-[var(--atelier-warning)] font-medium'
                                                : 'bg-[var(--atelier-sunken)] border-[var(--atelier-border)] text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)]'
                                        )}
                                        title="Write an off-screen cutaway elsewhere in the world (keeps your persona's location & inventory locked)"
                                    >
                                        <Clapperboard size={11} />
                                        <span>Cutaway</span>
                                    </button>
                                    <button
                                        type="button"
                                        onClick={() => setSkipStateUpdate((v) => !v)}
                                        className={clsx(
                                            'px-2 py-1 rounded-lg border transition-colors',
                                            skipStateUpdate
                                                ? 'bg-[var(--atelier-accent-soft)] border-[var(--atelier-accent)] text-[var(--atelier-accent)]'
                                                : 'bg-[var(--atelier-sunken)] border-[var(--atelier-border)] text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)]'
                                        )}
                                        title="Skip World Statekeeper extraction for this passage"
                                    >
                                        {skipStateUpdate ? 'Pure prose' : 'Live state'}
                                    </button>
                                    {message?.trim() && (
                                        <button
                                            type="button"
                                            disabled={submittingProse}
                                            onClick={() => handleSubmitProse('author')}
                                            data-testid="chronicle-add-passage-btn"
                                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-[var(--atelier-surface)] border border-[var(--atelier-border)] text-[var(--atelier-text)] hover:border-[var(--atelier-accent)] font-medium transition-colors disabled:opacity-40"
                                            title="Insert your passage into the Chronicle without generating an AI continuation"
                                        >
                                            <Plus size={11} /> Add only
                                        </button>
                                    )}
                                </div>
                            )}

                            {composerMode === 'direct' && (
                                <div className="flex flex-wrap items-center gap-1 text-2xs">
                                    <Clock size={11} className="text-[var(--atelier-text-muted)] shrink-0" />
                                    {[
                                        { mins: 0, label: 'Now' },
                                        { mins: 30, label: '+30m' },
                                        { mins: 120, label: '+2h' },
                                        { mins: 240, label: '+4h' },
                                    ].map(({ mins, label }) => (
                                        <button
                                            key={mins}
                                            type="button"
                                            onClick={() => setNarrativeSkipMins(mins)}
                                            className={clsx(
                                                'px-2 py-0.5 rounded-md transition-colors',
                                                narrativeSkipMins === mins
                                                    ? 'bg-[var(--atelier-accent-soft)] text-[var(--atelier-accent)] font-semibold'
                                                    : 'text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)]'
                                            )}
                                        >
                                            {label}
                                        </button>
                                    ))}
                                </div>
                            )}
                        </div>

                        {/* Cutaway location & cast picker (compact scroll row on mobile) */}
                        {composerMode === 'write' && isCutaway && (
                            <div
                                data-testid="chronicle-cutaway-bar"
                                className="rounded-xl border border-[color-mix(in_oklch,var(--atelier-warning)_30%,var(--atelier-border))] bg-[color-mix(in_oklch,var(--atelier-surface)_90%,var(--atelier-warning)_4%)] px-2.5 py-1.5 sm:px-3 sm:py-2 space-y-1.5 sm:space-y-2 text-2xs"
                            >
                                <div className="flex flex-wrap items-center gap-1.5 sm:gap-2">
                                    <span className="hidden sm:inline-flex items-center gap-1 font-semibold uppercase tracking-[0.12em] text-[var(--atelier-warning)]">
                                        <MapPin size={11} /> Cutaway Scene
                                    </span>
                                    <select
                                        value={cutawayLocationId}
                                        onChange={(e) => {
                                            setCutawayLocationId(e.target.value);
                                            const found = worldLocations.find((l) => l.id === e.target.value);
                                            if (found) setCutawayLocationLabel(found.name);
                                        }}
                                        aria-label="Cutaway location"
                                        className="h-7 max-w-[46%] sm:max-w-none rounded-lg bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] px-2 text-xs text-[var(--atelier-text)] focus:border-[var(--atelier-accent)] outline-none"
                                    >
                                        <option value="">Custom off-screen…</option>
                                        {worldLocations.map((loc) => (
                                            <option key={loc.id} value={loc.id}>{loc.name}</option>
                                        ))}
                                    </select>
                                    {!cutawayLocationId && (
                                        <input
                                            type="text"
                                            value={cutawayLocationLabel}
                                            onChange={(e) => setCutawayLocationLabel(e.target.value)}
                                            placeholder="Off-screen location…"
                                            aria-label="Custom cutaway location label"
                                            className="flex-1 min-w-[120px] h-7 rounded-lg bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] px-2 text-xs text-[var(--atelier-text)] outline-none focus:border-[var(--atelier-accent)]"
                                        />
                                    )}
                                </div>
                                {worldCast.length > 0 && (
                                    <div className="flex items-center gap-1.5 overflow-x-auto custom-scrollbar pb-0.5 sm:flex-wrap">
                                        <span className="inline-flex items-center gap-1 text-[var(--atelier-text-muted)] shrink-0">
                                            <Users size={11} /> Cast:
                                        </span>
                                        {worldCast.map((c) => {
                                            const picked = cutawayCharacterIds.includes(c.id);
                                            return (
                                                <button
                                                    key={c.id}
                                                    type="button"
                                                    onClick={() => toggleCutawayChar(c.id)}
                                                    className={clsx(
                                                        'shrink-0 px-2 py-0.5 rounded-full border transition-colors',
                                                        picked
                                                            ? 'bg-[var(--atelier-accent-soft)] border-[var(--atelier-accent)] text-[var(--atelier-accent)] font-medium'
                                                            : 'bg-[var(--atelier-sunken)] border-[var(--atelier-border)] text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)]'
                                                    )}
                                                >
                                                    {c.name}
                                                </button>
                                            );
                                        })}
                                    </div>
                                )}
                            </div>
                        )}

                        {/* Direct Mode: Chapter Divider & Director strip */}
                        {composerMode === 'direct' && (
                            <div
                                data-testid="chronicle-direct-bar"
                                className="rounded-xl bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] px-3 py-2 flex flex-wrap items-center gap-2 text-xs"
                            >
                                <BookMarked size={13} className="text-[var(--atelier-accent)] shrink-0" />
                                <input
                                    type="text"
                                    value={chapterTitleDraft}
                                    onChange={(e) => setChapterTitleDraft(e.target.value)}
                                    onKeyDown={(e) => {
                                        if (e.key === 'Enter') {
                                            e.preventDefault();
                                            handleInsertChapterDivider();
                                        }
                                    }}
                                    placeholder="New Chapter title (e.g. Chapter II — The Ash Gate)…"
                                    aria-label="Chapter divider title"
                                    className="flex-1 min-w-[180px] h-7 rounded-lg bg-[var(--atelier-surface)] border border-[var(--atelier-border)] px-2.5 text-xs text-[var(--atelier-text)] outline-none focus:border-[var(--atelier-accent)]"
                                />
                                <button
                                    type="button"
                                    disabled={insertingChapter || !chapterTitleDraft.trim()}
                                    onClick={handleInsertChapterDivider}
                                    data-testid="chronicle-insert-chapter-btn"
                                    className="inline-flex items-center gap-1 h-7 px-2.5 rounded-lg bg-[var(--atelier-accent-solid)] text-[var(--atelier-accent-text)] text-2xs font-semibold hover:brightness-110 disabled:opacity-40 transition-all whitespace-nowrap shrink-0 cursor-pointer"
                                >
                                    {insertingChapter ? <Loader2 size={11} className="animate-spin" /> : <Plus size={11} />}
                                    Insert Chapter
                                </button>
                            </div>
                        )}
                    </div>
                )}

                {/* Compact active-state status chip (only visible when non-default speaker or queued D20 roll is active) */}
                {activeChatId && (targetCharacterId || pendingFateRoll) && (
                    <div className="mb-1.5 flex items-center justify-between gap-2 text-2xs">
                        <div className="flex items-center gap-1.5 flex-wrap">
                            {pendingFateRoll && (
                                <button
                                    type="button"
                                    onClick={() => setPendingFateRoll?.(null)}
                                    data-testid="pending-fate-roll-chip"
                                    className={clsx(
                                        'inline-flex items-center gap-1 px-2 py-0.5 rounded-full transition-colors border',
                                        pendingFateRoll.outcome === 'Critical Failure!'
                                            ? 'bg-rose-500/20 border-rose-400/40 text-rose-100'
                                            : pendingFateRoll.outcome === 'Failure'
                                                ? 'bg-amber-500/20 border-amber-400/40 text-amber-100'
                                                : 'bg-emerald-500/20 border-emerald-400/40 text-emerald-100'
                                    )}
                                    title="Remove queued D20 roll"
                                >
                                    <Dices size={10} />
                                    <span>{pendingFateRoll.skill} d20={pendingFateRoll.roll} vs DC {pendingFateRoll.dc} · {pendingFateRoll.outcome}</span>
                                    <X size={10} className="opacity-70" />
                                </button>
                            )}
                            {playMode === 'narrative' && (
                                <button
                                    type="button"
                                    onClick={() => handleSwitchPlayMode('live')}
                                    className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-white/[0.06] hover:bg-white/[0.12] text-gray-200 transition-colors"
                                    title="Switch back to Dialogue mode"
                                >
                                    <BookOpen size={10} style={{ color: 'var(--world-accent, #a5b4fc)' }} />
                                    <span>Prose{narrativeSkipMins > 0 ? ` · +${narrativeSkipMins >= 60 ? `${narrativeSkipMins / 60}h` : `${narrativeSkipMins}m`}` : ''}</span>
                                    <X size={10} className="opacity-60" />
                                </button>
                            )}
                            {targetCharacterId && (() => {
                                const c = characters.find((char) => char.id === targetCharacterId);
                                return c ? (
                                    <button
                                        type="button"
                                        onClick={() => setTargetCharacterId('')}
                                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-white/[0.06] hover:bg-white/[0.12] text-gray-200 transition-colors"
                                        title="Clear speaker focus"
                                    >
                                        <span>→ {c.name}</span>
                                        <X size={10} className="opacity-60" />
                                    </button>
                                ) : null;
                            })()}
                        </div>
                    </div>
                )}

                {showLensChips && lensActionChips.length > 0 && (
                    <div className="mb-1.5 flex flex-wrap items-center gap-1.5">
                        {lensActionChips.map((chip, idx) => (
                            <button
                                key={`${chip.label}-${idx}`}
                                type="button"
                                onClick={() => {
                                    setMessage(chip.prompt || chip.label);
                                    setShowLensChips(false);
                                }}
                                className="px-2.5 py-1 rounded-full text-2xs bg-white/[0.05] hover:bg-white/[0.12] text-gray-100 transition-colors"
                                style={{ boxShadow: 'inset 0 0 0 1px var(--world-accent-border, rgba(255,255,255,0.12))' }}
                                title={chip.prompt}
                            >
                                {chip.label}
                            </button>
                        ))}
                    </div>
                )}

                <div className="relative">
                    <CommandPalette
                        message={message}
                        activeCommand={activeCommand}
                        onSelect={(c) => {
                            if (c.noArgs) {
                                setMessage('');
                                textareaRef.current?.blur();
                                if (c.cmd === '/suggest') handleSuggestClick();
                            } else {
                                setActiveCommand(c);
                                setMessage('');
                                textareaRef.current?.focus();
                            }
                        }}
                    />
                    <MentionPicker
                        textareaRef={textareaRef}
                        editorContent={message}
                        onSelect={handleSelectMention}
                        placement="top"
                    />
                    <input ref={fileInputRef} type="file" aria-label="Attach image" accept="image/*" onChange={handleAttachmentChange} className="sr-only" />
                    
                    <StreamingInput
                        textareaRef={textareaRef}
                        value={message}
                        onChange={handleTextChange}
                        onKeyDown={handleComposerKeyDown}
                        placeholder={
                            isGeneratingReply || submittingNarrative || submittingProse
                                ? 'AI is generating a reply...'
                                : activeCommand
                                    ? activeCommand.argPlaceholder
                                    : activeChatId
                                        ? (composerMode === 'write'
                                            ? (isCutaway
                                                ? 'Write an off-screen cutaway passage, or leave blank for AI to write the cutaway…'
                                                : 'Write a literary prose passage, or leave blank for AI to continue the Chronicle…')
                                            : composerMode === 'direct'
                                                ? 'Direct the next World Beat or leave blank to advance the timeline…'
                                                : 'Type a message...')
                                        : 'Select a chat to start...'
                        }
                        disabled={isGeneratingReply || sendMessageMutation.isPending || submittingNarrative || submittingProse || !activeChatId}
                        activeCommand={activeCommand}
                        onClearCommand={() => { setActiveCommand(null); setMessage(activeCommand.cmd + ' ' + message); }}
                        composerHeight={composerHeight}
                    />

                    {/* Left Button */}
                    <button
                        onClick={() => fileInputRef.current?.click()}
                        disabled={isUploading}
                        className="absolute left-2 sm:left-3 bottom-2.5 sm:bottom-3 p-1.5 sm:p-2 text-gray-400 hover:text-blue-400 transition-colors rounded-xl hover:bg-blue-500/10 disabled:opacity-50"
                        title="Attach image"
                    >
                        {isUploading ? <Loader2 size={18} className="animate-spin" /> : <Paperclip size={18} />}
                    </button>

                    {/* Right Buttons Group: Quick Instruments (Fate, Steer, Quick Tune, Suggest, Tools) + TokenMeter + Send */}
                    <div className="absolute right-2 sm:right-3 bottom-2.5 sm:bottom-3 flex items-center gap-1">
                        {/* Quick Action: Lens-Aware Action Chips */}
                        <button
                            type="button"
                            onClick={handleToggleLensChips}
                            disabled={!activeChatId}
                            className={clsx(
                                "hidden sm:inline-flex px-1.5 py-1 text-2xs font-medium transition-all rounded-lg",
                                showLensChips
                                    ? "text-cyan-200 bg-cyan-500/20 border border-cyan-400/35"
                                    : "text-gray-400 hover:text-cyan-300 hover:bg-cyan-500/10 disabled:opacity-40"
                            )}
                            title="Toggle lens-aware action suggestions"
                            aria-label="Action Suggestions"
                        >
                            Choices
                        </button>

                        {/* Quick Action: Fate / D20 Check */}
                        <button
                            type="button"
                            onClick={() => { setShowMoreTools(false); setShowFateMenu((v) => !v); }}
                            disabled={!activeChatId}
                            className={clsx(
                                "hidden sm:inline-flex p-1.5 sm:p-2 transition-all rounded-xl",
                                showFateMenu
                                    ? "text-amber-200 bg-amber-500/20 border border-amber-500/35"
                                    : "text-gray-400 hover:text-amber-300 hover:bg-amber-500/10 disabled:opacity-40"
                            )}
                            title="Fate / D20 Skill Check"
                            aria-label="Fate D20 Skill Check"
                        >
                            <Dices size={15} />
                        </button>

                        {/* Quick Action: Steer Turn */}
                        <button
                            type="button"
                            onClick={() => { setShowMoreTools(false); setShowSteerBar((v) => !v); }}
                            disabled={!activeChatId}
                            className={clsx(
                                "hidden md:inline-flex p-1.5 sm:p-2 transition-all rounded-xl",
                                (showSteerBar || turnDirective)
                                    ? "text-purple-200 bg-purple-500/20 border border-purple-500/35"
                                    : "text-gray-400 hover:text-purple-300 hover:bg-purple-500/10 disabled:opacity-40"
                            )}
                            title="Steer Next Turn"
                            aria-label="Steer Next Turn"
                        >
                            <Target size={15} />
                        </button>

                        {/* Quick Tune Sliders & Director Mode Popover (desktop; mobile uses Scene Controls) */}
                        <div className="hidden sm:flex items-center gap-1">
                        {activeChatId && (
                            <QuickTunePopover
                                mode="chat"
                                temperature={activeChat?.temperature}
                                maxOutputTokens={activeChat?.max_output_tokens}
                                tension={snapshot.scene_tension ?? 2}
                                directorEnabled={activeChat?.director_enabled !== false}
                                directorMode={activeChat?.director_mode || 'steered'}
                                maxAutonomousTurns={activeChat?.max_autonomous_turns ?? 2}
                                onUpdate={(patch) => handleChatUpdate?.(patch)}
                                onUpdateTension={(val) => handleChatUpdate?.({
                                    state_snapshot: { ...snapshot, scene_tension: val },
                                })}
                                onOpenFullSettings={onOpenFullSettings}
                                placement="top"
                            />
                        )}

                        {/* Quick Action: Auto-Suggest Reply */}
                        <button
                            type="button"
                            onClick={handleSuggestClick}
                            disabled={!activeChatId || suggestReplyMutation.isPending || suggestJobId}
                            className={clsx(
                                "p-1.5 sm:p-2 transition-all rounded-xl",
                                (suggestReplyMutation.isPending || suggestJobId)
                                    ? "text-blue-400 bg-blue-500/10 cursor-not-allowed"
                                    : (activeChatId ? "text-blue-400 hover:text-white hover:bg-blue-600/50" : "text-gray-600 cursor-not-allowed")
                            )}
                            title="Auto-suggest reply"
                            aria-label="Auto-suggest reply"
                        >
                            {(suggestReplyMutation.isPending || suggestJobId) 
                                ? <Loader2 size={16} className="animate-spin" />
                                : <Sparkles size={16} />}
                        </button>
                        </div>

                        {/* Unified Story & Roleplay Tools Menu Trigger */}
                        <button
                            type="button"
                            onClick={() => setShowMoreTools(v => !v)}
                            className={clsx(
                                "no-touch-padding relative w-9 h-9 inline-flex items-center justify-center shrink-0 transition-all rounded-xl",
                                (showMoreTools || turnDirective || showSteerBar || showFateMenu)
                                    ? "text-purple-300 bg-purple-500/20 shadow-[0_0_10px_rgba(168,85,247,0.25)] border border-purple-500/30"
                                    : (agenticMode || narrateMode)
                                        ? "text-purple-400 hover:text-purple-300 hover:bg-purple-500/10"
                                        : "text-gray-400 hover:text-white hover:bg-white/10"
                            )}
                            title="Story & Roleplay Tools"
                            aria-label="Story & Roleplay Tools"
                        >
                            <Wand2 size={16} />
                            {(turnDirective || agenticMode || narrateMode) && (
                                <span className="absolute top-1.5 right-1.5 w-1.5 h-1.5 rounded-full bg-purple-400 ring-1 ring-gray-950 animate-pulse" />
                            )}
                        </button>

                        {/* Unified Categorized Action Menu Popover */}
                        {showMoreTools && (
                            <>
                                <button
                                    type="button"
                                    aria-label="Close tools menu"
                                    className="fixed inset-0 z-40 cursor-default"
                                    onClick={() => setShowMoreTools(false)}
                                />
                                <div className="absolute bottom-full right-0 mb-2.5 w-72 sm:w-80 bg-gray-900/95 backdrop-blur-xl border border-gray-700/60 rounded-2xl shadow-2xl overflow-hidden z-50 animate-in fade-in slide-in-from-bottom-2 text-xs">
                                    <div className="flex items-center justify-between px-3.5 py-2.5 bg-gray-800/40 border-b border-gray-700/50">
                                        <span className="font-semibold text-gray-300 text-3xs uppercase tracking-wider flex items-center gap-1.5">
                                            <Wand2 size={12} className="text-purple-400" />
                                            Scene Controls
                                        </span>
                                        <button
                                            type="button"
                                            onClick={() => setShowMoreTools(false)}
                                            className="text-gray-500 hover:text-white p-0.5 rounded transition-colors"
                                            aria-label="Close tools menu"
                                        >
                                            <X size={13} />
                                        </button>
                                    </div>
                                    {activeChatId && (
                                        <div className="px-3.5 py-2.5 space-y-2 border-b border-white/[0.06] bg-white/[0.02]">
                                            <div className="grid grid-cols-2 gap-1 bg-black/30 rounded-lg p-0.5">
                                                <button
                                                    type="button"
                                                    data-testid="play-mode-live"
                                                    onClick={() => handleSwitchPlayMode('live')}
                                                    className={clsx(
                                                        'inline-flex items-center justify-center gap-1.5 py-1 rounded-md text-2xs font-medium transition-colors',
                                                        playMode === 'live' ? 'bg-white/15 text-white' : 'text-gray-400 hover:text-gray-200'
                                                    )}
                                                >
                                                    <MessageSquare size={11} /> Dialogue
                                                </button>
                                                <button
                                                    type="button"
                                                    data-testid="play-mode-narrative"
                                                    onClick={() => handleSwitchPlayMode('narrative')}
                                                    className={clsx(
                                                        'inline-flex items-center justify-center gap-1.5 py-1 rounded-md text-2xs font-medium transition-colors',
                                                        playMode === 'narrative' ? 'bg-white/15 text-white' : 'text-gray-400 hover:text-gray-200'
                                                    )}
                                                >
                                                    <BookOpen size={11} /> Prose
                                                </button>
                                            </div>
                                            {playMode === 'narrative' && (
                                                <div className="flex items-center gap-1 text-2xs">
                                                    <Clock size={11} className="text-gray-400 shrink-0" />
                                                    {[
                                                        { mins: 0, label: 'Now' },
                                                        { mins: 30, label: '+30m' },
                                                        { mins: 120, label: '+2h' },
                                                        { mins: 240, label: '+4h' },
                                                    ].map(({ mins, label }) => (
                                                        <button
                                                            key={mins}
                                                            type="button"
                                                            onClick={() => setNarrativeSkipMins(mins)}
                                                            className={clsx(
                                                                'flex-1 py-0.5 rounded-md text-center transition-colors',
                                                                narrativeSkipMins === mins ? 'bg-white/15 text-white font-semibold' : 'text-gray-400 hover:bg-white/5 hover:text-gray-200'
                                                            )}
                                                        >
                                                            {label}
                                                        </button>
                                                    ))}
                                                </div>
                                            )}
                                            {activeChat?.additional_character_ids?.length > 0 && (
                                                <div className="flex items-center gap-2 pt-0.5">
                                                    <span className="text-2xs text-gray-400 shrink-0">Speaker</span>
                                                    <select
                                                        value={targetCharacterId}
                                                        onChange={(e) => setTargetCharacterId(e.target.value)}
                                                        className="flex-1 min-w-0 bg-black/35 border border-white/10 rounded-md px-2 py-1 text-2xs text-gray-200 focus:outline-none"
                                                    >
                                                        <option value="">{(() => {
                                                            const primary = activeChat.character_id ? characters.find(c => c.id === activeChat.character_id) : null;
                                                            if (!primary) return 'Narrator / World';
                                                            if (['entity', 'interface', 'object', 'place', 'setting'].includes(primary.presence_kind)) {
                                                                return `Narrator (${primary.name})`;
                                                            }
                                                            return primary.name;
                                                        })()}</option>
                                                        {activeChat.additional_character_ids.map(id => {
                                                            const c = characters.find(char => char.id === id);
                                                            return c ? <option key={c.id} value={c.id}>{c.name}</option> : null;
                                                        })}
                                                    </select>
                                                </div>
                                            )}
                                        </div>
                                    )}

                                    <div className="p-2 space-y-2.5 max-h-[75vh] overflow-y-auto custom-scrollbar">
                                        {/* Section 1: Visuals & Media */}
                                        <div>
                                            <div className="px-2 py-0.5 text-3xs font-bold text-gray-500 uppercase tracking-wider">
                                                Visuals & Media
                                            </div>
                                            <div className="grid grid-cols-2 gap-1.5 mt-1">
                                                <button
                                                    type="button"
                                                    onClick={() => { setShowMoreTools(false); handleGenerateScene(); }}
                                                    disabled={isGeneratingScene || !activeChatId}
                                                    className="flex items-center gap-2 p-2 rounded-xl bg-white/5 hover:bg-green-500/10 border border-transparent hover:border-green-500/20 text-gray-200 hover:text-green-300 transition-colors disabled:opacity-50 text-left"
                                                >
                                                    {isGeneratingScene ? <Loader2 size={15} className="text-green-400 animate-spin shrink-0" /> : <ImageIcon size={15} className="text-green-400 shrink-0" />}
                                                    <div className="min-w-0">
                                                        <div className="text-xs font-medium truncate">Scene</div>
                                                        <div className="text-3xs text-gray-500 truncate">Backdrop image</div>
                                                    </div>
                                                </button>
                                                <button
                                                    type="button"
                                                    onClick={() => { setShowMoreTools(false); handleIllustrate(); }}
                                                    disabled={illustrateMutation.isPending || !activeChatId}
                                                    className="flex items-center gap-2 p-2 rounded-xl bg-white/5 hover:bg-pink-500/10 border border-transparent hover:border-pink-500/20 text-gray-200 hover:text-pink-300 transition-colors disabled:opacity-50 text-left"
                                                >
                                                    {illustrateMutation.isPending ? <Loader2 size={15} className="text-pink-400 animate-spin shrink-0" /> : <Palette size={15} className="text-pink-400 shrink-0" />}
                                                    <div className="min-w-0">
                                                        <div className="text-xs font-medium truncate">Illustrate</div>
                                                        <div className="text-3xs text-gray-500 truncate">Draw moment</div>
                                                    </div>
                                                </button>
                                            </div>
                                        </div>

                                        {/* Section 2: Director & Roleplay Mechanics */}
                                        <div>
                                            <div className="px-2 py-0.5 text-3xs font-bold text-gray-500 uppercase tracking-wider">
                                                Director & Mechanics
                                            </div>
                                            <div className="grid grid-cols-2 gap-1.5 mt-1">
                                                <button
                                                    type="button"
                                                    onClick={() => { setShowMoreTools(false); setShowSteerBar(true); }}
                                                    className={clsx(
                                                        "flex items-center gap-2 p-2 rounded-xl border text-left transition-colors",
                                                        turnDirective || showSteerBar
                                                            ? "bg-purple-500/15 border-purple-500/30 text-purple-200"
                                                            : "bg-white/5 border-transparent hover:bg-purple-500/10 hover:border-purple-500/20 text-gray-200 hover:text-purple-300"
                                                    )}
                                                >
                                                    <Target size={15} className="text-purple-400 shrink-0" />
                                                    <div className="min-w-0">
                                                        <div className="text-xs font-medium truncate flex items-center justify-between">
                                                            <span>Steer Turn</span>
                                                            {turnDirective && <span className="w-1.5 h-1.5 rounded-full bg-purple-400" />}
                                                        </div>
                                                        <div className="text-3xs text-gray-500 truncate">Inject directive</div>
                                                    </div>
                                                </button>
                                                <button
                                                    type="button"
                                                    onClick={() => { setShowMoreTools(false); setShowFateMenu(true); }}
                                                    className={clsx(
                                                        "flex items-center gap-2 p-2 rounded-xl border text-left transition-colors",
                                                        showFateMenu
                                                            ? "bg-amber-500/15 border-amber-500/30 text-amber-200"
                                                            : "bg-white/5 border-transparent hover:bg-amber-500/10 hover:border-amber-500/20 text-gray-200 hover:text-amber-300"
                                                    )}
                                                >
                                                    <Dices size={15} className="text-amber-400 shrink-0" />
                                                    <div className="min-w-0">
                                                        <div className="text-xs font-medium truncate">Fate / D20</div>
                                                        <div className="text-3xs text-gray-500 truncate">Skill & DC check</div>
                                                    </div>
                                                </button>
                                            </div>
                                        </div>

                                        {/* Section 3: Player Co-Pilot */}
                                        <div>
                                            <div className="px-2 py-0.5 text-3xs font-bold text-gray-500 uppercase tracking-wider">
                                                Player Co-Pilot
                                            </div>
                                            <div className="grid grid-cols-2 gap-1.5 mt-1">
                                                <button
                                                    type="button"
                                                    onClick={() => { setShowMoreTools(false); handleSuggestClick(); }}
                                                    disabled={!activeChatId || suggestReplyMutation.isPending || suggestJobId}
                                                    className="flex items-center gap-2 p-2 rounded-xl bg-white/5 hover:bg-blue-500/10 border border-transparent hover:border-blue-500/20 text-gray-200 hover:text-blue-300 transition-colors disabled:opacity-50 text-left"
                                                >
                                                    {(suggestReplyMutation.isPending || suggestJobId)
                                                        ? <Loader2 size={15} className="text-blue-400 animate-spin shrink-0" />
                                                        : <Sparkles size={15} className="text-blue-400 shrink-0" />}
                                                    <div className="min-w-0">
                                                        <div className="text-xs font-medium truncate">Suggest</div>
                                                        <div className="text-3xs text-gray-500 truncate">AI reply draft</div>
                                                    </div>
                                                </button>
                                                <button
                                                    type="button"
                                                    onClick={() => { setShowMoreTools(false); handleImpersonate(); }}
                                                    disabled={!activeChatId || impersonateMutation.isPending}
                                                    className="flex items-center gap-2 p-2 rounded-xl bg-white/5 hover:bg-purple-500/10 border border-transparent hover:border-purple-500/20 text-gray-200 hover:text-purple-300 transition-colors disabled:opacity-50 text-left"
                                                >
                                                    {impersonateMutation.isPending
                                                        ? <Loader2 size={15} className="text-purple-400 animate-spin shrink-0" />
                                                        : <Ghost size={15} className="text-purple-400 shrink-0" />}
                                                    <div className="min-w-0">
                                                        <div className="text-xs font-medium truncate">Impersonate</div>
                                                        <div className="text-3xs text-gray-500 truncate">Speak as you</div>
                                                    </div>
                                                </button>
                                            </div>
                                        </div>

                                        {/* Section 4: Engine Modes */}
                                        <div className="pt-1.5 border-t border-white/5">
                                            <div className="px-2 py-0.5 text-3xs font-bold text-gray-500 uppercase tracking-wider">
                                                Engine Modes
                                            </div>
                                            <div className="space-y-1.5 mt-1">
                                                <button
                                                    type="button"
                                                    onClick={() => setAgenticMode(!agenticMode)}
                                                    className={clsx(
                                                        "w-full flex items-center justify-between p-2 rounded-xl border text-left transition-colors",
                                                        agenticMode
                                                            ? "bg-purple-500/15 border-purple-500/30 text-purple-200"
                                                            : "bg-white/5 border-transparent hover:bg-white/10 text-gray-300"
                                                    )}
                                                >
                                                    <div className="flex items-center gap-2">
                                                        <Wand2 size={14} className={agenticMode ? "text-purple-400" : "text-gray-500"} />
                                                        <div>
                                                            <div className="text-xs font-medium">Autonomous Agentic</div>
                                                            <div className="text-3xs text-gray-500">Autonomous tool chaining & visual generation</div>
                                                        </div>
                                                    </div>
                                                    <span className={clsx(
                                                        "px-1.5 py-0.5 rounded text-3xs font-bold uppercase tracking-wider",
                                                        agenticMode ? "bg-purple-500/30 text-purple-300" : "bg-white/5 text-gray-500"
                                                    )}>
                                                        {agenticMode ? 'ON' : 'OFF'}
                                                    </span>
                                                </button>
                                                <button
                                                    type="button"
                                                    onClick={() => setNarrateMode(!narrateMode)}
                                                    className={clsx(
                                                        "w-full flex items-center justify-between p-2 rounded-xl border text-left transition-colors",
                                                        narrateMode
                                                            ? "bg-purple-500/15 border-purple-500/30 text-purple-200"
                                                            : "bg-white/5 border-transparent hover:bg-white/10 text-gray-300"
                                                    )}
                                                >
                                                    <div className="flex items-center gap-2">
                                                        <BookOpen size={14} className={narrateMode ? "text-purple-400" : "text-gray-500"} />
                                                        <div>
                                                            <div className="text-xs font-medium">Scene Narrator</div>
                                                            <div className="text-3xs text-gray-500">Enforce 3rd-person story narration</div>
                                                        </div>
                                                    </div>
                                                    <span className={clsx(
                                                        "px-1.5 py-0.5 rounded text-3xs font-bold uppercase tracking-wider",
                                                        narrateMode ? "bg-purple-500/30 text-purple-300" : "bg-white/5 text-gray-500"
                                                    )}>
                                                        {narrateMode ? 'ON' : 'OFF'}
                                                    </span>
                                                </button>
                                            </div>
                                        </div>
                                    </div>
                                </div>
                            </>
                        )}

                        {/* Fate / Skill Check Gate Popover */}
                        {showFateMenu && (
                            <>
                                <div
                                    className="fixed inset-0 z-40"
                                    onClick={() => setShowFateMenu(false)}
                                    aria-hidden="true"
                                />
                                <div className="absolute bottom-full right-0 mb-3 w-80 bg-gray-900/95 backdrop-blur-xl border border-amber-500/30 rounded-2xl shadow-2xl p-3 z-50 animate-in fade-in slide-in-from-bottom-2 text-xs">
                                    <div className="flex items-center justify-between pb-2 border-b border-white/10 mb-2">
                                        <span className="font-bold text-amber-300 flex items-center gap-1.5 uppercase tracking-wider text-3xs">
                                            <Dices size={14} className="text-amber-400" />
                                            Fate / Skill Check Gate
                                        </span>
                                        <button
                                            type="button"
                                            onClick={() => setShowFateMenu(false)}
                                            className="text-gray-500 hover:text-white p-0.5 rounded"
                                        >
                                            ✕
                                        </button>
                                    </div>
                                    <div className="space-y-2.5">
                                        <div>
                                            <label className="text-3xs font-semibold text-gray-400 uppercase tracking-wider block mb-1">
                                                Tested Skill / Attribute
                                            </label>
                                            <select
                                                value={fateSkill}
                                                onChange={(e) => setFateSkill(e.target.value)}
                                                className="w-full bg-gray-800 border border-white/10 rounded-lg px-2.5 py-1.5 text-xs text-gray-200 focus:outline-none focus:border-amber-500"
                                            >
                                                {['Persuasion', 'Athletics', 'Stealth', 'Arcana', 'Perception', 'Deception', 'Insight', 'Survival', 'Luck / Fate'].map(s => (
                                                    <option key={s} value={s}>{s}</option>
                                                ))}
                                            </select>
                                        </div>
                                        <div>
                                            <div className="flex items-center justify-between mb-1">
                                                <label htmlFor="fate-dc-slider" className="text-3xs font-semibold text-gray-400 uppercase tracking-wider">
                                                    Difficulty Class (DC)
                                                </label>
                                                <span className="text-amber-300 font-mono font-bold text-xs">
                                                    DC {fateDifficulty}
                                                </span>
                                            </div>
                                            <input
                                                id="fate-dc-slider"
                                                type="range"
                                                min={5}
                                                max={25}
                                                step={1}
                                                value={fateDifficulty}
                                                onChange={(e) => setFateDifficulty(parseInt(e.target.value, 10))}
                                                className="w-full accent-amber-400 cursor-pointer mb-2"
                                            />
                                            <div className="grid grid-cols-5 gap-1">
                                                {[
                                                    { dc: 10, label: '10 Easy' },
                                                    { dc: 13, label: '13 Med' },
                                                    { dc: 15, label: '15 Hard' },
                                                    { dc: 18, label: '18 V.Hard' },
                                                    { dc: 20, label: '20 Ext' },
                                                ].map(({ dc, label }) => (
                                                    <button
                                                        key={dc}
                                                        type="button"
                                                        onClick={() => setFateDifficulty(dc)}
                                                        className={clsx(
                                                            "py-1 px-0.5 rounded text-3xs font-semibold border transition-colors text-center",
                                                            fateDifficulty === dc
                                                                ? "bg-amber-500/20 border-amber-500/40 text-amber-300"
                                                                : "bg-gray-800/60 border-white/5 text-gray-400 hover:text-white"
                                                        )}
                                                    >
                                                        {label}
                                                    </button>
                                                ))}
                                            </div>
                                        </div>
                                        <div className="pt-2 border-t border-white/5 grid grid-cols-2 gap-2">
                                            <button
                                                type="button"
                                                onClick={handleRollFate}
                                                className="flex items-center justify-center gap-1.5 py-1.5 px-2 rounded-xl bg-amber-500/20 hover:bg-amber-500/30 border border-amber-500/40 text-amber-200 font-semibold text-xs transition-colors"
                                                title="Roll d20 now and insert outcome into your message"
                                            >
                                                <Dices size={14} />
                                                <span>Roll d20 Now</span>
                                            </button>
                                            <button
                                                type="button"
                                                onClick={handleInsertFateGate}
                                                className="flex items-center justify-center gap-1.5 py-1.5 px-2 rounded-xl bg-purple-500/20 hover:bg-purple-500/30 border border-purple-500/40 text-purple-200 font-semibold text-xs transition-colors"
                                                title="Enforce a Fate Check for AI on next response"
                                            >
                                                <Shield size={14} />
                                                <span>Set Gate</span>
                                            </button>
                                        </div>
                                    </div>
                                </div>
                            </>
                        )}
                        
                        <div className="flex items-center">
                            <TokenMeter text={message} />
                            {isGeneratingReply ? (
                                <button
                                    onClick={handleCancelStreaming}
                                    aria-label="Stop generation"
                                    title="Stop generation"
                                    className="p-1.5 sm:p-2 transition-all rounded-xl bg-red-600/80 hover:bg-red-500 text-white shadow-[0_0_12px_rgba(239,68,68,0.4)] hover:scale-105 flex items-center justify-center animate-pulse"
                                >
                                    <Square size={16} fill="currentColor" />
                                </button>
                            ) : (
                                <button
                                    onClick={handleComposerSubmit}
                                    disabled={
                                        composerMode === 'write'
                                            ? submittingProse
                                            : composerMode === 'direct'
                                                ? submittingNarrative
                                                : !canSend
                                    }
                                    aria-label={
                                        composerMode === 'write'
                                            ? (message?.trim() ? 'Author prose and continue' : 'Continue prose')
                                            : composerMode === 'direct'
                                                ? 'Advance narrative beat'
                                                : 'Send message'
                                    }
                                    className={clsx(
                                        "p-1.5 sm:p-2 transition-all rounded-xl",
                                        composerMode === 'write'
                                            ? "bg-[var(--atelier-accent-solid)] text-[var(--atelier-accent-text)] hover:brightness-110 hover:scale-105"
                                            : composerMode === 'direct'
                                                ? "bg-purple-600 text-white shadow-[0_0_12px_rgba(147,51,234,0.4)] hover:bg-purple-500 hover:scale-105"
                                                : canSend
                                                    ? "bg-blue-600 text-white shadow-[0_0_12px_rgba(37,99,235,0.4)] hover:bg-blue-500 hover:scale-105"
                                                    : "bg-gray-800 text-gray-500 cursor-not-allowed"
                                    )}
                                >
                                    {(sendMessageMutation.isPending || submittingNarrative || submittingProse)
                                        ? <Loader2 size={16} className="animate-spin" />
                                        : composerMode === 'write'
                                            ? <Feather size={16} />
                                            : composerMode === 'direct'
                                                ? <BookOpen size={16} />
                                                : <Send size={16} className={canSend ? "translate-x-0.5 -translate-y-0.5" : ""} />
                                    }
                                </button>
                            )}
                        </div>
                    </div>
                </div>
                <div className="mt-1.5 hidden sm:flex items-center justify-between px-1 text-xs text-gray-600">
                    <span><kbd className="font-mono bg-gray-800 px-1 py-0.5 rounded border border-gray-700 text-gray-500">Enter</kbd> to send · <kbd className="font-mono bg-gray-800 px-1 py-0.5 rounded border border-gray-700 text-gray-500">Shift+Enter</kbd> for newline</span>
                    <span className="flex items-center gap-2">
                        {narrateMode && (
                            <span className="text-purple-400">📖 Narrate</span>
                        )}
                        <span className={clsx("transition-colors", agenticMode ? "text-purple-400" : "text-gray-600")}>
                            {agenticMode ? '⚡ Agentic' : 'Standard'}
                        </span>
                    </span>
                </div>
            </div>
        </div>
    );
}
