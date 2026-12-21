import React, { useMemo, useState } from 'react';
import {
    Clock,
    Compass,
    Expand,
    LayoutGrid,
    Map as MapIcon,
    MapPin,
    Network,
    Palette,
    Pencil,
    Plus,
    Route,
    Users,
} from 'lucide-react';
import { assetUrl } from '../../utils/assetUrl';
import { formatWorldClock } from '../../utils/worldClock';

/**
 * Compute well-spaced node coordinates so Travel Graph nodes and edge badges
 * never pile on top of each other even when DB `map_x`/`map_y` are clustered.
 */
function computeSpacedPositions(locations) {
    const n = locations.length;
    if (n === 0) return {};
    const out = {};

    // Check if stored coordinates have enough spread; if clustered, lay out on a clean ring/oval
    const raw = locations.map((loc, idx) => {
        const angle = (2 * Math.PI * idx) / Math.max(1, n) - Math.PI / 2;
        const hasCoords = typeof loc.map_x === 'number' && typeof loc.map_y === 'number';
        return {
            id: loc.id,
            x: hasCoords ? loc.map_x : 0.5 + 0.36 * Math.cos(angle),
            y: hasCoords ? loc.map_y : 0.5 + 0.36 * Math.sin(angle),
        };
    });

    // Run a lightweight 35-step repulsion pass so nodes stay well separated
    const pts = raw.map((p) => ({
        id: p.id,
        x: Math.max(0.1, Math.min(0.9, p.x)) * 1000 + 50,
        y: Math.max(0.12, Math.min(0.88, p.y)) * 520 + 50,
    }));

    const minDist = 145;
    for (let iter = 0; iter < 35; iter += 1) {
        for (let i = 0; i < pts.length; i += 1) {
            for (let j = i + 1; j < pts.length; j += 1) {
                const dx = pts[j].x - pts[i].x;
                const dy = pts[j].y - pts[i].y;
                const dist = Math.hypot(dx, dy) || 0.01;
                if (dist < minDist) {
                    const push = (minDist - dist) * 0.35;
                    const ux = dx / dist;
                    const uy = dy / dist;
                    pts[i].x = Math.max(85, Math.min(1015, pts[i].x - ux * push));
                    pts[i].y = Math.max(65, Math.min(545, pts[i].y - uy * push));
                    pts[j].x = Math.max(85, Math.min(1015, pts[j].x + ux * push));
                    pts[j].y = Math.max(65, Math.min(545, pts[j].y + uy * push));
                }
            }
        }
    }

    for (const p of pts) out[p.id] = { cx: p.x, cy: p.y };
    return out;
}

