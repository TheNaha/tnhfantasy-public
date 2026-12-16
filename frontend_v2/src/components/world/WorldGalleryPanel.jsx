import React, { useEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import {
    ChevronLeft,
    ChevronRight,
    Compass,
    Download,
    Expand,
    Image as ImageIcon,
    MapPin,
    Palette,
    Sparkles,
    User,
    Users,
    X,
} from 'lucide-react';
import { resolveArtUrl } from '../../utils/assetUrl';

// resolveUrl unified into utils/assetUrl.resolveArtUrl (audit D-5).
const resolveUrl = resolveArtUrl;

const resolveCharAvatar = (ch) => {
    const path = ch?.avatar_path;
    if (!path) return null;
    if (path.startsWith('/data/characters/') || path.startsWith('/data/avatars/')) {
        return `/api/v2/characters/${ch.id}/avatar`;
    }
    return resolveUrl(path);
};

export function WorldArtLightbox({ items = [], activeIndex, onChangeIndex, onClose, onRegenerate }) {
    const isOpen = activeIndex !== null && activeIndex >= 0 && activeIndex < items.length;
    const item = isOpen ? items[activeIndex] : null;

    useEffect(() => {
        if (!isOpen) return;
        const onKey = (e) => {
            if (e.key === 'Escape') onClose();
            else if (e.key === 'ArrowLeft' && items.length > 1) {
                onChangeIndex((activeIndex - 1 + items.length) % items.length);
            } else if (e.key === 'ArrowRight' && items.length > 1) {
                onChangeIndex((activeIndex + 1) % items.length);
            }
        };
        window.addEventListener('keydown', onKey);
        return () => window.removeEventListener('keydown', onKey);
    }, [isOpen, activeIndex, items.length, onChangeIndex, onClose]);

    if (!isOpen || !item) return null;

    return createPortal(
        <div
            role="dialog"
            aria-modal="true"
            aria-label={item.title || 'Illustration viewer'}
            onClick={onClose}
            className="fixed inset-0 z-[90] bg-black/92 backdrop-blur-md flex flex-col p-4 sm:p-6"
        >
            {/* Top Bar */}
            <div
                onClick={(e) => e.stopPropagation()}
                className="flex items-center justify-between gap-3 pb-3 border-b border-white/10 shrink-0"
            >
                <div className="min-w-0">
                    <div className="flex items-center gap-2">
                        <span className="px-2 py-0.5 rounded-md bg-cyan-500/20 border border-cyan-400/30 text-2xs font-semibold text-cyan-200 uppercase tracking-wider">
                            {item.category}
                        </span>
                        <h3 className="text-sm sm:text-base font-bold text-white truncate">{item.title}</h3>
                        {items.length > 1 && (
                            <span className="text-xs text-gray-400 shrink-0">
                                {activeIndex + 1} / {items.length}
                            </span>
                        )}
                    </div>
                    {item.subtitle && (
                        <p className="text-xs text-gray-400 truncate mt-0.5 max-w-2xl">{item.subtitle}</p>
                    )}
                </div>

                <div className="flex items-center gap-2 shrink-0">
                    {item.artKey && onRegenerate && (
                        <button
                            type="button"
                            onClick={() => {
                                onClose();
                                onRegenerate(item.artKey);
                            }}
                            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-cyan-500/20 hover:bg-cyan-500/30 border border-cyan-400/35 text-xs font-semibold text-cyan-200"
                        >
                            <Palette size={13} /> Regenerate
                        </button>
                    )}
                    <a
                        href={item.src}
                        download
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-white/10 hover:bg-white/15 border border-white/10 text-xs text-gray-200"
                    >
                        <Download size={13} /> Open Raw
                    </a>
                    <button
                        type="button"
                        onClick={onClose}
                        aria-label="Close lightbox"
                        className="p-2 rounded-lg bg-white/10 hover:bg-white/20 text-gray-200"
                    >
                        <X size={16} />
                    </button>
                </div>
            </div>

            {/* Main Image Stage */}
            <div
                onClick={(e) => e.stopPropagation()}
                className="flex-1 min-h-0 flex items-center justify-center relative py-4"
            >
                {items.length > 1 && (
                    <button
                        type="button"
                        onClick={() => onChangeIndex((activeIndex - 1 + items.length) % items.length)}
                        aria-label="Previous illustration"
                        className="absolute left-2 sm:left-4 p-2.5 rounded-full bg-black/60 hover:bg-black/85 border border-white/15 text-white z-10"
                    >
                        <ChevronLeft size={20} />
                    </button>
                )}

                <img
                    src={item.src}
                    alt={item.title}
                    className="max-w-full max-h-full object-contain rounded-xl shadow-2xl border border-white/10"
                />

                {items.length > 1 && (
                    <button
                        type="button"
                        onClick={() => onChangeIndex((activeIndex + 1) % items.length)}
                        aria-label="Next illustration"
                        className="absolute right-2 sm:right-4 p-2.5 rounded-full bg-black/60 hover:bg-black/85 border border-white/15 text-white z-10"
                    >
                        <ChevronRight size={20} />
                    </button>
                )}
            </div>
        </div>,
        document.body
    );
}

const CATEGORIES = [
    { id: 'all', label: 'All', icon: ImageIcon },
    { id: 'World', label: 'World', icon: Compass },
    { id: 'Cast', label: 'Cast', icon: Users },
    { id: 'Personas', label: 'Personas', icon: User },
    { id: 'Locations', label: 'Locations', icon: MapPin },
    { id: 'Scenarios', label: 'Scenarios', icon: Sparkles },
];

export default function WorldGalleryPanel({
    world,
    dashboard,
    onOpenArtStudio,
    onOpenLightboxList,
}) {
    const [category, setCategory] = useState('all');
    const [showMissing, setShowMissing] = useState(true);

    const allArtItems = useMemo(() => {
        if (!world) return [];
        const items = [
            {
                key: 'cover:world',
                category: 'World',
                title: `${world.name} — Cover Banner`,
                subtitle: world.art_prompts?.banner_prompt || world.description || '',
                src: resolveUrl(world.cover_image_path),
                aspect: 'aspect-[16/10]',
            },
            {
                key: 'map:world',
                category: 'World',
                title: `${world.name} — Atlas Map`,
                subtitle: world.art_prompts?.map_prompt || '',
                src: resolveUrl(world.map_image_path),
                aspect: 'aspect-square',
            },
        ];

        for (const ch of dashboard?.characters || []) {
            items.push({
                key: `avatar:${ch.id}`,
                category: 'Cast',
                title: ch.name,
                subtitle: ch.summary || ch.presence_kind || 'Cast portrait',
                src: resolveCharAvatar(ch),
                aspect: 'aspect-[3/4]',
            });
        }

        for (const pr of dashboard?.personas || []) {
            items.push({
                key: `persona:${pr.id}`,
                category: 'Personas',
                title: pr.name,
                subtitle: pr.description || 'Player persona',
                src: resolveUrl(pr.avatar_path),
                aspect: 'aspect-[3/4]',
            });
        }

        for (const loc of dashboard?.locations || []) {
            items.push({
                key: `location:${loc.id}`,
                category: 'Locations',
                title: loc.name,
                subtitle: loc.atmosphere || loc.description || '',
                src: resolveUrl(loc.image_path),
                aspect: 'aspect-[16/10]',
            });
        }

        for (const sc of dashboard?.scenarios || []) {
            items.push({
                key: `scenario:${sc.id}`,
                category: 'Scenarios',
                title: sc.name,
                subtitle: sc.description || '',
                src: resolveUrl(sc.cover_image_path),
                aspect: 'aspect-[16/10]',
            });
        }

        return items;
    }, [world, dashboard]);

    const visibleItems = useMemo(() => {
        return allArtItems.filter((item) => {
            if (category !== 'all' && item.category !== category) return false;
            if (!showMissing && !item.src) return false;
            return true;
        });
    }, [allArtItems, category, showMissing]);

    const existingVisible = useMemo(
        () => visibleItems.filter((i) => Boolean(i.src)),
        [visibleItems],
    );

    const readyCount = allArtItems.filter((i) => Boolean(i.src)).length;
    const missingCount = allArtItems.length - readyCount;

    const handleOpenItem = (item) => {
        if (!item.src) {
            onOpenArtStudio?.(item.key);
            return;
        }
        const idx = existingVisible.findIndex((i) => i.key === item.key);
        onOpenLightboxList?.(
            existingVisible.map((i) => ({
                src: i.src,
                title: i.title,
                category: i.category,
                subtitle: i.subtitle,
                artKey: i.key,
            })),
            Math.max(0, idx),
        );
    };

    return (
        <div className="mt-6 space-y-5">
            {/* Gallery Header & Filters */}
            <div className="glass-panel rounded-2xl border border-white/10 p-4 flex flex-col lg:flex-row lg:items-center justify-between gap-3">
                <div className="flex items-center gap-1.5 flex-wrap">
                    {CATEGORIES.map((cat) => {
                        const Icon = cat.icon;
                        const count =
                            cat.id === 'all'
                                ? allArtItems.length
                                : allArtItems.filter((i) => i.category === cat.id).length;
                        if (cat.id !== 'all' && count === 0) return null;
                        const active = category === cat.id;
                        return (
                            <button
                                key={cat.id}
                                type="button"
                                onClick={() => setCategory(cat.id)}
                                className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-colors ${
                                    active
                                        ? 'bg-cyan-500/20 text-cyan-200 border border-cyan-400/35'
                                        : 'bg-gray-900/60 text-gray-400 hover:text-gray-200 border border-white/10'
                                }`}
                            >
                                <Icon size={12} />
                                {cat.label}
                                <span className="text-2xs opacity-75">({count})</span>
                            </button>
                        );
                    })}
                </div>

                <div className="flex items-center gap-3 flex-wrap">
                    <span className="text-xs text-gray-400">
                        <strong className="text-white">{readyCount}</strong> illustrated
                        {missingCount > 0 && <> · <span className="text-amber-300">{missingCount} missing</span></>}
                    </span>
                    <label className="inline-flex items-center gap-1.5 text-xs text-gray-300 cursor-pointer select-none">
                        <input
                            type="checkbox"
                            checked={showMissing}
                            onChange={(e) => setShowMissing(e.target.checked)}
                            className="rounded border-white/20 bg-gray-800 text-cyan-500"
                        />
                        Show missing
                    </label>
                    <button
                        type="button"
                        onClick={() => onOpenArtStudio?.(null)}
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-cyan-500/20 hover:bg-cyan-500/30 border border-cyan-400/35 text-xs font-semibold text-cyan-200"
                    >
                        <Palette size={13} /> Open Art Studio
                    </button>
                </div>
            </div>

            {/* Artwork Grid */}
            {visibleItems.length === 0 ? (
                <div className="rounded-2xl border border-white/10 bg-gray-900/50 p-10 text-center space-y-2">
                    <ImageIcon size={28} className="mx-auto text-gray-600" />
                    <p className="text-sm text-gray-400">No illustrations match this filter yet.</p>
                </div>
            ) : (
                <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">
                    {visibleItems.map((item) => (
                        <div
                            key={item.key}
                            className="rounded-2xl border border-white/10 bg-gray-900/65 overflow-hidden flex flex-col group hover:border-cyan-400/35 transition-colors"
                        >
                            <div
                                onClick={() => handleOpenItem(item)}
                                onKeyDown={(e) => {
                                    if (e.key === 'Enter' || e.key === ' ') {
                                        e.preventDefault();
                                        handleOpenItem(item);
                                    }
                                }}
                                role="button"
                                tabIndex={0}
                                aria-label={`View ${item.title || 'illustration'} fullscreen`}
                                className={`relative ${item.aspect} bg-gray-950 overflow-hidden cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400`}
                            >
                                {item.src ? (
                                    <>
                                        <img
                                            src={item.src}
                                            alt={item.title}
                                            loading="lazy"
                                            className="w-full h-full object-cover group-hover:scale-[1.03] transition-transform duration-300"
                                        />
                                        <div className="absolute inset-0 bg-gradient-to-t from-black/75 via-transparent to-transparent opacity-0 group-hover:opacity-100 transition-opacity flex items-end justify-between p-3">
                                            <span className="inline-flex items-center gap-1 text-2xs font-medium text-white">
                                                <Expand size={12} /> View Fullscreen
                                            </span>
                                            <button
                                                type="button"
                                                onClick={(e) => {
                                                    e.stopPropagation();
                                                    onOpenArtStudio?.(item.key);
                                                }}
                                                className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-cyan-500/25 hover:bg-cyan-500/40 border border-cyan-400/40 text-3xs font-semibold text-cyan-100"
                                            >
                                                <Palette size={10} /> Redraw
                                            </button>
                                        </div>
                                    </>
                                ) : (
                                    <div className="w-full h-full flex flex-col items-center justify-center gap-2 text-gray-500 p-4 text-center">
                                        <ImageIcon size={24} className="opacity-40" />
                                        <span className="text-2xs text-gray-400">No illustration yet</span>
                                        <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-cyan-500/15 border border-cyan-400/30 text-2xs font-semibold text-cyan-200 group-hover:bg-cyan-500/25">
                                            <Palette size={11} /> Generate in Studio
                                        </span>
                                    </div>
                                )}
                                <span className="absolute top-2 left-2 px-2 py-0.5 rounded-md bg-black/60 backdrop-blur-sm border border-white/10 text-3xs font-semibold text-gray-200">
                                    {item.category}
                                </span>
                            </div>

                            <div className="p-3">
                                <div className="text-xs font-semibold text-white truncate">{item.title}</div>
                                {item.subtitle && (
                                    <p className="text-2xs text-gray-400 line-clamp-2 mt-0.5">{item.subtitle}</p>
                                )}
                            </div>
                        </div>
                    ))}
                </div>
            )}
        </div>
    );
}
