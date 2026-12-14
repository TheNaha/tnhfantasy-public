/**
 * Centralized URL builders for ComfyUI output + thumbnail endpoints.
 *
 * Single source of truth for the `/api/view/output` and `/api/thumbnail` path
 * shapes so they are not copy-pasted (and inconsistently encoded) across the
 * dashboard, gallery, chat, and story components.
 *
 * The backend routes (`/api/view/{path:path}` and `/api/thumbnail/{size}/{filename:path}`)
 * URL-decode path params, so `encodeURIComponent` is safe and correctly handles
 * filenames containing spaces or other reserved characters.
 */

import { getApiUrl } from '../api/config';

function encodeAssetPath(filename) {
  return String(filename)
    .split("/")
    .map((segment) => encodeURIComponent(segment))
    .join("/");
}

/** Full-resolution output asset URL. */
export function assetPath(asset) {
    if (typeof asset === 'string') return asset;
    return asset?.relative_path || asset?.path || asset?.name || '';
}

function apiPath(path) {
    const base = String(getApiUrl() || '').replace(/\/$/, '');
    return `${base}${path}`;
}

export function assetUrl(filename) {
    if (!filename) return '';
    const str = String(filename);
    if (/^https?:\/\//i.test(str) || str.startsWith('/static/')) {
        return str;
    }
    if (str.startsWith('/api/')) {
        return apiPath(str);
    }
    return apiPath(`/api/view/output/${encodeAssetPath(str)}`);
}


/** Metadata (.json) URL for an output asset. */
export function assetMetadataUrl(filename) {
    return apiPath(`/api/view/output/${encodeAssetPath(filename)}.json`);
}


/**
 * Thumbnail URL for an output asset.
 * @param {string} filename
 * @param {{size?: string}} [opts]  thumbnail size, e.g. "medium" (default)
 */
export function thumbUrl(filename, { size = "medium" } = {}) {
    return apiPath(`/api/thumbnail/${size}/${encodeAssetPath(filename)}`);
}


/**
 * Stored-path art URL (audit D-5): vault rows store `image_path` values in
 * mixed shapes (`/static/…`, absolute http, output-relative). Returns null
 * for empty input so callers can chain fallbacks with `||`.
 * This was copy-pasted identically in WorldGalleryPanel and
 * StoryChapterArtBanner; scenario-art resolution (below) was copy-pasted
 * three ways with divergent fallback rules.
 */
export function resolveArtUrl(path) {
    if (!path) return null;
    const str = String(path);
    if (str.startsWith('/static') || str.startsWith('http') || str.startsWith('/api/')) return str;
    return assetUrl(str);
}

/**
 * Scenario card art: cover → its location's image → first cast avatar →
 * world cover. `locById`/`charById` are plain id→row maps; `worldCover`
 * is the dashboard's resolved cover path. Returns `{src, isPortrait}`.
 */
export function resolveScenarioArt(scen, { locById = {}, charById = {}, worldCover = null } = {}) {
    if (scen?.cover_image_path) return { src: resolveArtUrl(scen.cover_image_path), isPortrait: false };
    const loc = scen?.location_id ? locById[scen.location_id] : null;
    if (loc?.image_path) return { src: resolveArtUrl(loc.image_path), isPortrait: false };
    const cid = (scen?.character_ids || [])[0] || scen?.character_id;
    const ch = cid ? charById[cid] : null;
    if (ch?.avatar_path) return { src: `/api/v2/characters/${ch.id}/avatar`, isPortrait: true };
    if (worldCover) return { src: resolveArtUrl(worldCover), isPortrait: false };
    return { src: null, isPortrait: false };
}

export default { assetUrl, assetMetadataUrl, thumbUrl };
