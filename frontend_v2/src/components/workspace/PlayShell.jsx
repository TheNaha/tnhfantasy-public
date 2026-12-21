import React from 'react';
import clsx from 'clsx';
import { useWorldAmbientTint } from '../../utils/worldAmbient';

/**
 * Shared atmospheric shell for both Dialogue (`/chat/:id`) and Prose (`/story/:id`).
 * Provides consistent per-world mood CSS variables, ambient cover tinting,
 * and soft scene backdrop vignette across all 4 OKLCH Atelier themes.
 */
export default function PlayShell({
    mood,
    backdropUrl = null,
    tintClass = '',
    className = '',
    children,
}) {
    useWorldAmbientTint(backdropUrl, mood?.id || '');
    const accentRgb = mood?.accentRgb || '165, 180, 252';
    return (
        <div
            className={clsx('relative h-full w-full flex flex-col atelier-canvas overflow-hidden', className)}
            style={mood?.cssVars}
        >
            <div className="pointer-events-none absolute inset-0 z-0 overflow-hidden" aria-hidden="true">
                {backdropUrl ? (
                    <img
                        src={backdropUrl}
                        alt=""
                        className="w-full h-full object-cover opacity-30 scale-105 blur-[5px] transition-all duration-700"
                    />
                ) : (
                    <div
                        className="w-full h-full transition-all duration-700"
                        style={{
                            background: `radial-gradient(circle at 20% 18%, color-mix(in oklch, var(--atelier-accent) 16%, transparent), transparent 52%), radial-gradient(circle at 82% 78%, rgba(${accentRgb}, 0.08), transparent 56%)`,
                        }}
                    />
                )}
                {tintClass && <div className={clsx('absolute inset-0 bg-gradient-to-b', tintClass)} />}
                <div
                    className="absolute inset-0"
                    style={{
                        background:
                            'linear-gradient(to bottom, color-mix(in oklch, var(--atelier-canvas) 62%, transparent), color-mix(in oklch, var(--atelier-canvas) 44%, transparent) 48%, color-mix(in oklch, var(--atelier-canvas) 86%, transparent))',
                    }}
                />
            </div>
            <div className="relative z-10 flex-1 flex flex-col min-h-0 overflow-hidden">
                {children}
            </div>
        </div>
    );
}
