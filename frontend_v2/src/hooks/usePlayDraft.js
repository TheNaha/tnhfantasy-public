import { useCallback, useEffect, useMemo, useState } from 'react';

const blank = mode => ({ text: '', mode, pov: 'third_person', castIds: [], locationId: '', elapsedTicks: mode === 'meanwhile' ? 0 : null, playVersion: null });

function load(key, mode) {
    const empty = blank(mode);
    try {
        const saved = JSON.parse(sessionStorage.getItem(key));
        if (saved?.mode === mode && typeof saved.text === 'string' && Array.isArray(saved.castIds)) {
            return { ...empty, ...saved };
        }
    } catch { /* Private browsing can disallow storage. */ }
    return empty;
}

export function usePlayDraft(chatId, branchId, mode, version) {
    const key = `tnh.playDraft:${chatId}:${branchId || 'active'}:${mode}`;
    const opened = useMemo(() => load(key, mode), [key, mode]);
    // Mutations close over their original key, not whichever tab is selected when they finish.
    const [records, setRecords] = useState({});
    const current = records[key] || opened;
    const changeDraft = useCallback(patch => {
        setRecords(prev => {
            const old = prev[key] || opened;
            const changes = typeof patch === 'function' ? patch(old) : patch;
            const next = { ...old, error: null, playVersion: old.playVersion ?? version, ...changes };
            return { ...prev, [key]: next };
        });
    }, [key, opened, version]);
    const setMessage = useCallback(value => {
        changeDraft(old => ({ text: typeof value === 'function' ? value(old.text) : value }));
    }, [changeDraft]);
    const acceptDraft = useCallback(() => {
        setRecords(prev => {
            const latest = prev[key] || opened;
            // Any field edited while the request was in flight keeps the draft;
            // clearing it would silently discard the user's selections.
            const fields = ['text', 'pov', 'castIds', 'locationId', 'elapsedTicks'];
            if (fields.some((field) => JSON.stringify(latest[field]) !== JSON.stringify(current[field]))
                || latest.playVersion !== current.playVersion) return prev;
            return { ...prev, [key]: blank(mode) };
        });
    }, [current, key, mode, opened]);
    useEffect(() => {
        for (const [name, draft] of Object.entries(records)) {
            if (name.startsWith('tnh.playDraft:null:')) continue;
            const { text, mode, pov, castIds, locationId, elapsedTicks, playVersion } = draft;
            try {
                if (text || castIds.length || locationId || elapsedTicks) {
                    sessionStorage.setItem(name, JSON.stringify({ text, mode, pov, castIds, locationId, elapsedTicks, playVersion }));
                } else sessionStorage.removeItem(name);
            } catch { /* The in-memory draft remains usable. */ }
        }
    }, [records]);
    const stale = current.playVersion != null && version != null && current.playVersion !== version;
    return { draft: current, changeDraft, setMessage, acceptDraft, draftStale: stale, draftKey: key };
}
