import { describe, expect, it } from 'vitest';
import { resolveWorldMood } from './worldMood';

describe('resolveWorldMood', () => {
    it('classifies Salt & Saffron Court as desert_court with warm amber accent and serif prose', () => {
        const mood = resolveWorldMood({
            name: 'Salt & Saffron Court',
            genre: 'Political Intrigue & Mythic Heist',
            description: 'A sunlit desert-port sultanate of spiced canals.',
        });
        expect(mood.id).toBe('desert_court');
        expect(mood.accentHex).toBe('#f59e0b');
        expect(mood.cssVars['--world-prose-font']).toContain('Georgia');
    });

    it('classifies Rainy Attic Conservatory as cozy_slice', () => {
        const mood = resolveWorldMood({
            name: 'Rainy Attic Conservatory',
            genre: 'Cozy Romance',
            description: 'Warm chamomile tea beneath glass eaves.',
        });
        expect(mood.id).toBe('cozy_slice');
        expect(mood.accentHex).toBe('#86efac');
    });

    it('classifies Glass Spire of Icarus-9 as scifi_expedition', () => {
        const mood = resolveWorldMood({
            name: 'Glass Spire of Icarus-9',
            genre: 'Sci-Fi Survival',
            description: 'An orbital tether suspended above a storm belt.',
        });
        expect(mood.id).toBe('scifi_expedition');
        expect(mood.accentHex).toBe('#22d3ee');
        expect(mood.cssVars['--world-prose-font']).toContain('Inter');
    });

    it('falls back cleanly when world is missing', () => {
        const mood = resolveWorldMood(null);
        expect(mood.id).toBe('default_fantasy');
        expect(mood.cssVars['--world-accent']).toBeTruthy();
    });
});
