/**
 * One home for "a model-catalogue write happened, refresh what reads it".
 *
 * Two caches describe the installed catalogue and they are written from two
 * different endpoints, so every mutation has to refresh both:
 *
 *  * `[QUERY_KEYS.MODELS]` — `modelListKey(...)` (Model Manager, in-generator
 *    ModelSelector) and `['models','storage-breakdown']`. A prefix
 *    invalidation reaches every filter/sort/page variant.
 *  * `['model-directory', <directory>]` — `useModelDirectories`, which feeds
 *    the checkpoint/LoRA/VAE pickers in BatchGenerate, Scenarios, Inpaint,
 *    the onboarding wizard and the default-checkpoint setting. It has a
 *    5-minute `staleTime` and no refetch-on-focus.
 *
 * Both were invalidated ad hoc, and the delete paths invalidated only the
 * first while their comment claimed the second ("the generator pickers'
 * directories") was covered. It was not: a deleted checkpoint stayed
 * selectable for five minutes and failed preflight when picked. Adding a
 * second bespoke copy is how that recurs, so writes call this instead.
 */
import { QUERY_KEYS } from '../constants/queryKeys';

export const MODEL_DIRECTORY_QUERY_KEY = 'model-directory';

export function invalidateModelCaches(queryClient) {
    if (!queryClient?.invalidateQueries) return undefined;
    // Returned so a caller that used to await its invalidations still can.
    return Promise.all([
        queryClient.invalidateQueries({ queryKey: [QUERY_KEYS.MODELS] }),
        queryClient.invalidateQueries({ queryKey: [MODEL_DIRECTORY_QUERY_KEY] }),
    ]);
}

export default invalidateModelCaches;
