import { describe, expect, it, vi } from 'vitest';

import { invalidateModelCaches, MODEL_DIRECTORY_QUERY_KEY } from './modelCacheInvalidation';

describe('invalidateModelCaches', () => {
    it('invalidates the model list and the directory pickers, and nothing else', () => {
        const invalidateQueries = vi.fn();
        invalidateModelCaches({ invalidateQueries });

        expect(invalidateQueries).toHaveBeenCalledTimes(2);
        expect(invalidateQueries).toHaveBeenCalledWith({ queryKey: ['models'] });
        // The whole prefix, so every directory picker refetches, not one of them.
        expect(invalidateQueries).toHaveBeenCalledWith({ queryKey: [MODEL_DIRECTORY_QUERY_KEY] });
    });

    it('tolerates a missing client instead of throwing inside a mutation handler', () => {
        expect(() => invalidateModelCaches(undefined)).not.toThrow();
        expect(() => invalidateModelCaches({})).not.toThrow();
    });

    it('returns the invalidations so a caller can await them', async () => {
        const invalidateQueries = vi.fn().mockResolvedValue();
        const pending = invalidateModelCaches({ invalidateQueries });
        expect(pending).toBeInstanceOf(Promise);
        await pending;
        expect(invalidateQueries).toHaveBeenCalledTimes(2);
    });
});
