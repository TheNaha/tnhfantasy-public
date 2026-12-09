import { describe, it, expect } from 'vitest';
import { buildMacroCtx, resolveMacroDisplay, scanMacros } from './macroTokens';

describe('scanMacros', () => {
    it('finds known double-brace macros with spans', () => {
        const spans = scanMacros('Hello {{user}}, meet {{char}}.');
        expect(spans).toHaveLength(2);
        expect(spans[0]).toMatchObject({ kind: 'user', known: true, raw: '{{user}}' });
        expect(spans[1]).toMatchObject({ kind: 'char', known: true, raw: '{{char}}' });
        expect(spans[0].start).toBe(6);
        expect(spans[0].end).toBe(14);
    });

    it('is case-insensitive on names', () => {
        const spans = scanMacros('{{USER}} and {{Char}}');
        expect(spans.map((s) => s.kind)).toEqual(['user', 'char']);
    });

    it('classifies unknown macros as not known', () => {
        const spans = scanMacros('{{banana}} stays');
        expect(spans).toHaveLength(1);
        expect(spans[0].known).toBe(false);
        expect(spans[0].kind).toBe('unknown');
    });

    it('scans rolled macros with arguments', () => {
        const spans = scanMacros('roll {{roll::2d6}} or pick {{random::a::b}}');
        expect(spans.map((s) => s.kind)).toEqual(['roll', 'random']);
        expect(spans[0].known).toBe(true);
    });

    it('scans nested macros as one outer span', () => {
        const spans = scanMacros('{{random::{{char}}::{{user}}}}');
        expect(spans).toHaveLength(1);
        expect(spans[0].kind).toBe('random');
        expect(spans[0].raw).toBe('{{random::{{char}}::{{user}}}}');
    });

    it('scans legacy single-brace user/char only', () => {
        const spans = scanMacros('Hi {user}, {char} waved. {unknown} stayed.');
        expect(spans.map((s) => s.kind)).toEqual(['user', 'char']);
    });

    it('ignores plain braces and unclosed macros', () => {
        expect(scanMacros('{"a": 1} and {{oops')).toEqual([]);
        expect(scanMacros('')).toEqual([]);
        expect(scanMacros(null)).toEqual([]);
    });

    it('stays linear on pathological unclosed-brace input', () => {
        // 5000 unclosed opens used to cost ~2.8s (quadratic re-search
        // per failed open). The bound here is generous for slow CI but
        // two orders below the old behavior.
        const evil = '{{'.repeat(5000) + '{{random::' + 'a::'.repeat(3000) + '{{roll::999999999d999999}}'.repeat(200);
        const t0 = Date.now();
        const spans = scanMacros(evil);
        expect(Date.now() - t0).toBeLessThan(500);
        expect(spans.length).toBeGreaterThan(0);
        expect(spans.every((s) => s.kind === 'roll')).toBe(true);
    });

    it('resolves display values from context', () => {
        const ctx = { user: 'Wren', char: 'Isolde', now: new Date('2026-12-08T04:05:00Z') };
        const byKind = Object.fromEntries(scanMacros('{{user}} {{char}} {{time}} {{date}}').map((s) => [s.kind, s]));
        expect(resolveMacroDisplay(byKind.user, ctx)).toBe('Wren');
        expect(resolveMacroDisplay(byKind.char, ctx)).toBe('Isolde');
        expect(resolveMacroDisplay(byKind.time, ctx)).toBe('04:05');
        expect(resolveMacroDisplay(byKind.date, ctx)).toBe('2026-12-08');
    });

    it('returns null display for rolled and unknown macros', () => {
        const ctx = { user: 'Wren' };
        const [roll, bogus] = scanMacros('{{roll::2d6}} {{bogus}}');
        expect(resolveMacroDisplay(roll, ctx)).toBeNull();
        expect(resolveMacroDisplay(bogus, ctx)).toBeNull();
    });
});


describe('buildMacroCtx', () => {
    it('resolves {{char}} to the character name', () => {
        const ctx = buildMacroCtx({ char: 'Akari' });
        const [span] = scanMacros('{{char}} waves.');
        expect(resolveMacroDisplay(span, ctx)).toBe('Akari');
    });

    it('accepts a character object and defaults user to User', () => {
        const ctx = buildMacroCtx({ char: { name: 'Genie' } });
        expect(ctx.char).toBe('Genie');
        expect(ctx.user).toBe('User');
    });

    it('keeps an explicit user/persona', () => {
        const ctx = buildMacroCtx({ char: 'Ava', user: 'Wren', persona: { description: 'a tired knight' } });
        expect(ctx).toEqual({ char: 'Ava', user: 'Wren', persona: 'a tired knight' });
    });
});
