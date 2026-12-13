import React, { useMemo, useState } from 'react';
import { ImageIcon, ChevronDown, ChevronUp, Sparkles, Loader2, Images } from 'lucide-react';
import clsx from 'clsx';
import { assetUrl } from '../../utils/assetUrl';

const resolveArtUrl = (path) => {
    if (!path) return null;
    if (path.startsWith('/static') || path.startsWith('http') || path.startsWith('/api/')) return path;
    return assetUrl(path);
};

export default React.memo(function StoryChapterArtBanner({
    storyImages = [],
    worldCoverPath = null,
    worldName = '',
    chapterTitle = '',
    isIllustrating = false,
    onIllustrate,
    onOpenGallery,
    collapsed = false,
    onToggleCollapsed,
}) {
    const [selectedIdx, setSelectedIdx] = useState(0);
    const [imgError, setImgError] = useState(false);

    const imagePaths = useMemo(
        () => (storyImages || []).map((img) => (typeof img === 'string' ? img : img?.path)).filter(Boolean),
        [storyImages],
    );

    const hasSceneArt = imagePaths.length > 0;
    const safeIdx = selectedIdx < imagePaths.length ? selectedIdx : 0;
    const activePath = hasSceneArt ? imagePaths[safeIdx] : worldCoverPath;
    const activeUrl = resolveArtUrl(activePath);

    // If neither scene art nor world cover exists, don't clutter the empty chapter
    if (!activeUrl && !hasSceneArt) return null;

    if (collapsed) {
        return (
            <div className="mb-3 flex items-center justify-between gap-2 px-3 py-1.5 rounded-xl bg-gray-900/40 border border-white/[0.06] text-xs text-gray-400">
                <button
                    type="button"
                    onClick={onToggleCollapsed}
                    className="inline-flex items-center gap-2 hover:text-gray-200 transition-colors min-w-0"
                >
                    <ImageIcon size={13} className="text-indigo-400 shrink-0" />
                    <span className="truncate font-medium">
                        {hasSceneArt ? `Scene Art (${imagePaths.length})` : `${worldName || 'World'} Cover`}
                    </span>
                    <ChevronDown size={13} className="text-gray-500 shrink-0" />
                </button>
                <div className="flex items-center gap-1.5 shrink-0">
                    {hasSceneArt && onOpenGallery && (
                        <button
                            type="button"
                            onClick={onOpenGallery}
                            className="px-2 py-0.5 rounded-md text-2xs text-gray-300 hover:text-white hover:bg-white/5 transition-colors"
                        >
                            Gallery
                        </button>
                    )}
                    {onIllustrate && (
                        <button
                            type="button"
                            onClick={onIllustrate}
                            disabled={isIllustrating}
                            className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-2xs text-amber-300 hover:bg-amber-500/15 transition-colors disabled:opacity-40"
                        >
                            {isIllustrating ? <Loader2 size={11} className="animate-spin" /> : <Sparkles size={11} />}
                            <span>Illustrate</span>
                        </button>
                    )}
                </div>
            </div>
        );
    }

    return (
        <div className="mb-4 rounded-2xl overflow-hidden border border-white/[0.08] bg-gray-900/50 shadow-lg">
            {/* Hero Cover Strip */}
            <div className="relative h-40 sm:h-48 w-full overflow-hidden bg-gray-950">
                {activeUrl && !imgError ? (
                    <img
                        src={activeUrl}
                        alt={chapterTitle || worldName || 'Chapter illustration'}
                        onError={() => setImgError(true)}
                        className="w-full h-full object-cover object-center transition-opacity duration-300"
                    />
                ) : (
                    <div className="w-full h-full flex items-center justify-center text-gray-600 text-xs">
                        <ImageIcon size={20} className="mr-2 opacity-60" />
                        No preview available
                    </div>
                )}

                {/* Atmospheric vignette */}
                <div className="absolute inset-0 bg-gradient-to-t from-[#0B0E14]/90 via-[#0B0E14]/25 to-transparent pointer-events-none" />

                {/* Top-right controls */}
                <div className="absolute top-2.5 right-2.5 flex items-center gap-1.5">
                    {onIllustrate && (
                        <button
                            type="button"
                            onClick={onIllustrate}
                            disabled={isIllustrating}
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-black/55 hover:bg-black/75 backdrop-blur-md border border-white/15 text-2xs font-medium text-amber-200 transition-colors disabled:opacity-50"
                            title="Generate a new scene illustration"
                        >
                            {isIllustrating ? <Loader2 size={12} className="animate-spin" /> : <Sparkles size={12} />}
                            <span>Illustrate</span>
                        </button>
                    )}
                    {hasSceneArt && onOpenGallery && (
                        <button
                            type="button"
                            onClick={onOpenGallery}
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-black/55 hover:bg-black/75 backdrop-blur-md border border-white/15 text-2xs font-medium text-gray-200 transition-colors"
                            title="Open full story gallery"
                        >
                            <Images size={12} />
                            <span>{imagePaths.length}</span>
                        </button>
                    )}
                    {onToggleCollapsed && (
                        <button
                            type="button"
                            onClick={onToggleCollapsed}
                            className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-black/55 hover:bg-black/75 backdrop-blur-md border border-white/15 text-2xs text-gray-300 hover:text-white transition-colors"
                            title="Hide chapter art banner"
                            aria-label="Hide chapter art banner"
                        >
                            <ChevronUp size={13} />
                        </button>
                    )}
                </div>

                {/* Bottom-left caption */}
                <div className="absolute bottom-2.5 left-3.5 right-3.5 flex items-end justify-between gap-2 pointer-events-none">
                    <div className="min-w-0">
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-black/50 backdrop-blur-sm border border-white/10 text-3xs uppercase tracking-wider font-semibold text-indigo-200">
                            {hasSceneArt ? `Scene ${safeIdx + 1} of ${imagePaths.length}` : 'World Cover'}
                        </span>
                        {chapterTitle && (
                            <p className="text-sm font-serif font-medium text-white/95 truncate mt-1 drop-shadow">
                                {chapterTitle}
                            </p>
                        )}
                    </div>
                </div>
            </div>

            {/* Thumbnail strip when multiple scene illustrations exist */}
            {imagePaths.length > 1 && (
                <div className="flex items-center gap-1.5 px-3 py-2 bg-gray-950/60 border-t border-white/5 overflow-x-auto custom-scrollbar">
                    {imagePaths.map((p, idx) => {
                        const thumbUrl = resolveArtUrl(p);
                        const isSelected = idx === safeIdx;
                        return (
                            <button
                                key={`${p}-${idx}`}
                                type="button"
                                onClick={() => { setImgError(false); setSelectedIdx(idx); }}
                                className={clsx(
                                    'relative w-14 h-9 rounded-lg overflow-hidden shrink-0 border transition-all',
                                    isSelected
                                        ? 'border-indigo-400 ring-1 ring-indigo-400/50 opacity-100'
                                        : 'border-white/10 opacity-60 hover:opacity-100',
                                )}
                                title={`View scene ${idx + 1}`}
                            >
                                <img
                                    src={thumbUrl}
                                    alt={`Scene ${idx + 1}`}
                                    loading="lazy"
                                    className="w-full h-full object-cover"
                                />
                            </button>
                        );
                    })}
                </div>
            )}
        </div>
    );
});
