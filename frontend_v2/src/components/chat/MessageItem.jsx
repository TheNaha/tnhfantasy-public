import { memo, useState, useRef, useEffect } from 'react';
import clsx from 'clsx';
import {
    Activity, Check, ChevronLeft, ChevronRight, ChevronDown, Clock, Dices, Info, Loader2, MapPin,
    MessageSquare, Pencil, Pin, PinOff, RotateCcw, Undo2, Sparkles, Volume2, Trash2, ImageIcon
} from 'lucide-react';
import { thumbUrl, assetUrl } from '../../utils/assetUrl';
import { getAvatarUrl } from '../../hooks/useWorldVault';
import TavernMessage from './TavernMessage';
import MacroText from '../common/MacroText';
import ContextTracePanel from './ContextTracePanel';
import ChronicleProseCard from '../chronicle/ChronicleProseCard';
import ChapterDividerBanner from '../chronicle/ChapterDividerBanner';
import { useConfirmation } from '../../store/confirmationStore';

const MessageItem = memo(function MessageItem({ msg, directorOpen = false, linkedCharacter, activeChat, canRegenerate, onEdit, onDelete, onRegenerate, onContinue, onRollback, onPin, onSwipe, onGenerateSwipe, onAvatarClick, onGenerateTTS, onIllustrate, illustratePending = false, ttsEnabled = false, voices = [], chatTtsVoiceId, characterVoiceId, fontSize = 'md', onOpenFocusEditor, onContinueFromProse, onChronicleRefresh }) {
    const [editing, setEditing] = useState(false);
    const [draft, setDraft] = useState(msg.content);
    const [showTrace, setShowTrace] = useState(false);
    const [pulseExpanded, setPulseExpanded] = useState(false);
    const [voiceMenuOpen, setVoiceMenuOpen] = useState(false);
    const voiceBtnRef = useRef(null);
    const { confirm } = useConfirmation();

    useEffect(() => {
        const close = (e) => voiceMenuOpen && !voiceBtnRef.current?.contains(e.target) && setVoiceMenuOpen(false);
        document.addEventListener('mousedown', close);
        return () => document.removeEventListener('mousedown', close);
    }, [voiceMenuOpen]);

    const hasVoices = Array.isArray(voices) && voices.length > 0;
    const macroCtx = {
        char: linkedCharacter?.name || activeChat?.character_name || '',
        user: activeChat?.persona_name || 'User',
        persona: activeChat?.persona_description || '',
    };

    const meta = msg.message_metadata || {};
    const isChapterDivider = msg.kind === 'chapter_divider';
    const isProseEntry = msg.kind === 'prose' || String(msg.role || '').toLowerCase() === 'story';
    if (isChapterDivider) {
        return (
            <ChapterDividerBanner
                msg={msg}
                chatId={activeChat?.id}
                onUpdated={() => onChronicleRefresh?.()}
                onDeleted={() => onChronicleRefresh?.()}
            />
        );
    }
    if (isProseEntry && !editing) {
        return (
            <ChronicleProseCard
                msg={msg}
                chatId={activeChat?.id}
                fontSize={fontSize}
                onOpenFocusEditor={directorOpen ? onOpenFocusEditor : null}
                onContinueFromProse={onContinueFromProse}
                onIllustrate={onIllustrate}
                onGenerateTTS={onGenerateTTS}
                onDelete={directorOpen ? onDelete : null}
                onProseUpdated={() => onChronicleRefresh?.()}
                ttsEnabled={ttsEnabled}
            />
        );
    }
    const isNarrator = msg.kind === 'narrator' || meta.source === 'narrator';
    const isIdleSim = meta.source === 'idle_simulation' || meta.idle_simulation === true;
    // Which agent Laya routed this reply to. The backend has always written
    // it into the context trace; nothing in the chat UI read it, so the
    // routing was invisible in the transcript even though it decided who
    // spoke and with which prompt variant.
    const routedAgent = directorOpen ? meta.context_trace?.selected_agent : null;
    const alternates = meta.alternates || null;
    const activeIndex = meta.active_index ?? 0;
    const altCount = alternates ? alternates.length : 0;
    if (meta.source === 'world_state') {
        return (
            <div className="flex items-center gap-3 w-full max-w-full min-w-0 self-center my-1.5 select-none">
                <div className="flex-1 min-w-[16px] h-px bg-gradient-to-r from-transparent via-gray-600/50 to-transparent" />
                <div className="flex flex-wrap items-center justify-center gap-x-2 gap-y-1 max-w-[92%] sm:max-w-full px-3 py-1 rounded-2xl bg-gray-800/70 border border-gray-700/50 text-xs text-gray-400 tracking-wide text-center leading-snug break-words">
                    {meta.location && (
                        <span className="inline-flex items-center gap-1.5 min-w-0">
                            <MapPin size={10} className="text-amber-400 shrink-0" />
                            {meta.old_location && <span className="opacity-50">{meta.old_location} →</span>}
                            <span className="font-medium text-amber-100/90 break-words">{meta.location}</span>
                        </span>
                    )}
                    {meta.location && meta.time && <span className="opacity-40">·</span>}
                    {meta.time && (
                        <span className="inline-flex items-center gap-1.5">
                            <Clock size={10} className="text-sky-400 shrink-0" />
                            {meta.old_time && <span className="opacity-50">{meta.old_time} →</span>}
                            <span className="font-medium text-sky-100/90">{meta.time}</span>
                        </span>
                    )}
                </div>
                <div className="flex-1 min-w-[16px] h-px bg-gradient-to-r from-gray-600/50 via-transparent to-transparent" />
            </div>
        );
    }

    const saveEdit = () => {
        const trimmed = draft.trim();
        if (!trimmed) return;
        onEdit?.(msg.id, trimmed);
        setEditing(false);
    };

    if ((msg.role === 'system' || msg.kind === 'system') && meta.timeline_time_jump && !editing) {
        const cleanJump = String(msg.content || '')
            .replace(/^—\s*(?:time jump:\s*)?/i, '')
            .replace(/\s*—$/, '')
            .trim();
        return (
            <div className="w-full my-1.5 flex items-center gap-3 select-none" data-testid="timeline-time-jump">
                <div className="flex-1 h-px bg-gradient-to-r from-transparent via-white/[0.12] to-transparent" />
                <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-2xs text-gray-400/90 bg-white/[0.03]">
                    <Clock size={10} className="shrink-0 opacity-70" />
                    <span>{cleanJump || 'Time jump'}</span>
                </span>
                <div className="flex-1 h-px bg-gradient-to-r from-white/[0.12] via-transparent to-transparent" />
            </div>
        );
    }

    if (isNarrator && !editing) {
        const rawNarration = (msg.content || '').trim();
        const entryMode = meta.entry_mode || null;
        if (entryMode === 'narrative_steer') {
            return (
                <div className="w-full my-1.5 flex items-center justify-center">
                    <div className="inline-flex items-center gap-2 px-3 py-1 rounded-full bg-purple-500/10 border border-purple-400/25 text-xs text-purple-200/85 italic">
                        <Sparkles size={11} className="text-purple-300 shrink-0" />
                        <span>{rawNarration}</span>
                    </div>
                </div>
            );
        }
        if (entryMode === 'world_pulse') {
            const mins = Number(meta.minutes_elapsed || 0);
            const pulseSpan = mins >= 1440
                ? `${Math.floor(mins / 1440)}d${mins % 1440 ? ` ${Math.floor((mins % 1440) / 60)}h` : ''}`
                : mins >= 60
                    ? `${Math.floor(mins / 60)}h${mins % 60 ? ` ${mins % 60}m` : ''}`
                    : `${mins}m`;
            const isMajorPulse =
                (Array.isArray(meta.thread_updates) && meta.thread_updates.length > 0) ||
                /Escalated:/i.test(rawNarration || '');
            const compactClock = (() => {
                const fc = String(meta.formatted_clock || '');
                const dayMatch = fc.match(/(\d+)(?:st|nd|rd|th)?\s+([a-z]+)/i);
                const hhmmMatch = fc.match(/(\d{1,2}:\d{2})/);
                if (dayMatch) {
                    const noun = dayMatch[2].charAt(0).toUpperCase() + dayMatch[2].slice(1);
                    return `${noun} ${dayMatch[1]}${hhmmMatch ? ` · ${hhmmMatch[1]}` : ''}`;
                }
                return fc;
            })();
            const showBody = isMajorPulse || pulseExpanded;
            return (
                <div className="w-full my-1.5 group/message">
                    <div className="flex items-center gap-3 select-none">
                        <div className="flex-1 h-px bg-gradient-to-r from-transparent via-white/[0.12] to-transparent" />
                        <button
                            type="button"
                            onClick={() => setPulseExpanded((v) => !v)}
                            className={clsx(
                                'inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-2xs transition-colors',
                                isMajorPulse
                                    ? 'text-amber-200/90 bg-amber-500/10 hover:bg-amber-500/20'
                                    : 'text-gray-400/85 hover:text-gray-200 hover:bg-white/[0.04]'
                            )}
                            title={showBody ? 'Collapse time marker' : 'Expand world chronicle'}
                        >
                            <Clock size={10} className="shrink-0 opacity-75" />
                            <span>
                                {mins > 0 ? `${pulseSpan} passes` : 'Time passes'}
                                {compactClock ? ` · ${compactClock}` : ''}
                                {isMajorPulse ? ' · Shift' : ''}
                            </span>
                            <ChevronDown
                                size={10}
                                className={clsx('transition-transform opacity-60', showBody && 'rotate-180')}
                            />
                        </button>
                        <div className="flex-1 h-px bg-gradient-to-r from-white/[0.12] via-transparent to-transparent" />
                    </div>
                    {showBody && (
                        <div className={clsx(
                            'mt-2 rounded-2xl backdrop-blur-sm px-5 py-3 text-sm leading-relaxed transition-colors',
                            isMajorPulse
                                ? 'bg-amber-500/[0.06] text-amber-50/90'
                                : 'bg-white/[0.03] text-gray-200/90'
                        )}>
                            {meta.formatted_clock && (
                                <div className="text-2xs font-medium text-gray-400 mb-1">
                                    {meta.formatted_clock}
                                </div>
                            )}
                            <TavernMessage content={rawNarration} macroCtx={macroCtx} variant="narrator" fontSize={fontSize} />
                            <div hidden={!directorOpen} className="flex items-center justify-end gap-1 mt-1.5 opacity-0 group-hover/message:opacity-100 transition-opacity">
                                {onRollback && (
                                    <button
                                        type="button"
                                        onClick={() => onRollback(msg.id)}
                                        className="p-1 rounded-md text-gray-500 hover:text-white hover:bg-white/5"
                                        title="Rewind timeline to this pulse"
                                    >
                                        <Undo2 size={11} />
                                    </button>
                                )}
                                <button
                                    type="button"
                                    onClick={() => onDelete?.(msg.id)}
                                    className="p-1 rounded-md text-gray-500 hover:text-red-400 hover:bg-white/5"
                                    title="Delete chronicle"
                                >
                                    <Trash2 size={11} />
                                </button>
                            </div>
                        </div>
                    )}
                </div>
            );
        }
        const isNarrativeBeat = entryMode === 'narrative_beat';
        const isShortBeat = !isNarrativeBeat && rawNarration.length <= 320 && !rawNarration.includes('\n\n');
        return (
            <div className="w-full my-2.5 group/message">
                <div className="flex items-center gap-3 mb-1.5 select-none">
                    <div className="flex-1 h-px bg-gradient-to-r from-transparent via-amber-400/35 to-transparent" />
                    <span className="text-2xs font-semibold uppercase tracking-[0.2em] text-amber-300/80">
                        {isNarrativeBeat ? '✦ Narrative Mode' : '✦ Scene'}
                    </span>
                    <div className="flex-1 h-px bg-gradient-to-r from-amber-400/35 via-transparent to-transparent" />
                </div>
                <div className={clsx(
                    "rounded-2xl backdrop-blur-md px-5 sm:px-6 py-4 shadow-lg",
                    isNarrativeBeat
                        ? "bg-[#13111C]/75 border border-purple-400/25 text-gray-100 font-serif leading-relaxed"
                        : "bg-amber-950/25 border border-amber-400/20 text-amber-100/90",
                    isShortBeat ? "text-center italic" : "text-left"
                )}>
                    <TavernMessage content={rawNarration} macroCtx={macroCtx} variant="narrator" fontSize={fontSize} />
                </div>
                <div hidden={!directorOpen} className="flex items-center justify-center gap-1 mt-1 opacity-0 group-hover/message:opacity-100 transition-opacity">
                    {onRollback && (
                        <button
                            type="button"
                            onClick={() => onRollback(msg.id)}
                            className="p-1 rounded-md text-gray-500 hover:text-cyan-300 hover:bg-white/5"
                            title="Rewind timeline here"
                        >
                            <Undo2 size={11} />
                        </button>
                    )}
                    <button
                        type="button"
                        onClick={() => { setDraft(msg.content); setEditing(true); }}
                        className="p-1 rounded-md text-gray-500 hover:text-amber-300 hover:bg-white/5"
                        title="Edit narration"
                    >
                        <Pencil size={11} />
                    </button>
                    <button
                        type="button"
                        onClick={() => onDelete?.(msg.id)}
                        className="p-1 rounded-md text-gray-500 hover:text-red-400 hover:bg-white/5"
                        title="Delete narration"
                    >
                        <Trash2 size={11} />
                    </button>
                </div>
            </div>
        );
    }

    return (
        <div className={clsx(
            "flex gap-2.5 sm:gap-3 max-w-[94%] sm:max-w-[92%] group/message",
            msg.role === 'user' ? "self-end flex-row-reverse" : "self-start flex-row"
        )}>
            {msg.role !== 'user' && msg.role !== 'system' && (
                <button
                    type="button"
                    aria-label={linkedCharacter?.name ? `View ${linkedCharacter.name}'s avatar` : 'Character avatar'}
                    onClick={() => linkedCharacter?.avatar_path && onAvatarClick?.(getAvatarUrl(linkedCharacter.id))}
                    className={clsx(
                        "w-7 h-7 sm:w-8 sm:h-8 rounded-full bg-gradient-to-br from-blue-500/20 to-purple-500/20 border border-white/10 flex items-center justify-center shrink-0 overflow-hidden self-end",
                        linkedCharacter?.avatar_path && "cursor-pointer hover:border-blue-500/50 transition-colors"
                    )}
                >
                    {linkedCharacter?.avatar_path
                        ? <img src={getAvatarUrl(linkedCharacter.id)} alt="" className="w-full h-full object-cover" />
                        : <MessageSquare className="text-blue-400" size={12} />
                    }
                </button>
            )}
            <div className="flex flex-col max-w-full">
                <div className={clsx("text-xs mb-1", msg.role === 'user' ? "text-gray-500 text-right" : "text-gray-400")}>
                    {msg.role === 'user'
                        ? (activeChat?.persona_name || 'You')
                        : isNarrator
                            ? '✦ Narrator'
                        : msg.role === 'system'
                            ? '✦ System'
                        : (linkedCharacter?.name || 'AI')}
                    {msg.kind === 'image' && msg.image_path && (
                        <span className="ml-1.5 text-pink-400/80">· 🖼️ Image</span>
                    )}
                    {msg.kind === 'tool' && (
                        <span className="ml-1.5 text-purple-400/80">· 🔧 Tool</span>
                    )}
                    {isIdleSim && (
                        <span className="ml-1.5 text-amber-400/80">· 💤 Idle sim</span>
                    )}
                    {routedAgent && (
                        <span
                            className="ml-2 inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full bg-cyan-500/10 border border-cyan-500/20 text-cyan-300/90 text-3xs font-mono"
                            title={`Laya routed this reply to: ${routedAgent}`}
                        >
                            <span>⇢</span>
                            <span className="truncate max-w-[110px]">{routedAgent}</span>
                        </span>
                    )}
                    {directorOpen && (meta.context_trace?.user_directive || meta.directive) && (
                        <span
                            className="ml-2 inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full bg-purple-500/10 border border-purple-500/20 text-purple-300/90 text-3xs font-mono"
                            title={`Turn Directive: "${meta.context_trace?.user_directive || meta.directive}"`}
                        >
                            <span>🎯</span>
                            <span className="truncate max-w-[110px]">{meta.context_trace?.user_directive || meta.directive}</span>
                        </span>
                    )}
                </div>
                {editing ? (
                    <div className="flex flex-col gap-2">
                        <textarea
                            value={draft}
                            onChange={(e) => setDraft(e.target.value)}
                            onKeyDown={(e) => {
                                if (e.key === 'Enter' && !e.shiftKey) {
                                    e.preventDefault();
                                    saveEdit();
                                }
                            }}
                            aria-label="Edit message content"
                            rows={3}
                            className="px-3 py-2 rounded-2xl text-sm bg-gray-900/80 border border-blue-500/40 text-gray-200 focus:outline-none resize-none"
                        />
                        <div className="flex gap-2 justify-end">
                            <button onClick={() => setEditing(false)} className="px-3 py-1.5 rounded-xl text-xs text-gray-400 hover:bg-white/5 transition-colors">Cancel</button>
                            <button onClick={saveEdit} className="px-3 py-1.5 rounded-xl text-xs bg-blue-600/30 text-blue-300 border border-blue-500/30 hover:bg-blue-600/50 transition-colors flex items-center gap-1">
                                <Check size={12} /> Save
                            </button>
                        </div>
                    </div>
                ) : (
                    <>
                        {(msg.role === 'char' || msg.role === 'assistant') ? (
                            <div className="flex flex-col gap-2 w-full rounded-2xl bg-gray-950/65 backdrop-blur-md border border-white/10 px-5 sm:px-6 py-4 sm:py-5 shadow-xl">
                                {msg.content && <TavernMessage content={msg.content} macroCtx={macroCtx} fontSize={fontSize} />}
                                {ttsEnabled && meta.audio_path && (
                                    <audio src={assetUrl(meta.audio_path)} controls className="h-8 rounded w-full max-w-xs mt-1" />
                                )}
                                {msg.tool_calls?.length > 0 && (
                                    <div className="flex flex-wrap items-center gap-1.5">
                                        {typeof meta.orchestrator_depth === 'number' && (
                                            <span
                                                title={`Agentic loop depth ${meta.orchestrator_depth} / 5 (${5 - meta.orchestrator_depth} remaining)`}
                                                className="inline-flex items-center gap-1 px-2 py-0.5 rounded-lg bg-gray-800/40 border border-gray-700 text-xs text-gray-400 font-mono"
                                            >
                                                <Activity size={9} />
                                                Step {meta.orchestrator_depth}/{5}
                                            </span>
                                        )}
                                        {msg.tool_calls.map((tc, idx) => {
                                            const fn = tc.function || {};
                                            let argsPreview = '';
                                            try {
                                                const args = typeof fn.arguments === 'string'
                                                    ? JSON.parse(fn.arguments)
                                                    : (fn.arguments || {});
                                                argsPreview = Object.values(args)
                                                    .filter(Boolean).map(String).join(' · ').slice(0, 80);
                                            } catch {
                                                argsPreview = '';
                                            }
                                            return (
                                                <span
                                                    key={`${tc.id ?? `tc-${idx}`}-${idx}`}
                                                    title="Agentic tool call"
                                                    className="inline-flex items-center gap-1 px-2 py-0.5 rounded-lg bg-purple-500/10 border border-purple-500/25 text-xs text-purple-300 font-mono"
                                                >
                                                    <Activity size={9} />
                                                    {fn.name || 'tool'}
                                                    {argsPreview ? `: ${argsPreview}` : ''}
                                                </span>
                                            );
                                        })}
                                    </div>
                                )}
                                {(meta.fate_check || meta.skill_check) && (() => {
                                    const chk = meta.fate_check || meta.skill_check;
                                    const outcome = String(chk?.outcome || chk?.tier || 'checked');
                                    const low = outcome.toLowerCase();
                                    const badgeCls = low.includes('crit') || low.includes('success')
                                        ? 'bg-emerald-500/15 border-emerald-400/30 text-emerald-200'
                                        : low.includes('partial')
                                            ? 'bg-amber-500/15 border-amber-400/30 text-amber-200'
                                            : 'bg-rose-500/15 border-rose-400/30 text-rose-200';
                                    return (
                                        <div className={clsx('mt-1.5 inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border text-2xs font-medium', badgeCls)}>
                                            <span className="uppercase tracking-wider font-bold">
                                                {chk?.skill ? `${chk.skill} Check` : 'Fate Check'}
                                            </span>
                                            {chk?.roll != null && <span className="font-mono opacity-90">({chk.roll}{chk?.dc != null ? ` / DC ${chk.dc}` : ''})</span>}
                                            <span className="opacity-75">· {outcome}</span>
                                        </div>
                                    );
                                })()}
                                {(() => {
                                    const trimmed = String(msg.content || '').trimEnd();
                                    const looksTruncated =
                                        meta.finish_reason === 'length' ||
                                        (trimmed.length > 200 && (/\n\n\*$/.test(trimmed) || /(?:—|-|,|:|;)$/.test(trimmed)));
                                    return canRegenerate && onContinue && looksTruncated && (msg.role === 'char' || msg.role === 'assistant') ? (
                                        <button
                                            type="button"
                                            data-testid="continue-truncated-btn"
                                            onClick={() => onContinue(msg)}
                                            className="mt-2 inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-white/[0.06] hover:bg-white/[0.12] border border-white/10 text-2xs font-medium text-gray-200 transition-colors"
                                        >
                                            <Sparkles size={11} /> Continue reply
                                        </button>
                                    ) : null;
                                })()}
                                {showTrace && <ContextTracePanel trace={meta.context_trace} meta={meta} msg={msg} />}
                                {msg.image_path && (
                                    <div className="mt-1">
                                        <img src={thumbUrl(msg.image_path)} alt="Attachment" loading="lazy" decoding="async" className="rounded-2xl max-w-full h-auto border border-white/10 shadow-lg" />
                                    </div>
                                )}
                                {altCount > 1 && (
                                    <div className="flex items-center gap-1.5 mt-0.5 select-none">
                                        <button
                                            onClick={() => onSwipe?.(msg.id, 'left')}
                                            className="p-0.5 min-w-6 min-h-6 inline-flex items-center justify-center rounded text-gray-600 hover:text-blue-400 transition-colors"
                                            title="Previous reply"
                                        >
                                            <ChevronLeft size={14} />
                                        </button>
                                        <span className="text-xs text-gray-600 font-mono tabular-nums">
                                            {activeIndex + 1}/{altCount}
                                        </span>
                                        <button
                                            onClick={() => onSwipe?.(msg.id, 'right')}
                                            className="p-0.5 min-w-6 min-h-6 inline-flex items-center justify-center rounded text-gray-600 hover:text-blue-400 transition-colors"
                                            title="Next reply"
                                        >
                                            <ChevronRight size={14} />
                                        </button>
                                    </div>
                                )}
                            </div>
                        ) : msg.role === 'user' ? (
                            <div className="leading-relaxed break-words text-gray-100 rounded-2xl bg-cyan-950/55 backdrop-blur-md border border-cyan-400/20 px-4 py-3 shadow-lg">
                                {meta.fate_roll && (() => {
                                    const fr = meta.fate_roll;
                                    const isCritFail = fr.outcome === 'Critical Failure!';
                                    const isFail = fr.outcome === 'Failure' || isCritFail;
                                    const isCritWin = fr.outcome === 'Critical Success!';
                                    const badgeCls = isCritFail
                                        ? 'bg-rose-500/20 text-rose-200 border-rose-400/35'
                                        : isFail
                                            ? 'bg-amber-500/20 text-amber-200 border-amber-400/35'
                                            : isCritWin
                                                ? 'bg-emerald-500/25 text-emerald-100 border-emerald-400/40'
                                                : 'bg-cyan-500/20 text-cyan-100 border-cyan-400/35';
                                    return (
                                        <div
                                            data-testid="fate-roll-card"
                                            className={clsx(
                                                'mb-2 inline-flex items-center gap-2 px-2.5 py-1 rounded-xl border text-xs font-medium',
                                                badgeCls
                                            )}
                                        >
                                            <Dices size={13} className="shrink-0" />
                                            <span>{fr.skill || 'Check'}</span>
                                            <span className="font-mono font-bold">d20 = {fr.roll}</span>
                                            <span className="opacity-70">vs DC {fr.dc}</span>
                                            <span className="font-semibold">· {fr.outcome}</span>
                                        </div>
                                    );
                                })()}
                                <TavernMessage
                                    content={meta.fate_roll ? String(msg.content || '').replace(/^\[Fate Check:[^\]]*\]\s*\n?/, '') : msg.content}
                                    alignRight
                                    macroCtx={macroCtx}
                                    variant="user"
                                    fontSize={fontSize}
                                />
                                {ttsEnabled && meta.audio_path && (
                                    <audio src={assetUrl(meta.audio_path)} controls className="h-8 rounded w-full max-w-xs mt-1" />
                                )}
                                {msg.image_path && (
                                    <div className="mt-3">
                                        <img src={thumbUrl(msg.image_path)} alt="Attachment" loading="lazy" decoding="async" className="rounded-xl max-w-full h-auto border border-white/10 shadow-lg" />
                                    </div>
                                )}
                            </div>
                        ) : msg.kind === 'tool' ? (
                            <div className="flex flex-wrap items-center gap-1.5">
                                {Array.isArray(msg.tool_calls) && msg.tool_calls.map((tc, idx) => {
                                    const fn = tc.function || {};
                                    let argsPreview = '';
                                    try {
                                        const args = typeof fn.arguments === 'string'
                                            ? JSON.parse(fn.arguments)
                                            : (fn.arguments || {});
                                        argsPreview = Object.values(args)
                                            .filter(Boolean).map(String).join(' · ').slice(0, 80);
                                    } catch {
                                        argsPreview = '';
                                    }
                                    return (
                                        <span
                                            key={`${tc.id ?? `tc-${idx}`}-${idx}`}
                                            title="Agentic tool call"
                                            className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-purple-500/10 border border-purple-500/25 text-xs text-purple-300 font-mono"
                                        >
                                            <Activity size={10} />
                                            {fn.name || 'tool'}
                                            {argsPreview ? `: ${argsPreview}` : ''}
                                        </span>
                                    );
                                })}
                            </div>
                        ) : msg.kind === 'image' && msg.image_path && !isNarrator ? (
                            <div className="px-3 sm:px-4 py-3 rounded-2xl bg-yellow-500/5 border border-yellow-500/15 rounded-tl-sm space-y-2">
                                <img src={thumbUrl(msg.image_path)} alt="Generated scene illustration" loading="lazy" decoding="async" className="rounded-xl max-w-full h-auto border border-white/10 shadow-lg" />
                                {msg.content && (
                                    <details className="group/prompt text-2xs text-yellow-200/70">
                                        <summary className="cursor-pointer select-none inline-flex items-center gap-1 hover:text-yellow-100 transition-colors list-none">
                                            <ChevronRight size={12} className="transition-transform group-open/prompt:rotate-90" />
                                            <span>Prompt</span>
                                        </summary>
                                        <p className="mt-1.5 pl-4 text-xs italic leading-relaxed whitespace-pre-wrap text-yellow-200/75 break-words">
                                            <MacroText text={msg.content} ctx={macroCtx} />
                                        </p>
                                    </details>
                                )}
                            </div>
                        ) : (
                            <div className={clsx("px-3 sm:px-4 py-3 rounded-2xl text-sm leading-relaxed break-words", isNarrator ? "bg-purple-500/10 text-purple-100/90 border border-purple-500/20 rounded-tl-sm italic" : "bg-yellow-500/10 text-yellow-200/80 border border-yellow-500/15 rounded-tl-sm text-xs italic")}>
                                <span className="whitespace-pre-wrap"><MacroText text={msg.content} ctx={macroCtx} /></span>
                                {msg.image_path && (
                                    <div className="mt-3">
                                        <img src={thumbUrl(msg.image_path)} alt="Attachment" loading="lazy" decoding="async" className="rounded-xl max-w-full h-auto border border-white/10 shadow-lg" />
                                    </div>
                                )}
                            </div>
                        )}
                        <div className="relative z-10 flex items-center gap-1 opacity-0 group-hover/message:opacity-100 focus-within:opacity-100 transition-opacity mt-0.5 rounded-lg bg-gray-900/80 backdrop-blur-sm w-fit max-w-full px-0.5 py-0.5">
                            {directorOpen && (msg.role === 'user' || msg.role === 'char') && (
                                <>
                                    <button
                                        onClick={() => { setDraft(msg.content); setEditing(true); }}
                                        className="p-1 min-w-6 min-h-6 rounded-md text-gray-500 hover:text-blue-400 hover:bg-white/5 transition-colors"
                                        title="Edit message"
                                    >
                                        <Pencil size={11} />
                                    </button>
                                     <button
                                         onClick={async () => {
                                             const ok = await confirm({
                                                 title: 'Delete Message',
                                                 message: 'Delete this message?',
                                                 confirmText: 'Delete',
                                                 isDangerous: true,
                                             });
                                             if (ok) onDelete?.(msg.id);
                                         }}
                                         className="p-1 min-w-6 min-h-6 rounded-md text-gray-500 hover:text-red-400 hover:bg-white/5 transition-colors"
                                         title="Delete message"
                                     >
                                        <Trash2 size={11} />
                                    </button>
                                </>
                            )}
                            {msg.role === 'char' && altCount > 1 && (
                                <div className="flex items-center text-xs text-gray-500 font-mono px-1">
                                    <button
                                        onClick={() => onSwipe?.(msg.id, 'left')}
                                        disabled={activeIndex <= 0}
                                        className="p-1 min-w-6 min-h-6 hover:text-white disabled:opacity-30 transition-colors"
                                    >
                                        {'<'}
                                    </button>
                                    <span className="w-6 text-center select-none">
                                        {activeIndex + 1}/{altCount}
                                    </span>
                                    <button
                                        onClick={() => onSwipe?.(msg.id, 'right')}
                                        disabled={activeIndex >= altCount - 1}
                                        className="p-1 min-w-6 min-h-6 hover:text-white disabled:opacity-30 transition-colors"
                                    >
                                        {'>'}
                                    </button>
                                </div>
                            )}
                            {msg.role === 'char' && (
                                <button
                                    onClick={() => onGenerateSwipe?.(msg.id)}
                                    className="p-1 min-w-6 min-h-6 rounded-md text-gray-500 hover:text-purple-400 hover:bg-white/5 transition-colors"
                                    title="Generate alternate reply (Swipe)"
                                >
                                    <Sparkles size={11} />
                                </button>
                            )}
                            {directorOpen && (canRegenerate || msg.role === 'user') && (
                                <button
                                    onClick={() => onRegenerate?.(msg.id)}
                                    className="p-1 min-w-6 min-h-6 rounded-md text-gray-500 hover:text-green-400 hover:bg-white/5 transition-colors"
                                    title="Regenerate from here (Deletes following messages)"
                                >
                                    <RotateCcw size={11} />
                                </button>
                            )}
                            {(ttsEnabled || hasVoices) && (
                                <div className="relative">
                                    <button
                                        onClick={() => onGenerateTTS?.(msg.id)}
                                        className="p-1 min-w-6 min-h-6 rounded-md text-gray-500 hover:text-blue-400 hover:bg-white/5 transition-colors"
                                        title="Generate TTS"
                                    >
                                        <Volume2 size={11} />
                                    </button>
                                    {hasVoices && (
                                        <button
                                            ref={voiceBtnRef}
                                            onClick={(e) => { e.stopPropagation(); setVoiceMenuOpen(!voiceMenuOpen); }}
                                            className="p-0.5 min-w-6 min-h-6 -mr-0.5 rounded-md text-gray-500 hover:text-blue-400 hover:bg-white/5 transition-colors"
                                            title="Choose TTS voice (per-message override)"
                                        >
                                            <ChevronDown size={10} />
                                        </button>
                                    )}
                                    {voiceMenuOpen && hasVoices && (
                                        <div className="absolute z-50 mt-1 w-48 right-0 rounded-md border border-gray-700/60 bg-gray-900 shadow-lg overflow-hidden text-xs">
                                            {voices.map((v) => {
                                                const selected = v.id === chatTtsVoiceId;
                                                const isCharDefault = characterVoiceId && v.id === characterVoiceId;
                                                return (
                                                    <button
                                                        key={v.id}
                                                        onClick={(e) => {
                                                            e.stopPropagation();
                                                            onGenerateTTS?.(msg.id, v.id);
                                                            setVoiceMenuOpen(false);
                                                        }}
                                                        className={clsx(
                                                            "flex items-center justify-between w-full px-2 py-1.5 text-left hover:bg-white/5",
                                                            selected ? "text-blue-300" : "text-gray-400"
                                                        )}
                                                    >
                                                        <span>{v.name}</span>
                                                        <span className="flex items-center gap-0.5">
                                                            {isCharDefault && <span title="Character default">★</span>}
                                                            {selected && <Check size={10} />}
                                                        </span>
                                                    </button>
                                                );
                                            })}
                                        </div>
                                    )}
                                </div>
                            )}
                            <button
                                onClick={() => onIllustrate?.(msg.id)}
                                disabled={illustratePending}
                                className="p-1 min-w-6 min-h-6 rounded-md text-gray-500 hover:text-purple-400 hover:bg-white/5 transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
                                title={illustratePending ? "Illustration in progress" : "Illustrate Message"}
                            >
                                {illustratePending ? <Loader2 size={11} className="animate-spin" /> : <ImageIcon size={11} />}
                            </button>
                            {directorOpen && <button
                                onClick={() => onRollback?.(msg.id)}
                                className="p-1 min-w-6 min-h-6 rounded-md text-gray-500 hover:text-red-400 hover:bg-white/5 transition-colors"
                                title="Rollback chat to here"
                            >
                                <Undo2 size={11} />
                            </button>}
                            {directorOpen && (msg.role === 'char' || msg.role === 'assistant') && meta.context_trace && (
                                <button
                                    type="button"
                                    onClick={() => setShowTrace((v) => !v)}
                                    className={clsx(
                                        "p-1 min-w-6 min-h-6 rounded-md hover:bg-white/5 transition-colors",
                                        showTrace ? "text-cyan-300 bg-cyan-500/15" : "text-gray-500 hover:text-cyan-300"
                                    )}
                                    title="Inspect context, tokens & KV cache hit"
                                    aria-label="Inspect context trace"
                                >
                                    <Info size={11} />
                                </button>
                            )}
                            <button
                                onClick={() => onPin?.(msg.id, !!msg.pinned)}
                                className={clsx(
                                    "p-1 min-w-6 min-h-6 rounded-md hover:bg-white/5 transition-colors",
                                    msg.pinned ? "text-amber-400 hover:text-amber-300" : "text-gray-500 hover:text-amber-400"
                                )}
                                title={msg.pinned ? "Unpin message" : "Pin message (preserved in context)"}
                            >
                                {msg.pinned ? <Pin size={11} /> : <PinOff size={11} />}
                            </button>
                        </div>
                    </>
                )}
            </div>
        </div>
    );
});

export default MessageItem;
