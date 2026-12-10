import React, { useEffect, useRef, useState } from 'react';
import clsx from 'clsx';
import { SlidersHorizontal, Thermometer, Maximize2, Compass, Bot, Eye, Target, RotateCcw, ArrowRight, X } from 'lucide-react';
import TensionMeter from './TensionMeter';
import { hasOpenEscapeDialog } from '../../hooks/useEscapeKey';

const NARRATIVE_MODES = [
    { id: 'steered', label: 'Steered', symbol: '🧭', active: 'bg-emerald-500/20 border-emerald-400/50 text-emerald-200' },
    { id: 'wild', label: 'Wild', symbol: '⚡', active: 'bg-amber-500/20 border-amber-400/50 text-amber-200' },
    { id: 'manual', label: 'Manual', symbol: '🔒', active: 'bg-indigo-500/20 border-indigo-400/50 text-indigo-200' },
    { id: 'off', label: 'Off', symbol: '⏸', active: 'bg-gray-600/30 border-gray-500/50 text-gray-200' },
];

const POV_OPTIONS = [
    { id: 'first', label: '1st' },
    { id: 'second', label: '2nd' },
    { id: 'third', label: '3rd' },
];

const WORD_GOALS = [500, 1000, 2000, 3000];

export default function QuickTunePopover({
    mode = 'chat', // 'chat' | 'story'
    temperature,
    maxOutputTokens,
    tension = 2,
    directorEnabled = true,
    directorMode = 'steered',
    maxAutonomousTurns = 2,
    pov = 'third',
    wordCountGoal = null,
    onUpdate,
    onUpdateTension,
    onOpenFullSettings,
    placement = 'top', // 'top' | 'bottom'
    className = '',
}) {
    const [open, setOpen] = useState(false);
    const [tempDraft, setTempDraft] = useState(temperature ?? 0.8);
    const [tokensDraft, setTokensDraft] = useState(maxOutputTokens ?? 1024);
    const [turnsDraft, setTurnsDraft] = useState(maxAutonomousTurns ?? 2);
    const rootRef = useRef(null);

    useEffect(() => {
        if (typeof temperature === 'number') setTempDraft(temperature);
    }, [temperature]);
    useEffect(() => {
        if (typeof maxOutputTokens === 'number') setTokensDraft(maxOutputTokens);
    }, [maxOutputTokens]);
    useEffect(() => {
        if (typeof maxAutonomousTurns === 'number') setTurnsDraft(maxAutonomousTurns);
    }, [maxAutonomousTurns]);

    useEffect(() => {
        if (!open) return;
        const onKey = (e) => {
            if (e.key === 'Escape' && !hasOpenEscapeDialog()) setOpen(false);
        };
        const onClickOutside = (e) => {
            if (rootRef.current && !rootRef.current.contains(e.target)) setOpen(false);
        };
        window.addEventListener('keydown', onKey);
        document.addEventListener('mousedown', onClickOutside);
        return () => {
            window.removeEventListener('keydown', onKey);
            document.removeEventListener('mousedown', onClickOutside);
        };
    }, [open]);

    const activeNarrativeMode = directorEnabled === false ? 'off' : (directorMode || 'steered');

    return (
        <div ref={rootRef} className={clsx('relative inline-flex', className)}>
            <button
                type="button"
                onClick={() => setOpen((v) => !v)}
                aria-label="Quick tune AI & scene settings"
                aria-expanded={open}
                data-testid="quick-tune-trigger"
                className={clsx(
                    'inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium border transition-colors',
                    open
                        ? 'bg-cyan-500/20 text-cyan-200 border-cyan-400/40'
                        : 'bg-white/5 text-gray-300 border-white/10 hover:bg-white/10 hover:text-white',
                )}
                title="Quick Tune: Temperature, Length, Tension & Mode sliders"
            >
                <SlidersHorizontal size={13} />
                <span className="hidden sm:inline">Tune</span>
            </button>

            {open && (
                <div
                    role="dialog"
                    aria-label="Quick tune controls"
                    data-testid="quick-tune-popover"
                    className={clsx(
                        'absolute right-0 w-80 max-w-[92vw] rounded-2xl border border-white/15 bg-gray-900/95 backdrop-blur-xl shadow-2xl p-4 space-y-4 z-40 text-xs',
                        placement === 'top' ? 'bottom-full mb-2' : 'top-full mt-2',
                    )}
                >
                    <div className="flex items-center justify-between border-b border-white/10 pb-2">
                        <span className="font-bold uppercase tracking-wider text-cyan-300 flex items-center gap-1.5">
                            <SlidersHorizontal size={12} /> Live Stage Tuning
                        </span>
                        <div className="flex items-center gap-1">
                            <button
                                type="button"
                                onClick={() => {
                                    setTempDraft(0.8);
                                    setTokensDraft(1024);
                                    onUpdate?.({ temperature: null, max_output_tokens: null });
                                }}
                                className="p-1 text-gray-400 hover:text-white rounded"
                                title="Reset sampling to model defaults"
                                aria-label="Reset sampling defaults"
                            >
                                <RotateCcw size={12} />
                            </button>
                            <button
                                type="button"
                                onClick={() => setOpen(false)}
                                className="p-1 text-gray-400 hover:text-white rounded"
                                aria-label="Close quick tune"
                            >
                                <X size={13} />
                            </button>
                        </div>
                    </div>

                    {/* Scene Tension 1-5 */}
                    {onUpdateTension && (
                        <div className="space-y-1.5">
                            <TensionMeter value={tension} onChange={onUpdateTension} />
                        </div>
                    )}

                    {/* Temperature Slider */}
                    <div className="space-y-1.5">
                        <div className="flex items-center justify-between">
                            <label htmlFor="qt-temp" className="text-gray-300 font-medium flex items-center gap-1.5">
                                <Thermometer size={12} className="text-amber-400" /> Temperature
                            </label>
                            <span className="font-mono text-amber-300 bg-amber-500/10 border border-amber-500/20 px-1.5 py-0.5 rounded text-[11px]">
                                {Number(tempDraft).toFixed(2)}
                            </span>
                        </div>
                        <input
                            id="qt-temp"
                            type="range"
                            min="0"
                            max="2"
                            step="0.05"
                            value={tempDraft}
                            onChange={(e) => setTempDraft(parseFloat(e.target.value))}
                            onMouseUp={(e) => onUpdate?.({ temperature: parseFloat(e.currentTarget.value) })}
                            onTouchEnd={(e) => onUpdate?.({ temperature: parseFloat(e.currentTarget.value) })}
                            onKeyUp={(e) => onUpdate?.({ temperature: parseFloat(e.currentTarget.value) })}
                            className="w-full accent-amber-400 cursor-pointer h-1.5 bg-gray-800 rounded-lg"
                        />
                        <div className="flex justify-between text-[10px] text-gray-500">
                            <span>Precise</span>
                            <span>Balanced</span>
                            <span>Wild</span>
                        </div>
                    </div>

                    {/* Max Output Tokens Slider */}
                    <div className="space-y-1.5">
                        <div className="flex items-center justify-between">
                            <label htmlFor="qt-tokens" className="text-gray-300 font-medium flex items-center gap-1.5">
                                <Maximize2 size={12} className="text-cyan-400" /> Response Length
                            </label>
                            <span className="font-mono text-cyan-300 bg-cyan-500/10 border border-cyan-500/20 px-1.5 py-0.5 rounded text-[11px]">
                                {tokensDraft} tok
                            </span>
                        </div>
                        <input
                            id="qt-tokens"
                            type="range"
                            min="128"
                            max="4096"
                            step="64"
                            value={tokensDraft}
                            onChange={(e) => setTokensDraft(parseInt(e.target.value, 10))}
                            onMouseUp={(e) => onUpdate?.({ max_output_tokens: parseInt(e.currentTarget.value, 10) })}
                            onTouchEnd={(e) => onUpdate?.({ max_output_tokens: parseInt(e.currentTarget.value, 10) })}
                            onKeyUp={(e) => onUpdate?.({ max_output_tokens: parseInt(e.currentTarget.value, 10) })}
                            className="w-full accent-cyan-400 cursor-pointer h-1.5 bg-gray-800 rounded-lg"
                        />
                    </div>

                    {/* Chat-specific Narrative Mode & Autonomous Turns */}
                    {mode === 'chat' && (
                        <>
                            <div className="space-y-1.5">
                                <div className="text-gray-300 font-medium flex items-center gap-1.5">
                                    <Compass size={12} className="text-emerald-400" /> Director Mode
                                </div>
                                <div className="grid grid-cols-4 gap-1">
                                    {NARRATIVE_MODES.map((m) => (
                                        <button
                                            key={m.id}
                                            type="button"
                                            onClick={() => {
                                                if (m.id === 'off') onUpdate?.({ director_enabled: false });
                                                else onUpdate?.({ director_enabled: true, director_mode: m.id });
                                            }}
                                            className={clsx(
                                                'py-1.5 px-1 rounded-lg border text-[11px] font-semibold flex flex-col items-center gap-0.5 transition-colors',
                                                activeNarrativeMode === m.id
                                                    ? m.active
                                                    : 'bg-gray-800/60 border-white/10 text-gray-400 hover:text-gray-200',
                                            )}
                                        >
                                            <span aria-hidden="true">{m.symbol}</span>
                                            <span>{m.label}</span>
                                        </button>
                                    ))}
                                </div>
                            </div>

                            <div className="space-y-1.5">
                                <div className="flex items-center justify-between">
                                    <label htmlFor="qt-turns" className="text-gray-300 font-medium flex items-center gap-1.5">
                                        <Bot size={12} className="text-purple-400" /> Auto-Chain Turns
                                    </label>
                                    <span className="font-mono text-purple-300 text-[11px]">{turnsDraft}</span>
                                </div>
                                <input
                                    id="qt-turns"
                                    type="range"
                                    min="1"
                                    max="4"
                                    step="1"
                                    value={turnsDraft}
                                    onChange={(e) => setTurnsDraft(parseInt(e.target.value, 10))}
                                    onMouseUp={(e) => onUpdate?.({ max_autonomous_turns: parseInt(e.currentTarget.value, 10) })}
                                    onTouchEnd={(e) => onUpdate?.({ max_autonomous_turns: parseInt(e.currentTarget.value, 10) })}
                                    onKeyUp={(e) => onUpdate?.({ max_autonomous_turns: parseInt(e.currentTarget.value, 10) })}
                                    className="w-full accent-purple-400 cursor-pointer h-1.5 bg-gray-800 rounded-lg"
                                />
                            </div>
                        </>
                    )}

                    {/* Story-specific POV & Word Goal */}
                    {mode === 'story' && (
                        <>
                            <div className="space-y-1.5">
                                <div className="text-gray-300 font-medium flex items-center gap-1.5">
                                    <Eye size={12} className="text-indigo-400" /> Narrative POV
                                </div>
                                <div className="grid grid-cols-3 gap-1.5">
                                    {POV_OPTIONS.map((opt) => (
                                        <button
                                            key={opt.id}
                                            type="button"
                                            onClick={() => onUpdate?.({ pov: opt.id })}
                                            className={clsx(
                                                'py-1.5 rounded-lg border text-xs font-semibold transition-colors',
                                                (pov || 'third') === opt.id
                                                    ? 'bg-indigo-500/25 border-indigo-400/50 text-indigo-200'
                                                    : 'bg-gray-800/60 border-white/10 text-gray-400 hover:text-gray-200',
                                            )}
                                        >
                                            {opt.label} Person
                                        </button>
                                    ))}
                                </div>
                            </div>

                            <div className="space-y-1.5">
                                <div className="text-gray-300 font-medium flex items-center gap-1.5">
                                    <Target size={12} className="text-emerald-400" /> Chapter Word Goal
                                </div>
                                <div className="grid grid-cols-4 gap-1">
                                    {WORD_GOALS.map((g) => (
                                        <button
                                            key={g}
                                            type="button"
                                            onClick={() => onUpdate?.({ word_count_goal: wordCountGoal === g ? null : g })}
                                            className={clsx(
                                                'py-1 rounded-lg border text-[11px] font-mono transition-colors',
                                                wordCountGoal === g
                                                    ? 'bg-emerald-500/20 border-emerald-400/50 text-emerald-200'
                                                    : 'bg-gray-800/60 border-white/10 text-gray-400 hover:text-gray-200',
                                            )}
                                        >
                                            {g}
                                        </button>
                                    ))}
                                </div>
                            </div>
                        </>
                    )}

                    {onOpenFullSettings && (
                        <button
                            type="button"
                            onClick={() => { setOpen(false); onOpenFullSettings(); }}
                            className="w-full pt-2 border-t border-white/10 flex items-center justify-between text-cyan-300 hover:text-cyan-200 font-medium"
                        >
                            <span>All AI, Model &amp; Gate Settings</span>
                            <ArrowRight size={13} />
                        </button>
                    )}
                </div>
            )}
        </div>
    );
}
