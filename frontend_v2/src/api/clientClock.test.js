import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import api, { serverNow } from './client';

/**
 * The browser clock in these tests is 4 minutes ahead of the server, matching
 * the reported job-card bug: elapsed time must follow the server's `Date`
 * header, not `Date.now()`.
 */
const BROWSER_NOW = '2026-12-05T15:00:00Z';
const SERVER_NOW = '2026-12-05T14:56:00Z';

describe('serverNow', () => {
    beforeEach(() => {
        vi.useFakeTimers();
        vi.setSystemTime(new Date(BROWSER_NOW));
        vi.stubGlobal('fetch', vi.fn());
    });

    afterEach(() => {
        vi.useRealTimers();
        vi.unstubAllGlobals();
    });

    it('falls back to the local clock before any response has supplied a Date header', () => {
        expect(serverNow().getTime()).toBe(new Date(BROWSER_NOW).getTime());
    });

    it('anchors to the server Date header after a request', async () => {
        fetch.mockResolvedValue({
            ok: true,
            headers: new Headers({
                'content-type': 'application/json',
                date: 'Sat, 05 Dec 2026 14:56:00 GMT',
            }),
            json: async () => ({ ok: true }),
        });

        await api.get('/clock');

        expect(Math.abs(serverNow() - new Date(SERVER_NOW))).toBeLessThan(1500);
    });

    it('does not follow a second-resolution Date header jitter', async () => {
        fetch.mockResolvedValue({
            ok: true,
            headers: new Headers({
                'content-type': 'application/json',
                date: 'Sat, 05 Dec 2026 14:56:01 GMT',
            }),
            json: async () => ({ ok: true }),
        });

        await api.get('/clock');

        // A 1 s header change is rounding, not a clock correction.
        expect(Math.abs(serverNow() - new Date(SERVER_NOW))).toBeLessThan(1500);
    });
});
