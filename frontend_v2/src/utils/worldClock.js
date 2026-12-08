/**
 * World tick-clock: the frontend mirror of `services/timeline_service.py`.
 *
 * Calendars resolve identically on both sides so a moment renders the same
 * string everywhere: legacy string phases spread evenly over the day,
 * band dicts keep their start ticks, junk numerics fall back to defaults.
 * Parity cases live in `worldClock.test.js` against the backend examples.
 */

export const DEFAULT_PHASES = ['Dawn', 'Morning', 'Midday', 'Afternoon', 'Evening', 'Night'];
export const DEFAULT_DAY_NOUN = 'Day';

function posInt(value, fallback, min, max) {
    const n = Number.parseInt(value, 10);
    if (!Number.isFinite(n) || n < min) return fallback;
    return max != null && n > max ? max : n;
}

export function resolveCalendar(worldOrCalendar) {
    const cal = worldOrCalendar?.calendar ?? worldOrCalendar ?? {};
    const source = cal && typeof cal === 'object' ? cal : {};

    const dayNounRaw = source.day_noun;
    const day_noun = typeof dayNounRaw === 'string' && dayNounRaw.trim() ? dayNounRaw.trim() : DEFAULT_DAY_NOUN;
    const eraRaw = source.era_name;
    const era_name = typeof eraRaw === 'string' && eraRaw.trim() ? eraRaw.trim() : null;

    const hours_per_day = posInt(source.hours_per_day, 24, 1, 72);
    const minutes_per_hour = posInt(source.minutes_per_hour, 60, 1, 240);
    const ticks_per_day = hours_per_day * minutes_per_hour;
    const days_per_year = posInt(source.days_per_year, 360, 1, 3660);
    const epoch_day_index = posInt(source.epoch_day_index, 0, 0, null);
    const epochYearNum = Number.parseInt(source.epoch_year, 10);
    const epoch_year = Number.isFinite(epochYearNum) ? epochYearNum : 1;

    let phases = [];
    const seen = new Set();
    const raw = source.phases;
    if (Array.isArray(raw)) {
        let bandIndex = 0;
        for (const entry of raw) {
            if (typeof entry === 'string') {
                const name = entry.trim();
                if (!name || seen.has(name)) continue;
                const start = Math.floor((bandIndex * ticks_per_day) / Math.max(1, raw.length));
                bandIndex += 1;
                seen.add(name);
                phases.push({ name, start_tick: start });
            } else if (entry && typeof entry === 'object') {
                const name = typeof entry.name === 'string' ? entry.name.trim() : '';
                const startNum = Number.parseInt(entry.start_tick, 10);
                if (!name || seen.has(name) || !Number.isFinite(startNum)) continue;
                seen.add(name);
                phases.push({ name, start_tick: Math.max(0, Math.min(startNum, ticks_per_day - 1)) });
            }
        }
    }
    if (phases.length === 0) {
        phases = DEFAULT_PHASES.map((name, i) => ({
            name,
            start_tick: Math.floor((i * ticks_per_day) / DEFAULT_PHASES.length),
        }));
    }
    phases.sort((a, b) => a.start_tick - b.start_tick);

    return {
        day_noun,
        era_name,
        epoch_year,
        epoch_day_index,
        days_per_year,
        hours_per_day,
        minutes_per_hour,
        ticks_per_day,
        phases,
    };
}

/** Build a resolved calendar from a timeline payload's flat fields. */
export function calendarFromTimeline(timeline) {
    if (!timeline) return resolveCalendar(null);
    return resolveCalendar({
        day_noun: timeline.day_noun,
        era_name: timeline.era_name,
        epoch_year: timeline.epoch_year,
        epoch_day_index: timeline.epoch_day_index,
        days_per_year: timeline.days_per_year,
        hours_per_day: timeline.hours_per_day,
        minutes_per_hour: timeline.minutes_per_hour,
        phases: timeline.phases,
    });
}

export function phaseAtTick(cal, tick) {
    const bands = cal?.phases?.length ? cal.phases : resolveCalendar(null).phases;
    const t = Number.isFinite(tick) ? tick : 0;
    if (t < bands[0].start_tick) return bands[bands.length - 1].name;
    let current = bands[bands.length - 1].name;
    for (const band of bands) {
        if (band.start_tick <= t) current = band.name;
        else break;
    }
    return current;
}

