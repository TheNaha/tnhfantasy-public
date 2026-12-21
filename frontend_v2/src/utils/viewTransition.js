/**
 * Progressive-enhancement View Transitions API helpers.
 * Automatically falls back to synchronous execution when unsupported
 * or when the user prefers reduced motion.
 */

export function prefersReducedMotion() {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
        return false;
    }
    return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

export function withViewTransition(callback) {
    if (
        typeof document === 'undefined' ||
        typeof document.startViewTransition !== 'function' ||
        prefersReducedMotion()
    ) {
        callback();
        return null;
    }
    try {
        return document.startViewTransition(() => {
            callback();
        });
    } catch {
        callback();
        return null;
    }
}

export const ATELIER_THEMES = [
    {
        id: 'obsidian',
        label: 'Obsidian Atelier',
        description: 'Deep obsidian surfaces with cool iris highlights',
        metaColor: 'oklch(0.13 0.008 265)',
        previewBg: 'oklch(0.13 0.008 265)',
        previewSurface: 'oklch(0.19 0.012 265)',
        previewText: 'oklch(0.95 0.006 265)',
        previewMuted: 'oklch(0.68 0.012 265)',
        previewAccent: 'oklch(0.68 0.17 265)',
    },
    {
        id: 'midnight',
        label: 'Midnight Ink',
        description: 'Deep nocturne slate with bioluminescent cyan accents',
        metaColor: 'oklch(0.135 0.018 248)',
        previewBg: 'oklch(0.135 0.018 248)',
        previewSurface: 'oklch(0.20 0.022 248)',
        previewText: 'oklch(0.96 0.008 230)',
        previewMuted: 'oklch(0.68 0.018 235)',
        previewAccent: 'oklch(0.74 0.14 208)',
    },
    {
        id: 'charcoal',
        label: 'Warm Charcoal',
        description: 'Warm espresso obsidian with burnished amber craft accents',
        metaColor: 'oklch(0.145 0.009 55)',
        previewBg: 'oklch(0.145 0.009 55)',
        previewSurface: 'oklch(0.21 0.012 55)',
        previewText: 'oklch(0.955 0.010 75)',
        previewMuted: 'oklch(0.68 0.014 64)',
        previewAccent: 'oklch(0.76 0.14 68)',
    },
    {
        id: 'daylight',
        label: 'Daylight Paper',
        description: 'Crisp editorial paper light mode with deep ink contrast',
        metaColor: 'oklch(0.975 0.006 85)',
        previewBg: 'oklch(0.975 0.006 85)',
        previewSurface: 'oklch(0.925 0.009 85)',
        previewText: 'oklch(0.19 0.012 260)',
        previewMuted: 'oklch(0.45 0.012 260)',
        previewAccent: 'oklch(0.49 0.17 262)',
    },
];

export function applyAtelierTheme(themeId) {
    if (typeof document === 'undefined') return;
    const theme = ATELIER_THEMES.find((t) => t.id === themeId) || ATELIER_THEMES[0];
    document.documentElement.setAttribute('data-theme', theme.id);
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) {
        meta.setAttribute('content', theme.metaColor);
    }
}
