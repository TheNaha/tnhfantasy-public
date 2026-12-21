import React from 'react';
import clsx from 'clsx';
import { Flame } from 'lucide-react';

const LEVELS = [
    { value: 1, label: 'Calm', active: 'bg-emerald-400 shadow-[0_0_8px_rgba(52,211,153,0.55)]', text: 'text-emerald-300' },
    { value: 2, label: 'Warm', active: 'bg-cyan-400 shadow-[0_0_8px_rgba(34,211,238,0.55)]', text: 'text-cyan-300' },
    { value: 3, label: 'Rising', active: 'bg-amber-400 shadow-[0_0_8px_rgba(251,191,36,0.55)]', text: 'text-amber-300' },
    { value: 4, label: 'High', active: 'bg-orange-500 shadow-[0_0_8px_rgba(249,115,22,0.6)]', text: 'text-orange-300' },
    { value: 5, label: 'Climax', active: 'bg-rose-500 shadow-[0_0_10px_rgba(244,63,94,0.7)]', text: 'text-rose-300' },
];

export default function TensionMeter({
    value = 2,
    onChange,
    compact = false,
    showLabel = true,
    disabled = false,
    className = '',
}) {
    const numeric = Math.max(1, Math.min(5, Math.round(Number(value) || 2)));
    const current = LEVELS[numeric - 1] || LEVELS[1];

    return (
        <div
            className={clsx(
                'inline-flex items-center gap-1.5 select-none',
                compact ? 'px-2 py-0.5 rounded-full bg-white/5 border border-white/10' : 'w-full justify-between',
                className,
            )}
            role="group"
            aria-label="Scene tension"
            data-testid="tension-meter"
        >
            {showLabel && (
                <span className={clsx('inline-flex items-center gap-1 font-semibold shrink-0', compact ? 'text-2xs' : 'text-xs', current.text)}>
                    <Flame size={compact ? 11 : 13} className="shrink-0" />
                    {!compact && <span>Tension</span>}
                    <span className="font-mono">{numeric}/5</span>
                    {!compact && <span className="text-2xs opacity-80">· {current.label}</span>}
                </span>
            )}
            <div className={clsx('flex items-center', compact ? 'gap-0.5' : showLabel ? 'gap-1 flex-1 max-w-[160px]' : 'gap-1.5 w-full')}>
                {LEVELS.map((lvl) => {
                    const filled = lvl.value <= numeric;
                    return (
                        <button
                            key={lvl.value}
                            type="button"
                            disabled={disabled || !onChange}
                            onClick={() => onChange?.(lvl.value)}
                            title={`Set scene tension to ${lvl.value}/5 (${lvl.label})`}
                            aria-label={`Set tension ${lvl.value} (${lvl.label})`}
                            aria-pressed={numeric === lvl.value}
                            className={clsx(
                                'no-touch-padding rounded-full transition-all',
                                compact ? 'h-2 w-2.5' : 'h-2.5 flex-1 min-w-[16px]',
                                filled ? current.active : 'bg-white/10 hover:bg-white/20',
                                onChange && !disabled ? 'cursor-pointer hover:scale-110' : 'cursor-default',
                            )}
                        />
                    );
                })}
            </div>
        </div>
    );
}
