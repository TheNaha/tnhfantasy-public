import React, { useState } from 'react';
import {
    GitBranch, Play, ImageIcon, Loader2, Wand2, PenLine,
    Maximize2, ScrollText, RotateCcw, History, Compass, Target, X,
} from 'lucide-react';
import clsx from 'clsx';
import QuickTunePopover from '../workspace/QuickTunePopover';

const iconBtn = "inline-flex items-center justify-center gap-1.5 px-2.5 py-1.5 rounded-lg font-medium transition-all text-xs";

const DIRECTOR_PRESETS = [
    { id: 'conflict', symbol: '⚡', label: 'Conflict', text: 'Introduce an immediate complication or dramatic plot twist that raises the stakes.' },
    { id: 'atmosphere', symbol: '🌧️', label: 'Atmosphere', text: 'Deepen the sensory atmosphere, physical textures, lighting, and environmental mood.' },
    { id: 'dialogue', symbol: '💬', label: 'Dialogue', text: 'Focus on an intense, nuanced dialogue exchange with character subtext.' },
    { id: 'action', symbol: '⏱️', label: 'Action', text: 'Escalate into visceral, fast-paced kinetic action and physical momentum.' },
    { id: 'introspection', symbol: '🎭', label: 'Introspect', text: 'Reveal intimate internal thoughts and emotional revelations.' },
];

