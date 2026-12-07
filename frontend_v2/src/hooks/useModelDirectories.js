import { useEffect, useMemo } from 'react';
import { useQueries } from '@tanstack/react-query';
import toast from 'react-hot-toast';
import { filesApi } from '../api';

const MODEL_DIRECTORY_STALE_TIME_MS = 5 * 60 * 1000;
const MODEL_DIRECTORY_GC_TIME_MS = 30 * 60 * 1000;

/** One identity for "no models", so a consumer's memo holds while a directory loads. */
const NO_MODELS = [];

// The pickers used to ask for one page of 500 and ignore everything past it.
// A directory larger than that lost its tail silently — the modal offered a
// checkpoint list that simply stopped, with no "and N more" anywhere. The
// backend pages these (`limit` / `offset`, `total` in the response), so read
// every page and keep a hard ceiling so a pathological directory cannot spin.
const MODEL_DIRECTORY_PAGE_SIZE = 500;
const MODEL_DIRECTORY_MAX_PAGES = 40;

async function fetchModelDirectory(directory, signal) {
    const files = [];
    let offset = 0;
    let total = 0;

    for (let page = 0; page < MODEL_DIRECTORY_MAX_PAGES; page += 1) {
        const response = await filesApi.list(
            { directory, limit: MODEL_DIRECTORY_PAGE_SIZE, offset },
            { signal },
        );
        const batch = response?.files || [];
        files.push(...batch);
        total = typeof response?.total === 'number' ? response.total : files.length;
        if (batch.length === 0 || files.length >= total) {
            return files;
        }
        offset += batch.length;
    }

    console.warn(
        `[useModelDirectories] ${directory}: stopped at ${files.length} of ${total} entries`,
    );
    return files;
}

export function useModelDirectories(requests) {
    const requestsKey = useMemo(() => JSON.stringify(requests), [requests]);
    const stableRequests = useMemo(() => JSON.parse(requestsKey), [requestsKey]);

    /**
     * `combine` is what gives the consumers a stable object.
     *
     * Without it, `useQueries` returns the optimistic result array unchanged —
     * a fresh array identity on every render — so a `useMemo` that depended on
     * it could never hit, and all six consumers received a new `modelsByKey`
     * on every render of the page holding them. Five of the standing
     * `exhaustive-deps` warnings existed because of it: BatchGenerate reads
     * `modelsByKey.checkpoints` into two memos and two callbacks.
     *
     * query-core runs a combined value through `replaceEqualDeep` and returns
     * the previous object when it is structurally equal, which is what holds
     * this one's identity. Its leaves are the query `data` arrays, and that
     * comparison short-circuits on `===` for identical references — so a render
     * that changed nothing costs eight reference comparisons, and the deep
     * comparison only runs for the one directory whose data actually moved.
     */
    const { modelsByKey, failed, loading, errorsByKey } = useQueries({
        queries: stableRequests.map(({ directory }) => ({
            queryKey: ['model-directory', directory],
            queryFn: ({ signal }) => fetchModelDirectory(directory, signal),
            staleTime: MODEL_DIRECTORY_STALE_TIME_MS,
            gcTime: MODEL_DIRECTORY_GC_TIME_MS,
            refetchOnWindowFocus: false,
        })),
        combine: (results) => ({
            modelsByKey: Object.fromEntries(
                stableRequests.map((request, index) => [request.key, results[index]?.data ?? NO_MODELS])
            ),
            failed: results.map((result) => result.isError),
            loading: results.some((result) => result.isLoading),
            errorsByKey: Object.fromEntries(
                stableRequests
                    .map((request, index) => [request.key, results[index]?.error ?? null])
                    .filter(([, err]) => err)
            ),
        }),
    });

    const failedLabels = useMemo(() => {
        const failures = [];
        stableRequests.forEach(({ label, directory }, index) => {
            if (failed[index]) failures.push(label || directory);
        });
        return failures;
    }, [failed, stableRequests]);

    const error = failedLabels.length > 0
        ? `Some model directories failed to load: ${failedLabels.join(', ')}`
        : null;

    useEffect(() => {
        if (!error) {
            return;
        }

        toast.error(error, { id: 'model-directories-load-failed' });
    }, [error]);

    return { modelsByKey, loading, error, errorsByKey };
}