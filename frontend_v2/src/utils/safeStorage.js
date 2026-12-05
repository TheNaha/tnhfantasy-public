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

export default safeSetItem;