export default React.memo(function StoryActionBar({
    activeStory,
    onUpdateStory,
    onOpenFullSettings,
    beatCount,
    showBeatsPanel,
    onToggleBeats,
    showDirectorDeck = false,
    onToggleDirectorDeck,
    isStreaming,
    isContinuePending,
    onContinue,
    aiDirective,
    onAiDirectiveChange,
    canRetryLast,
    onRetryLast,
    onOpenRevisions,
    onAiAction,
    isIllustrating,
    onIllustrate,
    beatInput,
    onBeatInputChange,
    onAddBeat,
    beatRole,
    onBeatRoleChange,
    onBatchVariations,
    hasIllustration,
}) {
    const [inputMode, setInputMode] = useState('beat'); // 'beat' | 'steer'
    const snap = activeStory?.state_snapshot && typeof activeStory.state_snapshot === 'object'
        ? activeStory.state_snapshot
        : {};

    return (
        <div className="max-w-4xl min-w-0 mx-auto flex flex-col gap-2">
            {/* Row 1: Primary Author Instruments */}
            <div className="flex flex-wrap items-center justify-between gap-1.5 min-w-0">
                <div className="flex flex-wrap items-center gap-1.5 min-w-0">
                    <button
                        type="button"
                        onClick={onContinue}
                        disabled={isStreaming || isContinuePending}
                        className={clsx(
                            "inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg font-semibold transition-all text-xs shadow-sm",
                            isStreaming || isContinuePending
                                ? "bg-indigo-500/50 text-white/50 cursor-not-allowed"
                                : "bg-indigo-600 text-white hover:bg-indigo-500"
                        )}
                    >
                        {isStreaming || isContinuePending ? (
                            <><Loader2 size={13} className="animate-spin" /> Gen...</>
                        ) : (
                            <><Play size={13} fill="currentColor" /> Continue</>
                        )}
                    </button>

                    {onRetryLast && (
                        <button
                            type="button"
                            onClick={onRetryLast}
                            disabled={isStreaming || isContinuePending || !canRetryLast}
                            className={clsx(
                                iconBtn,
                                "bg-gray-800/90 text-gray-300 border border-white/5",
                                (isStreaming || isContinuePending || !canRetryLast) ? "opacity-40 cursor-not-allowed" : "hover:bg-gray-700"
                            )}
                            title={canRetryLast ? "Discard the AI's last continuation and regenerate it" : "No AI continuation to retry yet"}
                        >
                            <RotateCcw size={13} />
                            <span className="hidden sm:inline">Retry</span>
                        </button>
                    )}

                    {onToggleDirectorDeck && (
                        <button
                            type="button"
                            onClick={onToggleDirectorDeck}
                            className={clsx(
                                iconBtn,
                                "border",
                                showDirectorDeck
                                    ? "bg-purple-500/20 text-purple-200 border-purple-400/40"
                                    : "bg-gray-800/90 text-gray-300 border-white/5 hover:bg-gray-700"
                            )}
                            title="Toggle Director's Deck (contextual story choices)"
                            aria-expanded={showDirectorDeck}
                        >
                            <Compass size={13} className="text-purple-400" />
                            <span>Deck</span>
                        </button>
                    )}

                    <button
                        type="button"
                        onClick={onToggleBeats}
                        className={clsx(
                            iconBtn,
                            "border",
                            showBeatsPanel
                                ? "bg-amber-500/20 text-amber-300 border-amber-500/35"
                                : "bg-gray-800/90 text-gray-300 border-white/5 hover:bg-gray-700"
                        )}
                        title="Show story beats (fork points)"
                    >
                        <GitBranch size={13} />
                        <span className="hidden sm:inline">Beats</span>
                        <span className="text-3xs font-mono text-gray-400">({beatCount})</span>
                    </button>

                    <button
                        type="button"
                        onClick={onIllustrate}
                        disabled={isIllustrating}
                        className={clsx(
                            iconBtn,
                            isIllustrating
                                ? "bg-amber-500/40 text-white/50 cursor-not-allowed"
                                : "bg-amber-700/90 text-white hover:bg-amber-600"
                        )}
                    >
                        {isIllustrating ? (
                            <><Loader2 size={13} className="animate-spin" /> Illus...</>
                        ) : (
                            <><ImageIcon size={13} /> Illustrate</>
                        )}
                    </button>

                    {hasIllustration && onBatchVariations && (
                        <button
                            type="button"
                            onClick={onBatchVariations}
                            className={clsx(iconBtn, "bg-purple-600 text-white hover:bg-purple-500")}
                            title="Generate batch variations of the last illustration"
                        >
                            <Wand2 size={13} />
                            <span className="hidden sm:inline">Variations</span>
                        </button>
                    )}
                </div>

                {/* Right Instrument Cluster: Segmented AI Edit + QuickTune + Revisions */}
                <div className="flex items-center gap-1.5 shrink-0">
                    {onAiAction && (
                        <div className="inline-flex items-center rounded-lg border border-white/10 bg-gray-800/80 overflow-hidden" role="group" aria-label="AI prose edits">
                            <button
                                type="button"
                                onClick={() => onAiAction('rewrite')}
                                disabled={isStreaming}
                                className={clsx("p-1.5 text-indigo-300 transition-colors", isStreaming ? "opacity-40 cursor-not-allowed" : "hover:bg-indigo-500/20")}
                                title="Rewrite the selected text with AI"
                            >
                                <PenLine size={13} />
                            </button>
                            <button
                                type="button"
                                onClick={() => onAiAction('expand')}
                                disabled={isStreaming}
                                className={clsx("p-1.5 text-purple-300 border-l border-white/10 transition-colors", isStreaming ? "opacity-40 cursor-not-allowed" : "hover:bg-purple-500/20")}
                                title="Expand the selected text with more detail"
                            >
                                <Maximize2 size={13} />
                            </button>
                            <button
                                type="button"
                                onClick={() => onAiAction('summarize')}
                                disabled={isStreaming}
                                className={clsx("p-1.5 text-emerald-300 border-l border-white/10 transition-colors", isStreaming ? "opacity-40 cursor-not-allowed" : "hover:bg-emerald-500/20")}
                                title="Summarize the selected text (or whole chapter)"
                            >
                                <ScrollText size={13} />
                            </button>
                        </div>
                    )}

                    {activeStory?.id && onUpdateStory && (
                        <QuickTunePopover
                            mode="story"
                            temperature={activeStory.temperature}
                            maxOutputTokens={activeStory.max_output_tokens}
                            tension={snap.scene_tension ?? 2}
                            pov={activeStory.pov || 'third'}
                            wordCountGoal={activeStory.word_count_goal ?? null}
                            onUpdate={(patch) => onUpdateStory(patch)}
                            onUpdateTension={(val) => onUpdateStory({
                                state_snapshot: { ...snap, scene_tension: val },
                            })}
                            onOpenFullSettings={onOpenFullSettings}
                            placement="top"
                        />
                    )}

                    {onOpenRevisions && (
                        <button
                            type="button"
                            onClick={onOpenRevisions}
                            className="p-1.5 rounded-lg bg-gray-800/80 border border-white/10 text-sky-300 hover:bg-gray-700 transition-colors"
                            title="Revision history — browse and restore chapter snapshots"
                            aria-label="Revision history"
                        >
                            <History size={14} />
                        </button>
                    )}
                </div>
            </div>

            {/* Row 2: Unified Smart Beat / Steer Bar */}
            <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-1.5 w-full min-w-0">
                {/* Mode Toggle: Beat vs Steer */}
                <div className="flex flex-wrap items-center gap-1.5 shrink-0">
                    {onAiDirectiveChange && (
                        <div className="inline-flex rounded-lg border border-white/10 bg-gray-900/70 p-0.5 shrink-0" role="group" aria-label="Composer mode">
                            <button
                                type="button"
                                onClick={() => setInputMode('beat')}
                                className={clsx(
                                    "px-2 py-1 rounded-md text-3xs font-semibold uppercase tracking-wide transition-colors",
                                    inputMode === 'beat'
                                        ? "bg-indigo-500/25 text-indigo-200"
                                        : "text-gray-400 hover:text-gray-200"
                                )}
                            >
                                Beat
                            </button>
                            <button
                                type="button"
                                onClick={() => setInputMode('steer')}
                                className={clsx(
                                    "px-2 py-1 rounded-md text-3xs font-semibold uppercase tracking-wide transition-colors inline-flex items-center gap-1",
                                    inputMode === 'steer'
                                        ? "bg-amber-500/25 text-amber-200"
                                        : "text-gray-400 hover:text-gray-200"
                                )}
                                title="Steer the AI before continuing"
                            >
                                <Target size={10} />
                                <span>Steer</span>
                                {aiDirective?.trim() && (
                                    <span className="w-1.5 h-1.5 rounded-full bg-amber-400" />
                                )}
                            </button>
                        </div>
                    )}

                    {inputMode === 'beat' && onBeatRoleChange && (
                        <div className="flex shrink-0 rounded-lg border border-gray-700/50 overflow-hidden" role="group" aria-label="New beat role">
                            {['user', 'narrator', 'director'].map((r) => (
                                <button
                                    key={r}
                                    type="button"
                                    onClick={() => onBeatRoleChange(r)}
                                    className={clsx(
                                        "px-1.5 sm:px-2 py-1 text-3xs font-semibold uppercase tracking-wide transition-colors",
                                        beatRole === r
                                            ? r === 'user'
                                                ? "bg-blue-500/20 text-blue-300"
                                                : r === 'director'
                                                    ? "bg-amber-500/20 text-amber-300"
                                                    : "bg-purple-500/20 text-purple-300"
                                            : "bg-gray-800/60 text-gray-500 hover:text-gray-300"
                                    )}
                                    title={r === 'user' ? "Add as user input (>)" : r === 'director' ? "Add as director guidance note" : "Add as narrator prose"}
                                >
                                    {r}
                                </button>
                            ))}
                        </div>
                    )}
                </div>

                {/* Active Input */}
                {inputMode === 'beat' || !onAiDirectiveChange ? (
                    <div className="flex items-center gap-1.5 flex-1 min-w-0">
                        <input
                            type="text"
                            value={beatInput}
                            onChange={(e) => onBeatInputChange(e.target.value)}
                            onKeyDown={(e) => e.key === 'Enter' && onAddBeat()}
                            aria-label="Story beat"
                            placeholder="Add a story beat..."
                            className="flex-1 bg-gray-800/60 border border-gray-700/50 rounded-lg px-3 py-1.5 text-xs sm:text-sm text-gray-200 placeholder-gray-500 focus:outline-none focus:border-indigo-500/50 min-w-0"
                        />
                        <button
                            type="button"
                            onClick={onAddBeat}
                            disabled={!beatInput.trim()}
                            className="px-3 py-1.5 bg-gray-800 text-gray-200 border border-white/10 rounded-lg text-xs font-semibold hover:bg-gray-700 disabled:opacity-40 transition-colors shrink-0"
                        >
                            Add
                        </button>
                    </div>
                ) : (
                    <div className="flex items-center gap-1.5 flex-1 min-w-0">
                        <input
                            type="text"
                            value={aiDirective || ''}
                            onChange={(e) => onAiDirectiveChange(e.target.value)}
                            onKeyDown={(e) => e.key === 'Enter' && !isStreaming && !isContinuePending && onContinue()}
                            aria-label="Direct the AI before continuing"
                            placeholder="Direct the AI before continuing — e.g. 'introduce a storm', 'heighten suspense'"
                            className="flex-1 bg-gray-800/60 border border-amber-500/30 rounded-lg px-3 py-1.5 text-xs text-gray-200 placeholder-gray-500 focus:outline-none focus:border-amber-400/60 min-w-0"
                        />
                        <div className="hidden md:flex items-center gap-1 shrink-0">
                            {DIRECTOR_PRESETS.map((p) => {
                                const isActive = aiDirective?.includes(p.text);
                                return (
                                    <button
                                        key={p.id}
                                        type="button"
                                        onClick={() => {
                                            if (isActive) {
                                                onAiDirectiveChange(aiDirective.replace(p.text, '').trim());
                                            } else {
                                                onAiDirectiveChange(aiDirective ? `${aiDirective.trim()} ${p.text}` : p.text);
                                            }
                                        }}
                                        className={clsx(
                                            "w-7 h-7 rounded-lg text-xs inline-flex items-center justify-center border transition-all",
                                            isActive
                                                ? "bg-amber-500/25 border-amber-400/50 text-amber-200 shadow-sm"
                                                : "bg-gray-800/70 border-white/5 text-gray-400 hover:text-white hover:bg-gray-700/70"
                                        )}
                                        title={`${p.label}: ${p.text}`}
                                        aria-label={p.label}
                                    >
                                        {p.symbol}
                                    </button>
                                );
                            })}
                        </div>
                        {aiDirective?.trim() && (
                            <button
                                type="button"
                                onClick={() => onAiDirectiveChange('')}
                                className="p-1.5 rounded-lg text-gray-400 hover:text-white hover:bg-white/10 transition-colors shrink-0"
                                title="Clear AI directive"
                                aria-label="Clear AI directive"
                            >
                                <X size={13} />
                            </button>
                        )}
                    </div>
                )}
            </div>
        </div>
    );
});
