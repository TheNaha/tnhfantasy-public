import React from 'react';
import clsx from 'clsx';

/**
 * Shared atmospheric shell for both Dialogue (`/chat/:id`) and Prose (`/story/:id`).
 * Provides consistent per-world mood CSS variables, soft scene backdrop vignette,
 * and Focus Mode framing without altering route URLs or data hooks.
 */
export default function PlayShell({
    mood,
    backdropUrl = null,
    tintClass = '',
    className = '',
    children,
}) {
    const accentRgb = mood?.accentRgb || '165, 180, 252';
    return (
        <div
            className={clsx('relative h-full w-full flex flex-col bg-[#0B0E14] overflow-hidden', className)}
            style={mood?.cssVars}
        >
            <div className="pointer-events-none absolute inset-0 z-0 overflow-hidden" aria-hidden="true">
                {backdropUrl ? (
                    <img
                        src={backdropUrl}
                        alt=""
                        className="w-full h-full object-cover opacity-35 scale-105 blur-[4px] transition-all duration-700"
                    />
                ) : (
                    <div
                        className="w-full h-full transition-all duration-700"
                        style={{
                            background: `radial-gradient(circle at 20% 18%, rgba(${accentRgb}, 0.14), transparent 52%), radial-gradient(circle at 82% 78%, rgba(${accentRgb}, 0.08), transparent 56%)`,
                        }}
                    />
                )}
                {tintClass && <div className={clsx('absolute inset-0 bg-gradient-to-b', tintClass)} />}
                <div className="absolute inset-0 bg-gradient-to-b from-[#0B0E14]/58 via-[#0B0E14]/40 to-[#0B0E14]/82" />
            </div>
            <div className="relative z-10 flex-1 flex flex-col min-h-0 overflow-hidden">
                {children}
            </div>
        </div>
    );
}
