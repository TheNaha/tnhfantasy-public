/**
 * API Configuration
 * Centralized configuration for backend endpoints.
 */

export const DEFAULT_API_URL = '';

function canUseBrowserStorage() {
    // Accessing `window.localStorage` itself can throw (blocked cookies /
    // partitioned storage) — the typeof check alone did not cover that, and
    // this runs at module init, so a throw killed the whole import graph.
    try {
        return typeof window !== 'undefined' && typeof window.localStorage !== 'undefined';
    } catch {
        return false;
    }
}

function safeStorageGet(key) {
    try {
        return window.localStorage.getItem(key);
    } catch {
        return null;
    }
}

function safeStorageSet(key, value) {
    try {
        window.localStorage.setItem(key, value);
    } catch {
        // Storage unavailable (private mode / quota): the URL just doesn't persist.
    }
}

// Get backend URL from environment or localStorage
function getBackendUrl() {
    let url = DEFAULT_API_URL;
    
    // Environment variable takes highest priority (except for SSR fallback)
    if (import.meta.env.VITE_API_URL) {
        url = import.meta.env.VITE_API_URL;
    } else if (canUseBrowserStorage()) {
        const stored = safeStorageGet('comfy_backend_url');
        if (stored) url = stored;
    }

    // Fix Firefox NS_ERROR_WEBSOCKET_CONNECTION_REFUSED
    // Firefox aggressively blocks requests to 0.0.0.0. Chromium allows it.
    if (url.includes('0.0.0.0')) {
        url = url.replace('0.0.0.0', '127.0.0.1');
    }

    return url;
}

// Current backend URL (reactive)
let _backendUrl = getBackendUrl();

export function getApiUrl() {
    return _backendUrl;
}

export function setApiUrl(url) {
    _backendUrl = url;
    if (canUseBrowserStorage()) {
        safeStorageSet('comfy_backend_url', url);
    }
}
