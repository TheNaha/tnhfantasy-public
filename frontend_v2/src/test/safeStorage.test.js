import { describe, it, expect, vi, afterEach } from 'vitest';
import { safeSetItem } from '../utils/safeStorage';

describe('safeSetItem', () => {
    afterEach(() => {
        vi.restoreAllMocks();
        localStorage.clear();
    });

    it('writes through to localStorage', () => {
        safeSetItem('tnh_test_key', 'value');
        expect(localStorage.getItem('tnh_test_key')).toBe('value');
    });

    it('never throws when setItem throws (private mode, quota)', () => {
        vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
            throw new Error('QuotaExceededError');
        });
        expect(() => safeSetItem('tnh_test_key', 'value')).not.toThrow();
    });
});