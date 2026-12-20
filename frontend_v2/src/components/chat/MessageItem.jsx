import { memo, useState, useRef, useEffect } from 'react';
import clsx from 'clsx';
import {
    Activity, Check, ChevronLeft, ChevronRight, ChevronDown, Clock, Info, Loader2, MapPin,
    MessageSquare, Pencil, Pin, PinOff, RotateCcw, Undo2, Sparkles, Volume2, Trash2, ImageIcon
} from 'lucide-react';
import { thumbUrl, assetUrl } from '../../utils/assetUrl';
import { getAvatarUrl } from '../../hooks/useWorldVault';
import TavernMessage from './TavernMessage';
import MacroText from '../common/MacroText';
import ContextTracePanel from './ContextTracePanel';
import { useConfirmation } from '../../store/confirmationStore';

const MessageItem = memo(function MessageItem({ msg, linkedCharacter, activeChat, canRegenerate, onEdit, onDelete, onRegenerate, onRollback, onPin, onSwipe, onGenerateSwipe, onAvatarClick, onGenerateTTS, onIllustrate, illustratePending = false, ttsEnabled = false, voices = [], chatTtsVoiceId, characterVoiceId, fontSize = 'md' }) {
    const [editing, setEditing] = useState(false);
    const [draft, setDraft] = useState(msg.content);
    const [showTrace, setShowTrace] = useState(false);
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
    const isNarrator = msg.kind === 'narrator' || meta.source === 'narrator';
    const isIdleSim = meta.source === 'idle_simulation' || meta.idle_simulation === true;
    // Which agent Laya routed this reply to. The backend has always written
    // it into the context trace; nothing in the chat UI read it, so the
    // routing was invisible in the transcript even though it decided who
    // spoke and with which prompt variant.
    const routedAgent = meta.context_trace?.selected_agent || null;
    const alternates = meta.alternates || null;
    const activeIndex = meta.active_index ?? 0;
    const altCount = alternates ? alternates.length : 0;
    if (meta.source === 'world_state') {
        return (
            <div className="flex items-center gap-3 w-full max-w-full self-center my-1.5 select-none">
                <div className="flex-1 h-px bg-gradient-to-r from-transparent via-gray-600/50 to-transparent" />
                <div className="flex items-center gap-2 px-3 py-1 rounded-full bg-gray-800/70 border border-gray-700/50 text-xs text-gray-400 tracking-wide whitespace-nowrap">
                    {meta.location && (
                        <span className="flex items-center gap-1.5">
                            <MapPin size={10} className="text-amber-400" />
                            {meta.old_location && <span className="opacity-50">{meta.old_location} →</span>}
                            <span className="font-medium text-amber-100/90">{meta.location}</span>
                        </span>
                    )}
                    {meta.location && meta.time && <span className="opacity-40">·</span>}
                    {meta.time && (
                        <span className="flex items-center gap-1.5">
                            <Clock size={10} className="text-sky-400" />
                            {meta.old_time && <span className="opacity-50">{meta.old_time} →</span>}
                            <span className="font-medium text-sky-100/90">{meta.time}</span>
                        </span>
                    )}
                </div>
                <div className="flex-1 h-px bg-gradient-to-r from-gray-600/50 via-transparent to-transparent" />
            </div>
        );
    }

    const saveEdit = () => {
        const trimmed = draft.trim();
        if (!trimmed) return;
        onEdit?.(msg.id, trimmed);
        setEditing(false);
    };

    if (isNarrator && !editing) {
        const rawNarration = (msg.content || '').trim();
        const entryMode = meta.entry_mode || null;
        if (entryMode === 'narrative_steer') {
            return (
                <div className="w-full max-w-2xl mx-auto my-1.5 flex items-center justify-center">
                    <div className="inline-flex items-center gap-2 px-3 py-1 rounded-full bg-purple-500/10 border border-purple-400/25 text-xs text-purple-200/85 italic">
                        <Sparkles size={11} className="text-purple-300 shrink-0" />
                        <span>{rawNarration}</span>
                    </div>
                </div>
            );
        }
        if (entryMode === 'world_pulse') {
            return (
                <div className="w-full max-w-2xl mx-auto my-3 group/message">
                    <div className="flex items-center gap-3 mb-1.5 select-none">
                        <div className="flex-1 h-px bg-gradient-to-r from-transparent via-cyan-400/35 to-transparent" />
                        <span className="inline-flex items-center gap-1.5 text-2xs font-semibold uppercase tracking-[0.18em] text-cyan-300/90">
                            <Clock size={11} /> Meanwhile · World Pulse
                            {meta.minutes_elapsed > 0 ? ` (+${meta.minutes_elapsed}m)` : ''}
                        </span>
                        <div className="flex-1 h-px bg-gradient-to-r from-cyan-400/35 via-transparent to-transparent" />
                    </div>
                    <div className="rounded-2xl bg-gradient-to-br from-cyan-950/35 via-slate-900/60 to-indigo-950/35 backdrop-blur-md border border-cyan-400/25 px-5 py-3.5 text-cyan-50/90 shadow-lg text-sm leading-relaxed">
                        {meta.formatted_clock && (
                            <div className="text-2xs font-medium text-cyan-300/80 mb-1">
                                {meta.formatted_clock}
                            </div>
                        )}
                        <TavernMessage content={rawNarration} macroCtx={macroCtx} variant="narrator" fontSize={fontSize} />
                    </div>
                    <div className="flex items-center justify-center gap-1 mt-1 opacity-0 group-hover/message:opacity-100 transition-opacity">
                        {onRollback && (
                            <button
                                type="button"
                                onClick={() => onRollback(msg.id)}
                                className="p-1 rounded-md text-gray-500 hover:text-cyan-300 hover:bg-white/5"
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
            );
        }
        const isNarrativeBeat = entryMode === 'narrative_beat';
        const isShortBeat = !isNarrativeBeat && rawNarration.length <= 320 && !rawNarration.includes('\n\n');
        return (
            <div className="w-full max-w-2xl mx-auto my-2.5 group/message">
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
                <div className="flex items-center justify-center gap-1 mt-1 opacity-0 group-hover/message:opacity-100 transition-opacity">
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
            "flex gap-2.5 sm:gap-3 max-w-[92%] sm:max-w-[86%] group/message",
            msg.role === 'user' ? "self-end flex-row-reverse" : "self-start flex-row"
        )}>
            {msg.role !== 'user' && msg.role !== 'system' && (
                <button
                    type="button"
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
                    {(meta.context_trace?.user_directive || meta.directive) && (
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
                                <TavernMessage content={msg.content} alignRight macroCtx={macroCtx} variant="user" fontSize={fontSize} />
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
                            {(msg.role === 'user' || msg.role === 'char') && (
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
                            {(canRegenerate || msg.role === 'user') && (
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
                            <button
                                onClick={() => onRollback?.(msg.id)}
                                className="p-1 min-w-6 min-h-6 rounded-md text-gray-500 hover:text-red-400 hover:bg-white/5 transition-colors"
                                title="Rollback chat to here"
                            >
                                <Undo2 size={11} />
                            </button>
                            {(msg.role === 'char' || msg.role === 'assistant') && meta.context_trace && (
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
