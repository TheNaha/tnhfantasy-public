import { describe, it, expect } from 'vitest';
import {
    advanceTicks,
    formatWorldClock,
    phaseAtTick,
    resolveCalendar,
    tickOfPhase,
} from './worldClock';

describe('resolveCalendar legacy spread', () => {
    it('spreads bare string phases evenly over the default day', () => {
        const cal = resolveCalendar({ calendar: { day_noun: 'Day', phases: ['Dawn', 'Midday', 'Night'], era_name: null } });
        expect(cal.ticks_per_day).toBe(1440);
        expect(cal.phases).toEqual([
            { name: 'Dawn', start_tick: 0 },
            { name: 'Midday', start_tick: 480 },
            { name: 'Night', start_tick: 960 },
        ]);
        expect(phaseAtTick(cal, 479)).toBe('Dawn');
        expect(phaseAtTick(cal, 480)).toBe('Midday');
        expect(tickOfPhase(cal, 'Night')).toBe(960);
    });

    it('falls back to defaults for junk input', () => {
        const cal = resolveCalendar(null);
        expect(cal.day_noun).toBe('Day');
        expect(cal.phases).toHaveLength(6);
        expect(resolveCalendar({ calendar: 'nope' }).ticks_per_day).toBe(1440);
    });
});

describe('advanceTicks custom day shape', () => {
    const cal = resolveCalendar({
        calendar: {
            day_noun: 'Bell',
            phases: [
                { name: 'Watch', start_tick: 0 },
                { name: 'Deep', start_tick: 280 },
            ],
            hours_per_day: 14,
            minutes_per_hour: 40,
            era_name: null,
        },
    });

    it('wraps across midnight exactly', () => {
        expect(cal.ticks_per_day).toBe(560);
        expect(advanceTicks(cal, 2, 559, 1)).toEqual([3, 0]);
        expect(advanceTicks(cal, 2, 100, 500)).toEqual([3, 40]);
        expect(advanceTicks(cal, 1, 0, -50)).toEqual([1, 0]);
    });
});

describe('formatWorldClock parity with backend', () => {
    const eraCal = {
        calendar: {
            day_noun: 'Day',
            era_name: 'United Federation',
            epoch_year: 390,
            epoch_day_index: 85,
            days_per_year: 360,
            hours_per_day: 24,
            minutes_per_hour: 60,
            phases: [
                { name: 'Night Watch', start_tick: 0 },
                { name: 'Morning Watch', start_tick: 360 },
                { name: 'Evening', start_tick: 1080 },
            ],
        },
    };

    it('renders the era sentence', () => {
        expect(formatWorldClock(eraCal, 1, 554)).toBe(
            '86th day of United Federation Year 390 · 09:14 · Morning Watch',
        );
    });

    it('renders the era-less fallback', () => {
        const cal = { calendar: { day_noun: 'Bell', phases: ['Dawn', 'Night'], era_name: null } };
        expect(formatWorldClock(cal, 7, 60)).toBe('Bell 7 · 01:00 · Dawn');
    });

    it('derives tick from a legacy phase label', () => {
        expect(formatWorldClock(eraCal, 1, null, 'Morning Watch')).toBe(
            '86th day of United Federation Year 390 · 06:00 · Morning Watch',
        );
    });

    it('ordinals follow English rules', () => {
        const cal = resolveCalendar({
            calendar: {
                day_noun: 'Day',
                era_name: 'Era',
                epoch_year: 1,
                epoch_day_index: 0,
                days_per_year: 400,
                phases: [{ name: 'Day', start_tick: 0 }],
            },
        });
        expect(formatWorldClock(cal, 1, 0)).toContain('1st day of Era Year 1');
        expect(formatWorldClock(cal, 2, 0)).toContain('2nd day of Era Year 1');
        expect(formatWorldClock(cal, 3, 0)).toContain('3rd day of Era Year 1');
        expect(formatWorldClock(cal, 11, 0)).toContain('11th day of Era Year 1');
        expect(formatWorldClock(cal, 21, 0)).toContain('21st day of Era Year 1');
        expect(formatWorldClock(cal, 23, 0)).toContain('23rd day of Era Year 1');
    });
});
