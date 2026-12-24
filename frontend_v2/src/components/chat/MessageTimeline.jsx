import React, { useMemo } from 'react';
import clsx from 'clsx';
import { Loader2, Wand2, ImageIcon, MessageSquare, Clock, ChevronDown } from 'lucide-react';
import MessageItem from './MessageItem';
import TavernMessage from './TavernMessage';
import DirectorReasoningHUD from './DirectorReasoningHUD';
import { getAvatarUrl } from '../../hooks/useWorldVault';
import useSettingsStore from '../../store/settingsStore';
import { useChatWorkspace } from '../../contexts/ChatWorkspaceContext';

export default function MessageTimeline({ fontSize = 'md', onOpenFocusEditor, onContinueFromProse, onChronicleRefresh }) {
    const context = useChatWorkspace();
    const {
        messages, listItems, rowVirtualizer, linkedCharacter, activeChat,
        characters = [], targetCharacterId, voices,
        handleEditMessage, handleDeleteMessage, handleRegenerate, handleRollback,
        handlePinMessage, handleSwipe, handleGenerateSwipe, handleAvatarClick,
        handleGenerateTTS, handleMessageIllustrate, illustrateMutation,
        togglePulseGroup, setMessage, handleSendMessage, hasMoreMessages, loadOlderMessages,
        messagesEndRef, directorOpen, scene,
    } = context;

    // Read directly from the store: the provider published the whole settings
    // object, so any TTS toggle re-rendered this virtualised list.
    const ttsEnabled = useSettingsStore((s) => s.settings?.ai?.ttsEnabled);

    const characterById = useMemo(
        () => new Map(characters.map((c) => [c.id, c])),
        [characters]
    );
    // Group chats: attribute each message to its actual speaker, falling back
    // to the primary linked character when untagged.
    const resolveSpeaker = (msg) =>
        (msg?.character_id && characterById.get(msg.character_id)) || linkedCharacter;
    const pendingSpeaker =
        (targetCharacterId && characterById.get(targetCharacterId)) || linkedCharacter;

    // The only thing the index was needed for was "is this the last message".
    // Computing it once here removes a findIndex() over the full message list
    // that previously ran for every virtualised row on every render.
    const lastMessageKey = messages.length ? messages[messages.length - 1].id : null;

    const handleContinueMessage = () => {
        setMessage?.('Continue seamlessly from the exact point where your previous response stopped. Do not repeat prior sentences.');
        setTimeout(() => handleSendMessage?.(), 0);
    };

    const renderRow = (item) => {
        if (item.pulseGroup) {
            const pg = item.pulseGroup;
            const days = Math.floor((pg.totalMinutes || 0) / (scene?.calendar?.ticks_per_day || 1440));
            const spanLabel = days >= 360
                ? `${Math.round((days / 360) * 10) / 10}y`
                : days >= 14
                    ? `${Math.round(days / 7)} weeks`
                    : days >= 1
                        ? `${days}d`
                        : `${pg.count} pulses`;
            const compactLabel = (fc) => {
                const s = String(fc || '');
                const m1 = s.match(/(\d+)(?:st|nd|rd|th)?\s+([a-z]+)/i);
                if (m1) return `${m1[2].charAt(0).toUpperCase() + m1[2].slice(1)} ${m1[1]}`;
                const m2 = s.match(/([a-z]+)\s+(\d+)/i);
                return m2 ? `${m2[1].charAt(0).toUpperCase() + m2[1].slice(1)} ${m2[2]}` : '';
            };
            const cStart = compactLabel(pg.startClock);
            const cEnd = compactLabel(pg.endClock);
            return (
                <div className="w-full my-1.5 flex items-center gap-3 select-none" data-testid="collapsed-pulse-group">
                    <div className="flex-1 h-px bg-gradient-to-r from-transparent via-white/[0.14] to-transparent" />
                    <button
                        type="button"
                        onClick={() => togglePulseGroup?.(pg.id)}
                        className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-white/[0.04] hover:bg-white/[0.09] text-2xs text-gray-300 hover:text-white transition-colors"
                    >
                        <Clock size={10} className="shrink-0 opacity-75" />
                        <span>
                            {pg.expanded
                                ? `Collapse ${pg.count} time markers`
                                : `${spanLabel} pass (${pg.count} markers)${cStart && cEnd ? ` · ${cStart} → ${cEnd}` : ''}`}
                        </span>
                        <ChevronDown size={10} className={clsx('transition-transform opacity-70', pg.expanded && 'rotate-180')} />
                    </button>
                    <div className="flex-1 h-px bg-gradient-to-r from-white/[0.14] via-transparent to-transparent" />
                </div>
            );
        }
        if (item.item) {
            const msg = item.item;
            const speaker = resolveSpeaker(msg);
            return (
                <MessageItem
                    msg={msg}
                    directorOpen={directorOpen}
                    linkedCharacter={speaker}
                    activeChat={activeChat}
                    canRegenerate={msg.id === lastMessageKey}
                    onEdit={handleEditMessage}
                    onDelete={handleDeleteMessage}
                    onRegenerate={handleRegenerate}
                    onContinue={msg.id === lastMessageKey ? handleContinueMessage : undefined}
                    onRollback={handleRollback}
                    onPin={handlePinMessage}
                    onSwipe={handleSwipe}
                    onGenerateSwipe={handleGenerateSwipe}
                    onAvatarClick={handleAvatarClick}
                     onGenerateTTS={handleGenerateTTS}
                    onIllustrate={handleMessageIllustrate}
                    illustratePending={illustrateMutation?.isPending}
                    ttsEnabled={ttsEnabled}
                    voices={voices}
                    chatTtsVoiceId={activeChat?.tts_voice_id}
                    characterVoiceId={speaker?.voice_model_id}
                    fontSize={fontSize}
                    onOpenFocusEditor={onOpenFocusEditor}
                    onContinueFromProse={onContinueFromProse}
                    onChronicleRefresh={onChronicleRefresh}
                />
            );
        }
        const { jobId, jobData } = item;
        if (jobData.taskType === 'image' || jobData.type === 'image') {
            return (
                <div className="self-start w-full max-w-[85%] sm:max-w-md">
                    <div className="text-xs text-green-400 ml-1 flex items-center gap-1.5 mb-1">
                        <ImageIcon size={10} /> Generating scene image
                    </div>
                    <div className="rounded-2xl border border-gray-700/40 bg-gray-900/60 p-3 overflow-hidden shadow-inner">
                        <div className="flex gap-3">
                            <div className="w-20 h-20 sm:w-24 sm:h-24 rounded-xl bg-gray-800 animate-pulse shimmer" />
                            <div className="flex-1 space-y-2 py-1">
                                <div className="h-2.5 w-3/4 rounded bg-gray-800 animate-pulse" />
                                <div className="h-2.5 w-1/2 rounded bg-gray-800 animate-pulse" />
                                <div className="h-2.5 w-2/3 rounded bg-gray-800 animate-pulse" />
                                {jobData.progress != null ? (
                                    <div className="pt-2">
                                        <div className="h-1.5 w-full rounded-full bg-gray-800 overflow-hidden">
                                            <div className="h-full bg-gradient-to-r from-green-500 to-emerald-400 rounded-full transition-all" style={{ width: `${jobData.progress}%` }} />
                                        </div>
                                        <div className="text-xs text-green-400/80 mt-1 flex items-center gap-1">
                                            <Loader2 size={10} className="animate-spin" />
                                            Rendering {jobData.progress}%
                                        </div>
                                    </div>
                                ) : (
                                    <div className="pt-2 text-xs text-purple-400 flex items-center gap-1">
                                        <Wand2 size={10} className="animate-pulse" />
                                        Preparing generation...
                                    </div>
                                )}
                            </div>
                        </div>
                    </div>
                </div>
            );
        }
        return (
            <div key={jobId} className="flex gap-2 sm:gap-3 max-w-[90%] sm:max-w-[85%] self-start flex-row">
                <button
                    type="button"
                    aria-label={pendingSpeaker?.name ? `View ${pendingSpeaker.name}'s avatar` : 'Character avatar'}
                    onClick={() => pendingSpeaker?.avatar_path && handleAvatarClick(getAvatarUrl(pendingSpeaker.id))}
                    className={clsx(
                        "w-7 h-7 sm:w-8 sm:h-8 rounded-full bg-gradient-to-br from-blue-500/20 to-purple-500/20 border border-white/10 flex items-center justify-center shrink-0 overflow-hidden self-end",
                        pendingSpeaker?.avatar_path && "cursor-pointer hover:border-blue-500/50 transition-colors"
                    )}
                >
                    {pendingSpeaker?.avatar_path
                        ? <img src={getAvatarUrl(pendingSpeaker.id)} alt="" className="w-full h-full object-cover" />
                        : <MessageSquare className="text-blue-400" size={12} />
                    }
                </button>
                <div className="flex flex-col max-w-full">
                    <div className="text-xs mb-1 text-gray-400 flex items-center gap-1.5">
                        <span>{pendingSpeaker?.name || 'AI'}</span>
                        <span className="inline-flex items-center gap-0.5 text-blue-400/70">
                            <span className="w-1 h-1 rounded-full bg-blue-400 animate-bounce" style={{ animationDelay: '0ms' }} />
                            <span className="w-1 h-1 rounded-full bg-blue-400 animate-bounce" style={{ animationDelay: '150ms' }} />
                            <span className="w-1 h-1 rounded-full bg-blue-400 animate-bounce" style={{ animationDelay: '300ms' }} />
                        </span>
                    </div>
                    {directorOpen && <DirectorReasoningHUD jobData={jobData} pendingSpeaker={pendingSpeaker} />}
                    <div className="px-4 py-3 rounded-2xl rounded-tl-sm text-sm bg-gray-800/50 text-gray-200 border border-gray-700/40 leading-relaxed">
                        {jobData.text ? (
                            <div className="space-y-2">
                                <TavernMessage content={jobData.text + '\u25CD'} />
                                {(jobData.speedTps || jobData.tokenCount > 0) && (
                                    <div className="pt-1.5 border-t border-white/5 flex items-center gap-2 text-3xs text-gray-400 font-mono">
                                        <span className="flex items-center gap-1 text-emerald-400">
                                            <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse" />
                                            {jobData.speedTps ? `${jobData.speedTps} tok/s` : 'streaming'}
                                        </span>
                                        <span>·</span>
                                        <span>{jobData.tokenCount} tokens</span>
                                        {jobData.providerId && (
                                            <>
                                                <span>·</span>
                                                <span className="text-gray-500">{jobData.providerId}</span>
                                            </>
                                        )}
                                    </div>
                                )}
                            </div>
                        ) : (
                            <div className="flex flex-col gap-2 py-0.5">
                                <span className="flex items-center gap-2 text-blue-300 text-xs font-mono">
                                    <Loader2 size={13} className="animate-spin text-blue-400" />
                                    {jobData.phase === 'evaluating_prompt' ? 'Evaluating prompt context...' : `*${pendingSpeaker?.name || 'AI'} is thinking...*`}
                                    {jobData.providerId && (
                                        <span className="px-1.5 py-0.5 rounded bg-blue-500/10 border border-blue-500/20 text-blue-300 text-3xs">
                                            {jobData.providerId}
                                        </span>
                                    )}
                                </span>
                                <div className="h-1.5 w-40 rounded-full bg-gray-700/60 overflow-hidden">
                                    <div className="h-full bg-gradient-to-r from-blue-500 to-indigo-500 rounded-full animate-pulse w-3/4" />
                                </div>
                            </div>
                        )}
                    </div>
                </div>
            </div>
        );
    };

    return (
        <>
            {hasMoreMessages && (
                <div className="flex justify-center pb-3">
                    <button
                        onClick={loadOlderMessages}
                        className="px-3 py-1.5 text-xs text-gray-400 hover:text-blue-300 hover:bg-blue-500/10 border border-white/5 rounded-lg transition-colors"
                    >
                        Load older messages
                    </button>
                </div>
            )}
            <div style={{ height: `${rowVirtualizer.getTotalSize()}px`, position: 'relative', width: '100%' }}>
                {rowVirtualizer.getVirtualItems().map(virtualItem => (
                    <div
                        key={listItems[virtualItem.index]._key || virtualItem.index}
                        data-index={virtualItem.index}
                        ref={rowVirtualizer.measureElement}
                        className="mb-4 flex flex-col"
                        style={{
                            position: 'absolute',
                            top: 0,
                            left: 0,
                            width: '100%',
                            transform: `translateY(${virtualItem.start}px)`,
                        }}
                    >
                        {renderRow(listItems[virtualItem.index])}
                    </div>
                ))}
            </div>
            <div ref={messagesEndRef} />
        </>
    );
}