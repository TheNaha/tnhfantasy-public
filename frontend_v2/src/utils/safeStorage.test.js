import { describe, it, expect, vi } from 'vitest';
import { safeGetItem, safeSetItem } from './safeStorage';

describe('safeStorage', () => {
    it('round-trips a value through localStorage', () => {
        safeSetItem('tnh_safe_storage_probe', 'v1');
        expect(safeGetItem('tnh_safe_storage_probe')).toBe('v1');
        localStorage.removeItem('tnh_safe_storage_probe');
    });

    it('returns null for a missing key', () => {
        expect(safeGetItem('tnh_safe_storage_absent_xyz')).toBeNull();
    });

    it('never throws when storage access is denied (get or set)', () => {
        const denied = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
            throw new DOMException('denied', 'SecurityError');
        });
        const deniedSet = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
            throw new DOMException('denied', 'SecurityError');
        });
        expect(() => safeGetItem('k')).not.toThrow();
        expect(safeGetItem('k')).toBeNull();
        expect(() => safeSetItem('k', 'v')).not.toThrow();
        denied.mockRestore();
        deniedSet.mockRestore();
    });
});
