import React, { useCallback, useRef } from 'react';
import { phaseAtTick } from '../../utils/worldClock';

/**
 * Circular day dial: phase bands as colored arcs, a hand at the current
 * tick, drag to scrub (writes ticks when `onChange` is given).
 *
 * Angles: tick 0 (midnight) at top (-90deg), increasing clockwise.
 * Band colors come from a fixed palette by band index — stable per world
 * layout, not per phase name, so renaming a phase keeps its color.
 */
const BAND_COLORS = ['#f59e0b', '#38bdf8', '#34d399', '#f472b6', '#a78bfa', '#fb923c', '#2dd4bf', '#facc15'];

export default function ClockDial({ cal, tick, onChange, size = 160, showLabels = true }) {
    const svgRef = useRef(null);
    const ticksPerDay = cal?.ticks_per_day || 1440;
    const bands = cal?.phases?.length ? cal.phases : [{ name: '', start_tick: 0 }];
    const minutesPerHour = cal?.minutes_per_hour || 60;
    const hoursPerDay = cal?.hours_per_day || 24;

    const clampedTick = Math.max(0, Math.min(Math.floor(tick ?? 0), ticksPerDay - 1));
    const frac = ticksPerDay > 0 ? clampedTick / ticksPerDay : 0;
    const handAngle = -90 + frac * 360;

    const center = size / 2;
    const outerR = size / 2 - 4;
    const bandR = outerR;
    const bandInnerR = outerR * 0.72;

    const polar = (angleDeg, radius) => {
        const rad = ((angleDeg - 90) * Math.PI) / 180;
        return [center + radius * Math.cos(rad), center + radius * Math.sin(rad)];
    };

    const arcPath = (startTick, endTick) => {
        const a0 = (startTick / ticksPerDay) * 360;
        const a1 = (endTick / ticksPerDay) * 360;
        const [x0, y0] = polar(a0, bandR);
        const [x1, y1] = polar(a1, bandR);
        const [x2, y2] = polar(a1, bandInnerR);
        const [x3, y3] = polar(a0, bandInnerR);
        const large = a1 - a0 > 180 ? 1 : 0;
        return `M ${x0} ${y0} A ${bandR} ${bandR} 0 ${large} 1 ${x1} ${y1} L ${x2} ${y2} A ${bandInnerR} ${bandInnerR} 0 ${large} 0 ${x3} ${y3} Z`;
    };

    const tickFromEvent = useCallback(
        (event) => {
            const svg = svgRef.current;
            if (!svg) return null;
            const rect = svg.getBoundingClientRect();
            const x = event.clientX - rect.left - center;
            const y = event.clientY - rect.top - center;
            let angle = (Math.atan2(y, x) * 180) / Math.PI + 90;
            if (angle < 0) angle += 360;
            return Math.floor((angle / 360) * ticksPerDay) % ticksPerDay;
        },
        [ticksPerDay, center],
    );

    const handlePointerDown = (event) => {
        if (!onChange) return;
        const next = tickFromEvent(event);
        if (next == null) return;
        onChange(next);
        const move = (ev) => {
            const v = tickFromEvent(ev);
            if (v != null) onChange(v);
        };
        const up = () => {
            window.removeEventListener('pointermove', move);
            window.removeEventListener('pointerup', up);
        };
        window.addEventListener('pointermove', move);
        window.addEventListener('pointerup', up);
    };

    const [handX, handY] = polar(handAngle + 90, outerR * 0.62);
    const phaseName = phaseAtTick(cal, clampedTick);
    const hour = Math.floor(clampedTick / minutesPerHour);
    const minute = clampedTick % minutesPerHour;
    const title = `${String(hour).padStart(2, '0')}:${String(minute).padStart(2, '0')} · ${phaseName}`;

    return (
        <div className="inline-flex flex-col items-center gap-1" data-testid="clock-dial">
            <svg
                ref={svgRef}
                width={size}
                height={size}
                viewBox={`0 0 ${size} ${size}`}
                role={onChange ? 'slider' : 'img'}
                aria-label={onChange ? `Time of day: ${title}. Drag to scrub.` : `Time of day: ${title}`}
                aria-valuemin={0}
                aria-valuemax={ticksPerDay - 1}
                aria-valuenow={clampedTick}
                className={onChange ? 'cursor-pointer touch-none select-none' : ''}
                onPointerDown={handlePointerDown}
            >
                {bands.map((band, i) => {
                    const end = i + 1 < bands.length ? bands[i + 1].start_tick : ticksPerDay;
                    const isCurrent = phaseName === band.name;
                    return (
                        <path
                            key={`${band.name}-${i}`}
                            d={arcPath(band.start_tick, end)}
                            fill={BAND_COLORS[i % BAND_COLORS.length]}
                            fillOpacity={isCurrent ? 0.95 : 0.35}
                            stroke="rgba(0,0,0,0.35)"
                            strokeWidth={0.75}
                        >
                            <title>{band.name}</title>
                        </path>
                    );
                })}
                {Array.from({ length: hoursPerDay }, (_, h) => {
                    const a = (h / hoursPerDay) * 360;
                    const [x1, y1] = polar(a, bandInnerR - 3);
                    const [x2, y2] = polar(a, bandInnerR - (h % 6 === 0 ? 9 : 6));
                    return (
                        <line
                            key={h}
                            x1={x1}
                            y1={y1}
                            x2={x2}
                            y2={y2}
                            stroke="rgba(255,255,255,0.35)"
                            strokeWidth={h % 6 === 0 ? 1.5 : 1}
                        />
                    );
                })}
                <line
                    x1={center}
                    y1={center}
                    x2={handX}
                    y2={handY}
                    stroke="#fff"
                    strokeWidth={2.5}
                    strokeLinecap="round"
                />
                <circle cx={center} cy={center} r={size * 0.035} fill="#fff" />
            </svg>
            {showLabels && (
                <div className="text-center leading-tight">
                    <div className="text-sm font-semibold text-gray-100 tabular-nums" data-testid="clock-dial-time">
                        {String(hour).padStart(2, '0')}:{String(minute).padStart(2, '0')}
                    </div>
                    <div className="text-2xs text-gray-400">{phaseName}</div>
                </div>
            )}
        </div>
    );
}
