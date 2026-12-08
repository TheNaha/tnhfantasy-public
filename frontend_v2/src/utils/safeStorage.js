/**
 * localStorage writes that never throw.
 *
 * `setItem` throws in Safari private mode and when the quota is full. An
 * unguarded write inside a commit-phase effect surfaces as an uncaught render
 * error (React does not catch errors thrown from `useEffect`), and from the
 * onboarding finish path it aborts the close *after* the user clicked Finish.
 *
 * Every preference write in the app goes through here, or an inline
 * `try { … } catch { /* ignore *\/ }` where a surrounding block already needs
 * the try. A missing preference is never worth failing a render over.
 */
export function safeSetItem(key, value) {
    try {
        localStorage.setItem(key, value);
    } catch {
        /* ignore: a preference that does not persist is not an error */
    }
}

/**
 * The read twin: `getItem` also throws when storage access is denied
 * (blocked cookies, some privacy modes). Unguarded reads in a `useState`
 * initializer or render path crash the mount; in a change handler they
 * silently eat the click. Returns null — same as "key absent".
 */
export function safeGetItem(key) {
    try {
        return localStorage.getItem(key);
    } catch {
        return null;
    }
}

export default safeSetItem;