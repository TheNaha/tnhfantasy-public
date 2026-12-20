import React, { useMemo, useRef, useState } from 'react';
import ClockDial from './WorldClock';
import { formatWorldClock, resolveCalendar } from '../../utils/worldClock';

/**
 * Visual calendar editor: the day as a strip of hour cells, phase bands as
 * colored spans with draggable boundaries, rename via legend chips.
 *
 * Props:
 *   value    — raw calendar-ish object ({day_noun, era_name, epoch_year,
 *              epoch_day_index, days_per_year, hours_per_day,
 *              minutes_per_hour, phases:[{name,start_tick}] | string[]})
 *   onChange — receives a NEW resolved-shape calendar object (bands as
 *              dicts) on every edit; the parent stores it verbatim.
 *
 * Boundaries snap to whole hours (multiples of minutes_per_hour) so the
 * strip stays legible at any scale; the dial preview shows the exact tick.
 */
const BAND_COLORS = ['#f59e0b', '#38bdf8', '#34d399', '#f472b6', '#a78bfa', '#fb923c', '#2dd4bf', '#facc15'];

export default function CalendarStripEditor({ value, onChange }) {
    const cal = useMemo(() => resolveCalendar(value || {}), [value]);
    const [previewTick, setPreviewTick] = useState(0);
    const stripRef = useRef(null);
    const dragRef = useRef(null);

    const emit = (next) => {
        if (onChange) onChange(next);
    };

    const setField = (key, fieldValue) => {
        if (key === 'hours_per_day' || key === 'minutes_per_hour') {
            const nextHours = key === 'hours_per_day' ? fieldValue : cal.hours_per_day;
            const nextMins = key === 'minutes_per_hour' ? fieldValue : cal.minutes_per_hour;
            const oldTicks = cal.ticks_per_day || 1440;
            const newTicks = Math.max(1, nextHours * nextMins);
            const scaled = cal.phases.map((b, i) => {
                if (i === 0) return { ...b, start_tick: 0 };
                const raw = Math.round(((b.start_tick / oldTicks) * newTicks) / nextMins) * nextMins;
                return { ...b, start_tick: Math.max(nextMins, Math.min(raw, newTicks - nextMins)) };
            });
            // Keep boundaries strictly increasing so no phase collapses to 0 width
            for (let i = 1; i < scaled.length; i++) {
                const maxStart = newTicks - (scaled.length - i) * nextMins;
                if (scaled[i].start_tick <= scaled[i - 1].start_tick) {
                    scaled[i] = { ...scaled[i], start_tick: Math.min(scaled[i - 1].start_tick + nextMins, Math.max(0, maxStart)) };
                }
            }
            emit({ ...cal, [key]: fieldValue, ticks_per_day: newTicks, phases: scaled });
            return;
        }
        emit({ ...cal, [key]: fieldValue, phases: cal.phases });
    };

    const renameBand = (index, name) => {
        const clean = name.trim();
        if (!clean) return;
        const phases = cal.phases.map((b, i) => (i === index ? { ...b, name: clean } : b));
        emit({ ...cal, phases });
    };

    const moveBoundary = (bandIndex, clientX) => {
        const strip = stripRef.current;
        if (!strip) return;
        const rect = strip.getBoundingClientRect();
        const frac = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
        const ticks = cal.ticks_per_day;
        const step = cal.minutes_per_hour;
        let next = Math.round((frac * ticks) / step) * step;
        next = Math.max(step, Math.min(next, ticks - step));
        const phases = cal.phases.map((b, i) => (i === bandIndex ? { ...b, start_tick: next } : b));
        phases.sort((a, b) => a.start_tick - b.start_tick);
        emit({ ...cal, phases });
    };

    const onBoundaryPointerDown = (bandIndex) => (event) => {
        event.preventDefault();
        dragRef.current = bandIndex;
        const move = (ev) => moveBoundary(bandIndex, ev.clientX);
        const up = () => {
            dragRef.current = null;
            window.removeEventListener('pointermove', move);
            window.removeEventListener('pointerup', up);
        };
        window.addEventListener('pointermove', move);
        window.addEventListener('pointerup', up);
    };

    const addBand = () => {
        const name = `Phase ${cal.phases.length + 1}`;
        const start = Math.floor(cal.ticks_per_day / 2);
        const phases = [...cal.phases, { name, start_tick: start }].sort((a, b) => a.start_tick - b.start_tick);
        emit({ ...cal, phases });
    };

    const removeBand = (index) => {
        if (cal.phases.length <= 1) return;
        const phases = cal.phases.filter((_, i) => i !== index);
        emit({ ...cal, phases });
    };

    const numberField = (label, key, { min, max, step = 1, hint }) => (
        <label className="block">
            <span className="block text-2xs font-bold uppercase tracking-wider text-gray-400 mb-1">{label}</span>
            <input
                type="number"
                min={min}
                max={max}
                step={step}
                value={cal[key] ?? ''}
                onChange={(e) => {
                    const v = Number.parseInt(e.target.value, 10);
                    if (Number.isFinite(v)) setField(key, v);
                }}
                className="w-full px-2 py-1.5 bg-gray-800 border border-white/10 rounded-lg text-2xs text-gray-200"
                aria-label={label}
            />
            {hint && <span className="block text-2xs text-gray-500 mt-0.5">{hint}</span>}
        </label>
    );

    return (
        <div className="space-y-3" data-testid="calendar-strip-editor">
            {/* Day strip */}
            <div>
                <div className="flex items-center justify-between mb-1">
                    <span className="text-2xs font-bold uppercase tracking-wider text-gray-400">Day shape</span>
                    <button
                        type="button"
                        onClick={addBand}
                        className="text-2xs text-cyan-300 hover:text-cyan-200 font-semibold"
                    >
                        + Add phase
                    </button>
                </div>
                <div
                    ref={stripRef}
                    className="relative h-9 rounded-lg overflow-visible border border-white/10 bg-gray-900"
                    role="group"
                    aria-label="Phase bands across one day"
                >
                    {cal.phases.map((band, i) => {
                        const end = i + 1 < cal.phases.length ? cal.phases[i + 1].start_tick : cal.ticks_per_day;
                        const left = (band.start_tick / cal.ticks_per_day) * 100;
                        const width = ((end - band.start_tick) / cal.ticks_per_day) * 100;
                        return (
                            <div
                                key={`${band.name}-${i}`}
                                className="absolute inset-y-0 flex items-center justify-center overflow-hidden"
                                style={{
                                    left: `${left}%`,
                                    width: `${width}%`,
                                    backgroundColor: BAND_COLORS[i % BAND_COLORS.length],
                                    opacity: 0.85,
                                    borderRight: i + 1 < cal.phases.length ? '1px solid rgba(0,0,0,0.4)' : undefined,
                                }}
                                title={`${band.name} · tick ${band.start_tick}–${end - 1}`}
                            >
                                {width > 9 && (
                                    <span className="text-2xs font-bold text-black/70 px-1 truncate">{band.name}</span>
                                )}
                            </div>
                        );
                    })}
                    {cal.phases.slice(1).map((band, i) => (
                        <button
                            key={`handle-${band.name}-${i}`}
                            type="button"
                            aria-label={`Drag boundary for ${band.name}`}
                            onPointerDown={onBoundaryPointerDown(i + 1)}
                            className="absolute top-0 bottom-0 w-2.5 -ml-1 cursor-ew-resize bg-transparent hover:bg-white/30 rounded"
                            style={{ left: `${(band.start_tick / cal.ticks_per_day) * 100}%`, zIndex: 2 }}
                        />
                    ))}
                    <div
                        className="absolute top-0 bottom-0 w-0.5 bg-white pointer-events-none"
                        style={{ left: `${(previewTick / cal.ticks_per_day) * 100}%`, zIndex: 3 }}
                    />
                </div>
                <div className="flex justify-between text-2xs text-gray-500 mt-0.5">
                    <span>00:00</span>
                    <span>
                        {cal.hours_per_day}h × {cal.minutes_per_hour}m = {cal.ticks_per_day} ticks/day
                    </span>
                    <span>
                        {String(cal.hours_per_day - 1).padStart(2, '0')}:
                        {String(cal.minutes_per_hour - 1).padStart(2, '0')}
                    </span>
                </div>
            </div>

            {/* Phase legend / rename */}
            <div className="flex flex-wrap gap-1.5">
                {cal.phases.map((band, i) => (
                    <span
                        key={`${band.name}-${i}`}
                        className="inline-flex items-center gap-1 rounded-full border border-white/10 bg-gray-800/80 pl-2 pr-1 py-0.5"
                    >
                        <span
                            className="inline-block w-2 h-2 rounded-full"
                            style={{ backgroundColor: BAND_COLORS[i % BAND_COLORS.length] }}
                        />
                        <input
                            value={band.name}
                            onChange={(e) => renameBand(i, e.target.value)}
                            aria-label={`Phase ${i + 1} name`}
                            className="bg-transparent text-2xs text-gray-200 w-20 focus:outline-none"
                        />
                        <button
                            type="button"
                            onClick={() => removeBand(i)}
                            disabled={cal.phases.length <= 1}
                            aria-label={`Remove phase ${band.name}`}
                            className="text-gray-500 hover:text-red-300 disabled:opacity-30 px-1 text-2xs"
                        >
                            ×
                        </button>
                    </span>
                ))}
            </div>

            {/* Numeric shape */}
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
                {numberField('Hours / day', 'hours_per_day', { min: 4, max: 48 })}
                {numberField('Minutes / hour', 'minutes_per_hour', { min: 20, max: 120, step: 10 })}
                {numberField('Days / year', 'days_per_year', { min: 1, max: 3660 })}
                {numberField('Epoch day', 'epoch_day_index', { min: 0, max: 100000, hint: `${cal.day_noun || 'Day'}s before "${cal.day_noun || 'Day'} 1"` })}
                {numberField('Epoch year', 'epoch_year', { min: 0, max: 99999 })}
            </div>

            {/* Live preview */}
            <div className="flex items-center gap-4 rounded-lg border border-white/10 bg-gray-900/60 px-3 py-2">
                <ClockDial cal={cal} tick={previewTick} onChange={setPreviewTick} size={84} />
                <div className="min-w-0">
                    <div className="text-2xs font-bold uppercase tracking-wider text-gray-400 mb-0.5">Preview</div>
                    <div className="text-xs text-gray-200" data-testid="calendar-preview">
                        {formatWorldClock(cal, 1, previewTick)}
                    </div>
                    <div className="text-2xs text-gray-500">
                        Drag the dial — day 1 at this tick renders exactly like this in timelines.
                    </div>
                </div>
            </div>
        </div>
    );
}
