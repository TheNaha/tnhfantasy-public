import React, { useState } from 'react';
import { UserPlus, Sparkles } from 'lucide-react';
import toast from 'react-hot-toast';
import { api } from '../../api';

/**
 * Displays named recurring NPCs discovered organically during roleplay
 * (`state_snapshot.discovered_npcs`) with a 1-click "Promote to Cast" button
 * that mints a full Character row in the World Vault.
 */
export default function DiscoveredNpcsCard({ worldId, chatId, discoveredNpcs = [], onPromoted }) {
    const [promotingName, setPromotingName] = useState(null);

    if (!worldId || !Array.isArray(discoveredNpcs) || discoveredNpcs.length === 0) {
        return null;
    }

    const handlePromote = async (npc) => {
        if (!npc?.name || promotingName) return;
        setPromotingName(npc.name);
        try {
            await api.post(`/api/v2/worlds/${worldId}/npcs/promote`, {
                name: npc.name,
                summary: npc.summary || null,
                default_location: npc.last_location || null,
                chat_id: chatId || null,
            });
            toast.success(`Promoted "${npc.name}" to World Cast`);
            onPromoted?.(npc.name);
        } catch (err) {
            toast.error(err?.message || `Failed to promote ${npc.name}`);
        } finally {
            setPromotingName(null);
        }
    };

    return (
        <div className="rounded-xl border border-amber-400/25 bg-amber-950/20 backdrop-blur-md p-3 space-y-2">
            <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-amber-200">
                <Sparkles size={12} className="text-amber-400" />
                <span>Emergent NPCs ({discoveredNpcs.length})</span>
            </div>
            <div className="space-y-1.5">
                {discoveredNpcs.map((npc) => (
                    <div
                        key={npc.name}
                        className="flex items-center justify-between gap-2 rounded-lg bg-gray-950/60 border border-white/10 px-2.5 py-2"
                    >
                        <div className="min-w-0">
                            <div className="text-xs font-semibold text-white truncate">{npc.name}</div>
                            {npc.summary && (
                                <div className="text-[11px] text-gray-400 truncate">{npc.summary}</div>
                            )}
                        </div>
                        <button
                            type="button"
                            disabled={promotingName === npc.name}
                            onClick={() => handlePromote(npc)}
                            className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-amber-500/20 hover:bg-amber-500/35 border border-amber-400/40 text-[11px] font-semibold text-amber-200 shrink-0 transition-colors disabled:opacity-50"
                            title={`Promote ${npc.name} to a full World Cast character`}
                        >
                            <UserPlus size={11} />
                            {promotingName === npc.name ? 'Adding...' : 'Promote'}
                        </button>
                    </div>
                ))}
            </div>
        </div>
    );
}
