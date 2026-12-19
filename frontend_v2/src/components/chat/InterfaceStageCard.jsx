import React from 'react';
import { Terminal, Sparkles, Zap } from 'lucide-react';

/**
 * Adaptive Left Stage Card for non-living `interface` / `object` / `entity`
 * cards (e.g. `command_line.png`). Replaces the human portrait + mood stage
 * with a diegetic terminal / artifact console bound to the player's persona.
 */
export default function InterfaceStageCard({
    entity,
    lensState = {},
    onInsertCommand,
    onInspect,
}) {
    if (!entity) return null;
    const sandbox = lensState?.interface_sandbox || {};
    const activeEffects = Array.isArray(sandbox.active_effects) ? sandbox.active_effects : [];
    const quickCommands = [
        '/help',
        '/status',
        '/inspect surroundings',
        '/time',
    ];

    return (
        <div className="w-full h-[68vh] max-h-[580px] rounded-3xl overflow-hidden border border-emerald-400/30 bg-[#060D12]/90 backdrop-blur-xl shadow-2xl flex flex-col font-mono">
            {/* Console Header */}
            <div className="px-4 py-3 border-b border-emerald-400/20 bg-emerald-950/30 space-y-1.5">
                <div className="flex items-center gap-2 min-w-0">
                    <Terminal size={15} className="text-emerald-400 shrink-0" />
                    <span className="text-xs font-bold text-emerald-200 truncate tracking-wide">
                        {entity.name}
                    </span>
                </div>
                <span className="inline-flex text-3xs px-2 py-0.5 rounded-full bg-emerald-500/20 border border-emerald-400/30 text-emerald-300 uppercase tracking-wider">
                    {entity.binding_scope === 'user' ? 'Bound to You' : 'Interface'}
                </span>
            </div>

            {/* Console Body */}
            <div className="flex-1 overflow-y-auto p-4 space-y-4 text-xs custom-scrollbar">
                <div className="space-y-1.5">
                    <div className="text-3xs uppercase tracking-widest text-emerald-400/70">
                        &gt; SYSTEM SPEC
                    </div>
                    <p className="text-emerald-100/85 leading-relaxed font-sans text-xs">
                        {entity.role_function || entity.summary || 'Non-living interface / bound artifact active in this world.'}
                    </p>
                </div>

                <div className="space-y-1.5">
                    <div className="text-3xs uppercase tracking-widest text-emerald-400/70 flex items-center gap-1">
                        <Zap size={11} /> ACTIVE EFFECTS
                    </div>
                    {activeEffects.length > 0 ? (
                        <ul className="space-y-1">
                            {activeEffects.map((eff, idx) => (
                                <li
                                    key={idx}
                                    className="px-2.5 py-1.5 rounded-lg bg-emerald-500/10 border border-emerald-400/20 text-emerald-200 text-2xs"
                                >
                                    {typeof eff === 'string' ? eff : JSON.stringify(eff)}
                                </li>
                            ))}
                        </ul>
                    ) : (
                        <div className="px-2.5 py-2 rounded-lg bg-black/40 border border-white/5 text-gray-500 text-2xs">
                            Ready — awaiting command input.
                        </div>
                    )}
                </div>

                {onInsertCommand && (
                    <div className="space-y-1.5">
                        <div className="text-3xs uppercase tracking-widest text-emerald-400/70 flex items-center gap-1">
                            <Sparkles size={11} /> QUICK COMMANDS
                        </div>
                        <div className="flex flex-wrap gap-1.5">
                            {quickCommands.map((cmd) => (
                                <button
                                    key={cmd}
                                    type="button"
                                    onClick={() => onInsertCommand(cmd)}
                                    className="px-2 py-1 rounded-md bg-emerald-500/10 hover:bg-emerald-500/25 border border-emerald-400/25 text-emerald-200 text-2xs transition-colors"
                                >
                                    {cmd}
                                </button>
                            ))}
                        </div>
                    </div>
                )}
            </div>

            {onInspect && (
                <button
                    type="button"
                    onClick={onInspect}
                    className="px-4 py-2.5 border-t border-emerald-400/15 bg-emerald-950/20 hover:bg-emerald-900/30 text-2xs text-emerald-300 text-center transition-colors"
                >
                    Inspect Full Spec &amp; Rules
                </button>
            )}
        </div>
    );
}
