import React, { useState } from 'react';
import { UserPlus, Sparkles, MapPin } from 'lucide-react';
import toast from 'react-hot-toast';
import { api } from '../../api';

/**
 * Displays Tier 0 transient scene extras (`state_snapshot.scene_extras`) and
 * recurring emergent NPCs (`state_snapshot.discovered_npcs`) with 1-click
 * promotion into either a Tier 1 Role NPC (location-pinned one-job fixture)
 * or a Tier 2 Main Cast Character.
 */
export default function DiscoveredNpcsCard({
    worldId,
    chatId,
    discoveredNpcs = [],
    sceneExtras = [],
    currentLocation = null,
    onPromoted,
}) {
    const [promotingKey, setPromotingKey] = useState(null);

    const combined = [];
    const seen = new Set();
    for (const ex of (Array.isArray(sceneExtras) ? sceneExtras : [])) {
        if (!ex?.name) continue;
        const low = ex.name.trim().toLowerCase();
        if (seen.has(low)) continue;
        seen.add(low);
        combined.push({
            name: ex.name,
            summary: [ex.role, ex.vibe].filter(Boolean).join(' · '),
            role: ex.role || 'Scene Extra',
            last_location: currentLocation || null,
            tierLabel: 'Extra (fades on leave)',
        });
    }
    for (const npc of (Array.isArray(discoveredNpcs) ? discoveredNpcs : [])) {
        if (!npc?.name) continue;
        const low = npc.name.trim().toLowerCase();
        if (seen.has(low)) continue;
        seen.add(low);
        combined.push({
            name: npc.name,
            summary: npc.summary || '',
            role: npc.summary || 'Recurring NPC',
            last_location: npc.last_location || currentLocation || null,
            tierLabel: 'Emergent NPC',
        });
    }

    if (!worldId || combined.length === 0) {
        return null;
    }

    const handlePromote = async (npc, castTier) => {
        const key = `${npc.name}:${castTier}`;
        if (!npc?.name || promotingKey) return;
        setPromotingKey(key);
        try {
            await api.post(`/api/v2/worlds/${worldId}/npcs/promote`, {
                name: npc.name,
                summary: npc.summary || null,
                default_location: npc.last_location || currentLocation || null,
                chat_id: chatId || null,
                cast_tier: castTier,
                binding_scope: castTier === 'role' ? 'location' : 'world',
                role_function: castTier === 'role' ? (npc.role || npc.summary || null) : null,
            });
            toast.success(
                castTier === 'role'
                    ? `Pinned "${npc.name}" as a Local Role NPC`
                    : `Promoted "${npc.name}" to Main Cast`
            );
            onPromoted?.(npc.name, castTier);
        } catch (err) {
            toast.error(err?.message || `Failed to promote ${npc.name}`);
        } finally {
            setPromotingKey(null);
        }
    };

    return (
        <div className="rounded-xl border border-amber-400/25 bg-amber-950/20 backdrop-blur-md p-3 space-y-2">
            <div className="flex items-center justify-between gap-1.5 text-2xs font-semibold uppercase tracking-wider text-amber-200">
                <span className="inline-flex items-center gap-1.5">
                    <Sparkles size={12} className="text-amber-400" />
                    <span>Extras &amp; Emergent NPCs ({combined.length})</span>
                </span>
            </div>
            <div className="space-y-1.5">
                {combined.map((npc) => (
                    <div
                        key={npc.name}
                        className="rounded-lg bg-gray-950/60 border border-white/10 px-2.5 py-2 space-y-1.5"
                    >
                        <div className="flex items-start justify-between gap-2">
                            <div className="min-w-0">
                                <div className="text-xs font-semibold text-white truncate">{npc.name}</div>
                                {npc.summary && (
                                    <div className="text-2xs text-gray-400 line-clamp-2">{npc.summary}</div>
                                )}
                            </div>
                            <span className="text-3xs px-1.5 py-0.5 rounded bg-white/5 text-amber-200/80 border border-white/10 shrink-0">
                                {npc.tierLabel}
                            </span>
                        </div>
                        <div className="flex items-center gap-1.5 pt-0.5">
                            <button
                                type="button"
                                disabled={Boolean(promotingKey)}
                                onClick={() => handlePromote(npc, 'role')}
                                className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-cyan-500/15 hover:bg-cyan-500/30 border border-cyan-400/30 text-2xs font-medium text-cyan-200 transition-colors disabled:opacity-50"
                                title={`Pin ${npc.name} here as a lightweight Tier 1 Role NPC`}
                            >
                                <MapPin size={10} />
                                {promotingKey === `${npc.name}:role` ? 'Pinning...' : 'Keep as Role NPC'}
                            </button>
                            <button
                                type="button"
                                disabled={Boolean(promotingKey)}
                                onClick={() => handlePromote(npc, 'main')}
                                className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-amber-500/20 hover:bg-amber-500/35 border border-amber-400/40 text-2xs font-medium text-amber-200 transition-colors disabled:opacity-50"
                                title={`Promote ${npc.name} to full Tier 2 Main Cast`}
                            >
                                <UserPlus size={10} />
                                {promotingKey === `${npc.name}:main` ? 'Promoting...' : 'Main Cast'}
                            </button>
                        </div>
                    </div>
                ))}
            </div>
        </div>
    );
}