export default function WorldAtlasPanel({
    world,
    cal,
    effectiveTick,
    presence,
    onScrubTick,
    locations = [],
    locationEdges = [],
    selectedLocation,
    onSelectLocation,
    mapSrc,
    generatingLocId,
    onAddLocation,
    onEditLocation,
    onGenerateLocationArt,
    onOpenArtStudioFor,
    onOpenLightbox,
}) {
    const [atlasView, setAtlasView] = useState(() => (mapSrc ? 'map' : 'graph')); // 'grid' | 'graph' | 'map'
    const [showMapBackdrop, setShowMapBackdrop] = useState(false);

    const nodePositions = useMemo(() => computeSpacedPositions(locations), [locations]);

    const edgesByLocation = useMemo(() => {
        const map = {};
        for (const edge of locationEdges) {
            const s = locations.find((l) => l.id === edge.source_location_id);
            const t = locations.find((l) => l.id === edge.target_location_id);
            if (!s || !t) continue;
            if (!map[s.id]) map[s.id] = [];
            if (!map[t.id]) map[t.id] = [];
            map[s.id].push({ id: edge.id, target: t, ticks: edge.travel_ticks });
            map[t.id].push({ id: `${edge.id}-rev`, target: s, ticks: edge.travel_ticks });
        }
        return map;
    }, [locations, locationEdges]);

    return (
        <div className="mt-6 space-y-5">
            {/* Top Bar: Living World Clock Scrubber + 3-Mode View Switcher */}
            <div className="glass-panel rounded-2xl border border-white/10 p-4 flex flex-col gap-3.5">
                <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3">
                    <div className="flex items-center gap-2.5">
                        <Clock size={16} className="text-cyan-400 shrink-0" />
                        <div>
                            <div className="text-xs font-semibold uppercase tracking-wider text-gray-400">
                                Living World Clock Preview
                            </div>
                            <div className="text-sm font-medium text-cyan-200">
                                {formatWorldClock(cal, 1, effectiveTick)}
                            </div>
                        </div>
                    </div>

                    <div className="flex items-center gap-1.5 flex-wrap">
                        {cal.phases.map((p) => {
                            const isCur = presence?.phase === p.name;
                            return (
                                <button
                                    key={p.name}
                                    type="button"
                                    onClick={() => onScrubTick(p.start_tick)}
                                    className={`px-3 py-1.5 rounded-lg text-xs font-medium transition-colors ${
                                        isCur
                                            ? 'bg-cyan-500 text-slate-950 font-semibold'
                                            : 'bg-gray-800/70 text-gray-300 hover:bg-gray-700/80 border border-white/10'
                                    }`}
                                >
                                    {p.name}
                                </button>
                            );
                        })}
                    </div>
                </div>

                {/* View Mode Switcher + Add Location */}
                <div className="flex flex-wrap items-center justify-between gap-2 pt-3 border-t border-white/5">
                    <div className="inline-flex items-center rounded-xl bg-gray-900/80 border border-white/10 p-1 gap-1">
                        {[
                            { id: 'grid', label: `Locations (${locations.length})`, icon: LayoutGrid },
                            { id: 'graph', label: 'Travel Graph', icon: Network },
                            { id: 'map', label: 'World Map', icon: MapIcon },
                        ].map((mode) => {
                            const Icon = mode.icon;
                            const active = atlasView === mode.id;
                            return (
                                <button
                                    key={mode.id}
                                    type="button"
                                    onClick={() => setAtlasView(mode.id)}
                                    className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-colors ${
                                        active
                                            ? 'bg-cyan-500/20 text-cyan-200 border border-cyan-400/35'
                                            : 'text-gray-400 hover:text-gray-200 border border-transparent'
                                    }`}
                                >
                                    <Icon size={13} />
                                    {mode.label}
                                </button>
                            );
                        })}
                    </div>

                    <div className="flex items-center gap-2">
                        {atlasView === 'graph' && mapSrc && (
                            <label className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-gray-900/70 border border-white/10 text-xs text-gray-300 cursor-pointer select-none">
                                <input
                                    type="checkbox"
                                    checked={showMapBackdrop}
                                    onChange={(e) => setShowMapBackdrop(e.target.checked)}
                                    className="rounded border-white/20 bg-gray-800 text-cyan-500"
                                />
                                Dimmed map backdrop
                            </label>
                        )}
                        <button
                            type="button"
                            onClick={onAddLocation}
                            className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-cyan-500/15 hover:bg-cyan-500/25 border border-cyan-400/35 text-xs font-semibold text-cyan-200 transition-colors"
                        >
                            <Plus size={12} /> Add Location
                        </button>
                    </div>
                </div>
            </div>

            {/* VIEW 1: CLEAN LOCATIONS CARD GRID */}
            {atlasView === 'grid' && (
                locations.length === 0 ? (
                    <div className="rounded-2xl border border-white/10 bg-gray-900/50 p-10 text-center space-y-3">
                        <MapPin size={28} className="mx-auto text-cyan-400/50" />
                        <p className="text-sm text-gray-400">No locations in this world yet.</p>
                        <button
                            type="button"
                            onClick={onAddLocation}
                            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-cyan-500/20 hover:bg-cyan-500/30 border border-cyan-400/35 text-xs font-semibold text-cyan-200"
                        >
                            <Plus size={13} /> Add First Location
                        </button>
                    </div>
                ) : (
                    <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
                        {locations.map((loc) => {
                            const here = presence?.by_location?.[loc.id] || [];
                            const links = edgesByLocation[loc.id] || [];
                            const imgUrl = loc.image_path ? assetUrl(loc.image_path) : null;
                            return (
                                <div
                                    key={loc.id}
                                    className="rounded-2xl border border-white/10 bg-gray-900/65 overflow-hidden flex flex-col hover:border-cyan-400/35 transition-colors"
                                >
                                    {/* Location Image Banner */}
                                    <div className="relative h-44 bg-gradient-to-br from-slate-800 to-cyan-950/70 group">
                                        {imgUrl ? (
                                            <img
                                                src={imgUrl}
                                                alt={loc.name}
                                                loading="lazy"
                                                onClick={() =>
                                                    onOpenLightbox?.({
                                                        src: imgUrl,
                                                        title: loc.name,
                                                        category: 'Location',
                                                        subtitle: loc.atmosphere || loc.description || '',
                                                        artKey: `location:${loc.id}`,
                                                    })
                                                }
                                                className="w-full h-full object-cover cursor-zoom-in group-hover:scale-[1.02] transition-transform duration-300"
                                            />
                                        ) : (
                                            <div className="w-full h-full flex items-center justify-center text-cyan-400/35">
                                                <MapPin size={34} />
                                            </div>
                                        )}
                                        <div className="absolute inset-0 bg-gradient-to-t from-gray-950/90 via-gray-950/20 to-transparent pointer-events-none" />

                                        {/* Quick actions top-right */}
                                        <div className="absolute top-2.5 right-2.5 flex items-center gap-1.5">
                                            {imgUrl && (
                                                <button
                                                    type="button"
                                                    onClick={() =>
                                                        onOpenLightbox?.({
                                                            src: imgUrl,
                                                            title: loc.name,
                                                            category: 'Location',
                                                            subtitle: loc.atmosphere || loc.description || '',
                                                            artKey: `location:${loc.id}`,
                                                        })
                                                    }
                                                    className="p-1.5 rounded-lg bg-black/55 hover:bg-black/80 backdrop-blur-sm border border-white/15 text-gray-200"
                                                    title="View full illustration"
                                                >
                                                    <Expand size={12} />
                                                </button>
                                            )}
                                            <button
                                                type="button"
                                                onClick={() => onEditLocation(loc)}
                                                className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-black/55 hover:bg-black/80 backdrop-blur-sm border border-white/15 text-2xs font-medium text-gray-200"
                                            >
                                                <Pencil size={11} /> Edit
                                            </button>
                                            <button
                                                type="button"
                                                onClick={() => onGenerateLocationArt(loc)}
                                                disabled={generatingLocId === loc.id}
                                                className="px-2 py-1 rounded-lg bg-cyan-500/25 hover:bg-cyan-500/40 backdrop-blur-sm border border-cyan-400/35 text-2xs font-semibold text-cyan-100 disabled:opacity-50"
                                            >
                                                {generatingLocId === loc.id ? 'Queuing…' : imgUrl ? 'Redraw' : 'Generate Art'}
                                            </button>
                                        </div>

                                        {/* Location Title bottom-left */}
                                        <div className="absolute bottom-2.5 left-3.5 right-3.5 pointer-events-none">
                                            <h3 className="font-bold text-white text-base truncate drop-shadow">
                                                {loc.name}
                                            </h3>
                                            {loc.live_status && (
                                                <span className="inline-block mt-0.5 px-2 py-0.5 rounded bg-amber-500/25 border border-amber-400/40 text-3xs font-semibold text-amber-200">
                                                    {loc.live_status}
                                                </span>
                                            )}
                                        </div>
                                    </div>

                                    {/* Card Body */}
                                    <div className="p-4 flex-1 flex flex-col gap-3">
                                        {loc.atmosphere && (
                                            <p className="text-xs text-cyan-300/90 italic line-clamp-2">{loc.atmosphere}</p>
                                        )}
                                        {loc.description && (
                                            <p className="text-xs text-gray-300 leading-relaxed line-clamp-3">
                                                {loc.description}
                                            </p>
                                        )}

                                        {/* Live Present Characters */}
                                        <div className="mt-auto pt-2 border-t border-white/5 space-y-2">
                                            <div className="flex items-center justify-between text-2xs text-gray-400">
                                                <span className="inline-flex items-center gap-1 uppercase tracking-wider font-semibold">
                                                    <Users size={11} className="text-purple-400" />
                                                    Here at {presence?.phase || cal.phases[0]?.name}
                                                </span>
                                                <span className="text-gray-500">{here.length}</span>
                                            </div>
                                            {here.length > 0 ? (
                                                <div className="flex flex-wrap gap-1.5">
                                                    {here.map((p) => (
                                                        <span
                                                            key={p.character_id}
                                                            className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full bg-purple-500/15 border border-purple-400/25 text-2xs text-purple-200"
                                                            title={p.activity || ''}
                                                        >
                                                            {p.name}
                                                        </span>
                                                    ))}
                                                </div>
                                            ) : (
                                                <p className="text-2xs text-gray-500">Quiet right now.</p>
                                            )}

                                            {links.length > 0 && (
                                                <div className="flex items-center gap-1.5 flex-wrap pt-1">
                                                    <Route size={11} className="text-cyan-400/70 shrink-0" />
                                                    {links.slice(0, 3).map((lk) => (
                                                        <span
                                                            key={lk.id}
                                                            className="px-2 py-0.5 rounded-md bg-white/[0.04] border border-white/10 text-3xs text-gray-300"
                                                        >
                                                            {lk.target.name} · {lk.ticks}m
                                                        </span>
                                                    ))}
                                                    {links.length > 3 && (
                                                        <span className="text-3xs text-gray-500">+{links.length - 3} more</span>
                                                    )}
                                                </div>
                                            )}
                                        </div>
                                    </div>
                                </div>
                            );
                        })}
                    </div>
                )
            )}

            {/* VIEW 2: UNCLUTTERED INTERACTIVE TRAVEL GRAPH */}
            {atlasView === 'graph' && (
                <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
                    <div className="lg:col-span-2 rounded-2xl border border-white/10 bg-gray-950/90 overflow-hidden relative min-h-[460px]">
                        {showMapBackdrop && mapSrc ? (
                            <img
                                src={mapSrc}
                                alt={`${world.name} map backdrop`}
                                className="absolute inset-0 w-full h-full object-cover opacity-20 pointer-events-none"
                            />
                        ) : (
                            <div
                                className="absolute inset-0 opacity-25 pointer-events-none"
                                style={{
                                    backgroundImage:
                                        'radial-gradient(circle at 1px 1px, rgba(148,163,184,0.35) 1px, transparent 0)',
                                    backgroundSize: '28px 28px',
                                }}
                            />
                        )}
                        <svg viewBox="0 0 1100 620" className="relative w-full h-[460px]">
                            {/* Travel edges */}
                            {locationEdges.map((edge) => {
                                const p1 = nodePositions[edge.source_location_id];
                                const p2 = nodePositions[edge.target_location_id];
                                if (!p1 || !p2) return null;
                                const isHighlighted =
                                    selectedLocation?.id === edge.source_location_id ||
                                    selectedLocation?.id === edge.target_location_id;
                                return (
                                    <g key={edge.id}>
                                        <line
                                            x1={p1.cx}
                                            y1={p1.cy}
                                            x2={p2.cx}
                                            y2={p2.cy}
                                            stroke={isHighlighted ? '#22d3ee' : '#475569'}
                                            strokeOpacity={isHighlighted ? 0.85 : 0.45}
                                            strokeWidth={isHighlighted ? 2.8 : 1.8}
                                            strokeDasharray="6 4"
                                        />
                                        <rect
                                            x={(p1.cx + p2.cx) / 2 - 20}
                                            y={(p1.cy + p2.cy) / 2 - 10}
                                            width="40"
                                            height="20"
                                            rx="6"
                                            fill="#0f172a"
                                            fillOpacity="0.92"
                                            stroke={isHighlighted ? '#22d3ee' : '#334155'}
                                            strokeOpacity="0.7"
                                        />
                                        <text
                                            x={(p1.cx + p2.cx) / 2}
                                            y={(p1.cy + p2.cy) / 2 + 4}
                                            textAnchor="middle"
                                            fill={isHighlighted ? '#a5f3fc' : '#94a3b8'}
                                            fontSize="11"
                                            fontWeight="600"
                                        >
                                            {edge.travel_ticks}m
                                        </text>
                                    </g>
                                );
                            })}

                            {/* Spaced Location Nodes */}
                            {locations.map((loc) => {
                                const pos = nodePositions[loc.id];
                                if (!pos) return null;
                                const active = selectedLocation?.id === loc.id;
                                const here = presence?.by_location?.[loc.id] || [];
                                const labelText = loc.name.length > 22 ? `${loc.name.slice(0, 21)}…` : loc.name;
                                return (
                                    <g
                                        key={loc.id}
                                        onClick={() => onSelectLocation(loc.id)}
                                        className="cursor-pointer"
                                    >
                                        <circle
                                            cx={pos.cx}
                                            cy={pos.cy}
                                            r={active ? 26 : 21}
                                            fill={active ? '#0e7490' : '#1e293b'}
                                            stroke={active ? '#67e8f9' : '#64748b'}
                                            strokeWidth={active ? 3 : 2}
                                        />
                                        <text
                                            x={pos.cx}
                                            y={pos.cy + 4}
                                            textAnchor="middle"
                                            fill="#f8fafc"
                                            fontSize="12"
                                            fontWeight="700"
                                        >
                                            {loc.name.slice(0, 2).toUpperCase()}
                                        </text>
                                        {here.length > 0 && (
                                            <g transform={`translate(${pos.cx + 17}, ${pos.cy - 18})`}>
                                                <circle r="10" fill="#a855f7" stroke="#0f172a" strokeWidth="2" />
                                                <text textAnchor="middle" y="4" fill="#fff" fontSize="10" fontWeight="700">
                                                    {here.length}
                                                </text>
                                            </g>
                                        )}
                                        <rect
                                            x={pos.cx - Math.max(46, labelText.length * 3.8)}
                                            y={pos.cy + 29}
                                            width={Math.max(92, labelText.length * 7.6)}
                                            height="22"
                                            rx="6"
                                            fill="#020617"
                                            fillOpacity="0.88"
                                            stroke={active ? '#22d3ee' : '#1e293b'}
                                            strokeOpacity="0.8"
                                        />
                                        <text
                                            x={pos.cx}
                                            y={pos.cy + 44}
                                            textAnchor="middle"
                                            fill={active ? '#ecfeff' : '#e2e8f0'}
                                            fontSize="11.5"
                                            fontWeight="600"
                                        >
                                            {labelText}
                                        </text>
                                    </g>
                                );
                            })}
                        </svg>
                    </div>

                    {/* Selected Location Inspector */}
                    <div className="rounded-2xl border border-white/10 bg-gray-900/70 overflow-hidden flex flex-col">
                        {selectedLocation ? (
                            <>
                                <div className="relative h-44 bg-gradient-to-br from-slate-800 to-cyan-950/70">
                                    {selectedLocation.image_path ? (
                                        <img
                                            src={assetUrl(selectedLocation.image_path)}
                                            alt={selectedLocation.name}
                                            onClick={() =>
                                                onOpenLightbox?.({
                                                    src: assetUrl(selectedLocation.image_path),
                                                    title: selectedLocation.name,
                                                    category: 'Location',
                                                    subtitle: selectedLocation.atmosphere || selectedLocation.description || '',
                                                    artKey: `location:${selectedLocation.id}`,
                                                })
                                            }
                                            className="w-full h-full object-cover cursor-zoom-in"
                                        />
                                    ) : (
                                        <div className="w-full h-full flex items-center justify-center text-cyan-400/40">
                                            <MapPin size={36} />
                                        </div>
                                    )}
                                    <div className="absolute inset-0 bg-gradient-to-t from-gray-950 via-transparent to-transparent pointer-events-none" />
                                    <div className="absolute bottom-3 left-4 right-4 flex items-end justify-between gap-2">
                                        <h3 className="font-bold text-white text-base truncate">{selectedLocation.name}</h3>
                                        <div className="flex items-center gap-1.5 shrink-0">
                                            <button
                                                type="button"
                                                onClick={() => onEditLocation(selectedLocation)}
                                                className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-gray-950/80 hover:bg-gray-900 border border-white/20 text-2xs font-semibold text-gray-200"
                                            >
                                                <Pencil size={11} /> Edit
                                            </button>
                                            <button
                                                type="button"
                                                onClick={() => onGenerateLocationArt(selectedLocation)}
                                                disabled={generatingLocId === selectedLocation.id}
                                                className="px-2 py-1 rounded-lg bg-cyan-500/20 hover:bg-cyan-500/35 border border-cyan-400/30 text-2xs font-semibold text-cyan-200"
                                            >
                                                {generatingLocId === selectedLocation.id ? 'Queuing…' : 'Art'}
                                            </button>
                                        </div>
                                    </div>
                                </div>
                                <div className="p-4 space-y-3 flex-1 overflow-y-auto">
                                    {selectedLocation.atmosphere && (
                                        <div className="text-xs text-cyan-300/90 italic">{selectedLocation.atmosphere}</div>
                                    )}
                                    {selectedLocation.description && (
                                        <p className="text-xs text-gray-300 leading-relaxed">{selectedLocation.description}</p>
                                    )}
                                    <div>
                                        <div className="text-2xs font-semibold uppercase tracking-wider text-gray-400 mb-2">
                                            Present during {presence?.phase || cal.phases[0]?.name}
                                        </div>
                                        {(presence?.by_location?.[selectedLocation.id] || []).length > 0 ? (
                                            <div className="space-y-1.5">
                                                {(presence?.by_location?.[selectedLocation.id] || []).map((p) => (
                                                    <div
                                                        key={p.character_id}
                                                        className="flex items-center gap-2 rounded-xl bg-white/[0.04] border border-white/5 px-2.5 py-1.5"
                                                    >
                                                        {p.avatar_path ? (
                                                            <img src={p.character_id ? `/api/v2/characters/${p.character_id}/avatar` : assetUrl(p.avatar_path)} alt={p.name} className="w-7 h-7 rounded-full object-cover" onError={(e) => { e.currentTarget.style.display = 'none'; }} />
                                                        ) : (
                                                            <div className="w-7 h-7 rounded-full bg-purple-500/20 flex items-center justify-center text-xs font-bold text-purple-200">
                                                                {p.name?.slice(0, 1)}
                                                            </div>
                                                        )}
                                                        <div className="min-w-0">
                                                            <div className="text-xs font-semibold text-white truncate">{p.name}</div>
                                                            <div className="text-2xs text-gray-400 truncate">{p.activity || 'Present'}</div>
                                                        </div>
                                                    </div>
                                                ))}
                                            </div>
                                        ) : (
                                            <p className="text-xs text-gray-500">Quiet during this phase.</p>
                                        )}
                                    </div>
                                </div>
                            </>
                        ) : (
                            <div className="p-8 text-center text-xs text-gray-500 m-auto">
                                Click any node on the graph to inspect that location.
                            </div>
                        )}
                    </div>
                </div>
            )}

            {/* VIEW 3: CLEAN FULL-BLEED WORLD MAP */}
            {atlasView === 'map' && (
                <div className="rounded-2xl border border-white/10 bg-gray-950/80 overflow-hidden">
                    {mapSrc ? (
                        <>
                            <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3 border-b border-white/10 bg-gray-900/60">
                                <div className="flex items-center gap-2 text-xs text-gray-300">
                                    <Compass size={14} className="text-cyan-400" />
                                    <span className="font-semibold text-white">{world.name} — World Map</span>
                                </div>
                                <div className="flex items-center gap-2">
                                    <button
                                        type="button"
                                        onClick={() =>
                                            onOpenLightbox?.({
                                                src: mapSrc,
                                                title: `${world.name} — World Map`,
                                                category: 'World Map',
                                                subtitle: world.art_prompts?.map_prompt || '',
                                                artKey: 'map:world',
                                            })
                                        }
                                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-white/5 hover:bg-white/10 border border-white/10 text-xs text-gray-200"
                                    >
                                        <Expand size={13} /> Fullscreen
                                    </button>
                                    <button
                                        type="button"
                                        onClick={() => onOpenArtStudioFor?.('map:world')}
                                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-cyan-500/15 hover:bg-cyan-500/25 border border-cyan-400/35 text-xs font-semibold text-cyan-200"
                                    >
                                        <Palette size={13} /> Regenerate Map
                                    </button>
                                </div>
                            </div>
                            <div className="relative bg-gray-950 flex items-center justify-center p-4">
                                <img
                                    src={mapSrc}
                                    alt={`${world.name} map`}
                                    onClick={() =>
                                        onOpenLightbox?.({
                                            src: mapSrc,
                                            title: `${world.name} — World Map`,
                                            category: 'World Map',
                                            subtitle: world.art_prompts?.map_prompt || '',
                                            artKey: 'map:world',
                                        })
                                    }
                                    className="max-h-[72vh] w-auto rounded-xl border border-white/10 shadow-2xl cursor-zoom-in object-contain"
                                />
                            </div>
                        </>
                    ) : (
                        <div className="p-12 text-center space-y-3">
                            <MapIcon size={32} className="mx-auto text-cyan-400/50" />
                            <h3 className="text-sm font-semibold text-white">No World Map Generated Yet</h3>
                            <p className="text-xs text-gray-400 max-w-md mx-auto">
                                Generate a clean textless fantasy cartography map of {world.name} in World Art Studio.
                            </p>
                            <button
                                type="button"
                                onClick={() => onOpenArtStudioFor?.('map:world')}
                                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-cyan-500/20 hover:bg-cyan-500/30 border border-cyan-400/35 text-xs font-semibold text-cyan-200"
                            >
                                <Palette size={14} /> Generate World Map
                            </button>
                        </div>
                    )}
                </div>
            )}
        </div>
    );
}
