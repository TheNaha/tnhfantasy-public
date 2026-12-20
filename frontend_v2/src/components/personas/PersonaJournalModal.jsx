import React, { useEffect, useState } from 'react';
import { BookOpen, Globe2, Plus, Trash2, X } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import toast from 'react-hot-toast';
import { api } from '../../api/client';

export default function PersonaJournalModal({ persona, onClose }) {
    const navigate = useNavigate();
    const [entries, setEntries] = useState([]);
    const [worlds, setWorlds] = useState([]);
    const [note, setNote] = useState('');
    const [targetWorldId, setTargetWorldId] = useState('');
    const [travelNote, setTravelNote] = useState('');
    const [loading, setLoading] = useState(true);
    const [busy, setBusy] = useState(false);

    useEffect(() => {
        if (!persona?.id) return;
        let cancelled = false;
        setLoading(true);
        Promise.all([
            api.get(`/api/v2/personas/${persona.id}/journal`).catch(() => ({ entries: [] })),
            api.get('/api/v2/worlds?limit=100').catch(() => []),
        ]).then(([jRes, wRes]) => {
            if (cancelled) return;
            setEntries(Array.isArray(jRes?.entries) ? jRes.entries : []);
            const wList = Array.isArray(wRes) ? wRes : (Array.isArray(wRes?.items) ? wRes.items : []);
            setWorlds(wList);
            if (wList.length > 0) setTargetWorldId((prev) => prev || wList[0].id);
            setLoading(false);
        });
        return () => { cancelled = true; };
    }, [persona?.id]);

    if (!persona) return null;

    const handleAddNote = async (e) => {
        e.preventDefault();
        if (!note.trim() || busy) return;
        setBusy(true);
        try {
            const res = await api.post(`/api/v2/personas/${persona.id}/journal`, {
                note: note.trim(),
                entry_kind: 'note',
            });
            setEntries((prev) => [...prev, res.entry]);
            setNote('');
            toast.success('Journal entry saved');
        } catch (err) {
            toast.error(err?.message || 'Failed to save journal entry');
        } finally {
            setBusy(false);
        }
    };

    const handleDeleteEntry = async (entryId) => {
        if (busy) return;
        setBusy(true);
        try {
            await api.delete(`/api/v2/personas/${persona.id}/journal/${entryId}`);
            setEntries((prev) => prev.filter((en) => en.id !== entryId));
        } catch (err) {
            toast.error(err?.message || 'Failed to delete entry');
        } finally {
            setBusy(false);
        }
    };

    const handleTravel = async () => {
        if (!targetWorldId || busy) return;
        setBusy(true);
        try {
            const res = await api.post(`/api/v2/personas/${persona.id}/travel-to-world`, {
                world_id: targetWorldId,
                travel_note: travelNote.trim() || undefined,
            });
            toast.success(`Entered ${res?.world_name || 'world'} as ${persona.name}`);
            onClose?.();
            if (res?.chat_id) navigate(`/chat/${res.chat_id}`);
        } catch (err) {
            toast.error(err?.message || 'Failed to launch cross-world run');
        } finally {
            setBusy(false);
        }
    };

    return (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm p-4">
            <div className="w-full max-w-xl rounded-2xl border border-white/15 bg-gray-900 p-5 shadow-2xl space-y-4">
                <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2 text-cyan-300 font-semibold text-sm">
                        <BookOpen size={16} />
                        <span>{persona.name} — Journal &amp; Cross-World Travel</span>
                    </div>
                    <button type="button" onClick={onClose} aria-label="Close journal modal" className="p-1 text-gray-400 hover:text-white">
                        <X size={16} />
                    </button>
                </div>

                {/* Cross-World Travel */}
                <div className="rounded-xl border border-indigo-400/20 bg-indigo-500/5 p-3 space-y-2">
                    <div className="text-2xs font-semibold uppercase tracking-wider text-indigo-300 flex items-center gap-1.5">
                        <Globe2 size={12} /> Travel to Another World
                    </div>
                    <div className="flex flex-col sm:flex-row gap-2">
                        <select
                            value={targetWorldId}
                            onChange={(e) => setTargetWorldId(e.target.value)}
                            className="flex-1 rounded-lg bg-gray-950 border border-white/15 px-2.5 py-1.5 text-xs text-gray-200"
                        >
                            {worlds.map((w) => (
                                <option key={w.id} value={w.id}>{w.name}</option>
                            ))}
                        </select>
                        <button
                            type="button"
                            disabled={!targetWorldId || busy}
                            onClick={handleTravel}
                            className="px-3 py-1.5 rounded-lg bg-indigo-500 hover:bg-indigo-400 text-white text-xs font-semibold disabled:opacity-50"
                        >
                            Enter World
                        </button>
                    </div>
                    <input
                        type="text"
                        value={travelNote}
                        onChange={(e) => setTravelNote(e.target.value)}
                        placeholder="Optional arrival note (e.g. arrived carrying the Brass Ledger)..."
                        className="w-full rounded-lg bg-gray-950 border border-white/10 px-2.5 py-1.5 text-xs text-gray-200 placeholder:text-gray-500"
                    />
                </div>

                {/* Add Note */}
                <form onSubmit={handleAddNote} className="flex gap-2">
                    <input
                        type="text"
                        value={note}
                        onChange={(e) => setNote(e.target.value)}
                        placeholder="Record a memory, scar, promise, or keepsake carried across worlds..."
                        className="flex-1 rounded-lg bg-gray-950 border border-white/15 px-2.5 py-1.5 text-xs text-gray-200 placeholder:text-gray-500"
                    />
                    <button
                        type="submit"
                        disabled={!note.trim() || busy}
                        className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-cyan-500/20 hover:bg-cyan-500/30 border border-cyan-400/40 text-cyan-200 text-xs font-semibold disabled:opacity-50"
                    >
                        <Plus size={12} /> Add
                    </button>
                </form>

                {/* Entries */}
                <div className="max-h-64 overflow-y-auto space-y-1.5 pr-1">
                    {loading ? (
                        <div className="text-xs text-gray-500 py-4 text-center">Loading journal...</div>
                    ) : entries.length === 0 ? (
                        <div className="text-xs text-gray-500 py-4 text-center">No journal entries yet.</div>
                    ) : (
                        entries.slice().reverse().map((en) => (
                            <div key={en.id} className="rounded-lg bg-white/[0.03] border border-white/10 p-2.5 flex items-start justify-between gap-2">
                                <div className="min-w-0">
                                    <div className="text-xs text-gray-200">{en.note}</div>
                                    <div className="text-2xs text-gray-500 mt-0.5">
                                        {en.entry_kind === 'travel' ? 'Cross-world travel' : 'Note'}
                                        {en.world_name ? ` · ${en.world_name}` : ''}
                                    </div>
                                </div>
                                <button
                                    type="button"
                                    onClick={() => handleDeleteEntry(en.id)}
                                    className="p-1 text-gray-500 hover:text-red-400 shrink-0"
                                    title="Delete entry"
                                >
                                    <Trash2 size={12} />
                                </button>
                            </div>
                        ))
                    )}
                </div>
            </div>
        </div>
    );
}
