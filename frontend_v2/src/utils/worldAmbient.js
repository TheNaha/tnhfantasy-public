import { useEffect } from 'react';
import useSettingsStore from '../store/settingsStore';

const hueCache = new Map();

function hashToHue(str) {
    let h = 2166136261;
    for (let i = 0; i < str.length; i += 1) {
        h ^= str.charCodeAt(i);
        h = Math.imul(h, 16777619);
    }
    return Math.abs(h) % 360;
}

function rgbToHue(r, g, b) {
    const rn = r / 255;
    const gn = g / 255;
    const bn = b / 255;
    const max = Math.max(rn, gn, bn);
    const min = Math.min(rn, gn, bn);
    const d = max - min;
    if (d < 0.05) return null;
    let h;
    if (max === rn) h = ((gn - bn) / d) % 6;
    else if (max === gn) h = (bn - rn) / d + 2;
    else h = (rn - gn) / d + 4;
    return Math.round((h * 60 + 360) % 360);
}

/**
 * Sample a low-cost dominant hue from a cover image URL (cached in memory).
 * Falls back cleanly to a deterministic string-hash hue if canvas readback fails.
 */
export function resolveAmbientHue(imageUrl, seedText = '') {
    const key = imageUrl || seedText;
    if (!key) return Promise.resolve(null);
    if (hueCache.has(key)) return Promise.resolve(hueCache.get(key));

    const fallback = hashToHue(String(key));
    if (!imageUrl || typeof Image === 'undefined' || typeof document === 'undefined') {
        hueCache.set(key, fallback);
        return Promise.resolve(fallback);
    }

    return new Promise((resolve) => {
        const img = new Image();
        img.crossOrigin = 'anonymous';
        img.onload = () => {
            try {
                const canvas = document.createElement('canvas');
                canvas.width = 16;
                canvas.height = 16;
                const ctx = canvas.getContext('2d');
                if (!ctx) throw new Error('no 2d context');
                ctx.drawImage(img, 0, 0, 16, 16);
                const { data } = ctx.getImageData(0, 0, 16, 16);
                let sinSum = 0;
                let cosSum = 0;
                let count = 0;
                for (let i = 0; i < data.length; i += 4) {
                    const hue = rgbToHue(data[i], data[i + 1], data[i + 2]);
                    if (hue !== null) {
                        const rad = (hue * Math.PI) / 180;
                        sinSum += Math.sin(rad);
                        cosSum += Math.cos(rad);
                        count += 1;
                    }
                }
                const result = count > 4
                    ? Math.round(((Math.atan2(sinSum / count, cosSum / count) * 180) / Math.PI + 360) % 360)
                    : fallback;
                hueCache.set(key, result);
                resolve(result);
            } catch {
                hueCache.set(key, fallback);
                resolve(fallback);
            }
        };
        img.onerror = () => {
            hueCache.set(key, fallback);
            resolve(fallback);
        };
        img.src = imageUrl;
    });
}

/**
 * Sets `--world-ambient-hue` on `document.documentElement` while inside a world
 * context, enabling subtle atmospheric radial tinting without touching text contrast.
 */
export function useWorldAmbientTint(imageUrl, seedText = '') {
    const enabled = useSettingsStore((s) => s.settings.ui?.ambientWorldTint ?? true);

    useEffect(() => {
        if (typeof document === 'undefined') return undefined;
        if (!enabled || (!imageUrl && !seedText)) {
            document.documentElement.style.removeProperty('--world-ambient-hue');
            return undefined;
        }
        let cancelled = false;
        resolveAmbientHue(imageUrl, seedText).then((hue) => {
            if (!cancelled && hue !== null) {
                document.documentElement.style.setProperty('--world-ambient-hue', String(hue));
            }
        });
        return () => {
            cancelled = true;
            document.documentElement.style.removeProperty('--world-ambient-hue');
        };
    }, [enabled, imageUrl, seedText]);
}