export function tickOfPhase(cal, phase) {
    const bands = cal?.phases?.length ? cal.phases : resolveCalendar(null).phases;
    if (typeof phase === 'string') {
        // Legacy composite labels ("Day 1 · Evening") resolve on the last segment.
        const cleaned = phase.split(/[·,]/).pop().trim();
        const hit = bands.find((b) => b.name === cleaned);
        if (hit) return hit.start_tick;
    }
    return bands[0].start_tick;
}

export function phaseNames(cal) {
    return (cal?.phases?.length ? cal.phases : resolveCalendar(null).phases).map((b) => b.name);
}

export function advanceTicks(cal, day, tick, minutes) {
    const ticksPerDay = cal?.ticks_per_day || 1440;
    const curDay = Number.isFinite(day) && day >= 1 ? Math.floor(day) : 1;
    const curTick = Number.isFinite(tick) ? Math.max(0, Math.min(Math.floor(tick), ticksPerDay - 1)) : 0;
    const delta = Number.isFinite(minutes) ? Math.floor(minutes) : 0;
    const total = curTick + delta;
    const wraps = Math.floor(total / ticksPerDay);
    const newTick = total - wraps * ticksPerDay;
    const newDay = curDay + wraps;
    if (newDay < 1) return [1, 0];
    return [newDay, newTick];
}

export function ordinal(n) {
    const abs = Math.abs(n);
    const mod100 = abs % 100;
    let suffix = 'th';
    if (mod100 < 10 || mod100 > 20) {
        if (abs % 10 === 1) suffix = 'st';
        else if (abs % 10 === 2) suffix = 'nd';
        else if (abs % 10 === 3) suffix = 'rd';
    }
    return `${n}${suffix}`;
}

/**
 * Canonical display clock. `tick` is authoritative; pass `phase` only as a
 * legacy fallback when no tick exists yet (resolved via tickOfPhase).
 */
export function formatWorldClock(calOrWorld, day, tick, phase) {
    const cal = calOrWorld?.ticks_per_day ? calOrWorld : resolveCalendar(calOrWorld);
    const curDay = Number.isFinite(day) && day >= 1 ? Math.floor(day) : 1;
    let curTick = Number.isFinite(tick) ? Math.floor(tick) : null;
    if (curTick === null) curTick = tickOfPhase(cal, phase);
    curTick = Math.max(0, Math.min(curTick, cal.ticks_per_day - 1));

    const hours = Math.floor(curTick / cal.minutes_per_hour);
    const minutes = curTick % cal.minutes_per_hour;
    const timeStr = `${String(hours).padStart(2, '0')}:${String(minutes).padStart(2, '0')}`;
    const phaseName = phaseAtTick(cal, curTick);

    if (cal.era_name) {
        const absDay = cal.epoch_day_index + (curDay - 1);
        const year = cal.epoch_year + Math.floor(absDay / cal.days_per_year);
        const dayOfYear = (absDay % cal.days_per_year) + 1;
        return `${ordinal(dayOfYear)} ${cal.day_noun.toLowerCase()} of ${cal.era_name} Year ${year} · ${timeStr} · ${phaseName}`;
    }
    return `${cal.day_noun} ${curDay} · ${timeStr} · ${phaseName}`;
}

/** Short label for chips/headers: time + phase, no date sentence. */
export function formatTimeOfDay(calOrWorld, tick, phase) {
    const cal = calOrWorld?.ticks_per_day ? calOrWorld : resolveCalendar(calOrWorld);
    let curTick = Number.isFinite(tick) ? Math.floor(tick) : tickOfPhase(cal, phase);
    curTick = Math.max(0, Math.min(curTick, cal.ticks_per_day - 1));
    const hours = Math.floor(curTick / cal.minutes_per_hour);
    const minutes = curTick % cal.minutes_per_hour;
    return `${String(hours).padStart(2, '0')}:${String(minutes).padStart(2, '0')} · ${phaseAtTick(cal, curTick)}`;
}
