import React, { useMemo, useState } from 'react';
import { useEscapeKey } from '../../hooks/useEscapeKey';
import { bucketWorldId, groupScenarios, partitionByWorld, worldBadge } from '../workspace/worldScope';
import { useCreateCharacter } from '../../hooks/useCharacters';
import { QueryErrorState } from '../common/QueryState';
import ModalOverlay from '../common/ModalOverlay';
import ClockDial from '../chat/WorldClock';
import { formatWorldClock, resolveCalendar, tickOfPhase } from '../../utils/worldClock';
/**
 * World-first story creation.
 *
 * A story is a run inside a world and cannot start without its ingredients:
 * at least one cast member (an inanimate-object character counts — hence the
 * inline quick-create), at least one location, and a scenario (explicit, or
 * the world's fallback — the picker defaults to the world's own scenario
 * when one exists). Create stays disabled until all three are present, with
 * the missing list rendered under the button; the backend enforces the same
 * rule, so this is guidance, not the only gate. Every picker is scoped to
 * the chosen world; foreign options are disabled (crossover is granted from
 * the World page, not at creation time).
 */
export default React.memo(function CreateStoryModal({ title, onTitleChange, onConfirm, onClose, worlds = [], worldId = '', onWorldChange, characters = [], locations = [], scenarios = [], personas = [], charactersError = null, locationsError = null, scenariosError = null, onRetryCharacters, onRetryLocations, onRetryScenarios }) {
    useEscapeKey(onClose, true);

    const bucketId = bucketWorldId(worlds);
    const scopeWorldId = worldId || bucketId || null;
    const selectedWorld = useMemo(() => worlds.find((w) => w.id === scopeWorldId) || null, [worlds, scopeWorldId]);
    const worldCal = useMemo(() => resolveCalendar(selectedWorld), [selectedWorld]);
    const [selectedCharacterIds, setSelectedCharacterIds] = useState([]);
    const [selectedLocationIds, setSelectedLocationIds] = useState([]);
    const [selectedScenarioId, setSelectedScenarioId] = useState('');
    const [selectedPersonaId, setSelectedPersonaId] = useState('');
    const [startDay, setStartDay] = useState(1);
    const [startTick, setStartTick] = useState(null);
    const [newObjectName, setNewObjectName] = useState('');
    const [newObjectDesc, setNewObjectDesc] = useState('');
    const [extraCharacters, setExtraCharacters] = useState([]);
    const createCharacter = useCreateCharacter();

    const effectiveTick = startTick != null ? startTick : tickOfPhase(worldCal, undefined);

    const allCharacters = useMemo(() => [...extraCharacters, ...characters], [extraCharacters, characters]);
    const charParts = partitionByWorld(allCharacters, scopeWorldId, bucketId);
    const locParts = partitionByWorld(locations, scopeWorldId, bucketId);
    const scenarioGroups = useMemo(() => groupScenarios(scenarios), [scenarios]);
    const inScopeScenarios = useMemo(
        () => partitionByWorld(scenarios, scopeWorldId, bucketId),
        [scenarios, scopeWorldId, bucketId]
    );
    const inScopeScenarioIds = useMemo(
        () => new Set([...inScopeScenarios.mine, ...inScopeScenarios.shared].map((s) => s.id)),
        [inScopeScenarios]
    );

    const missing = [];
    if (selectedCharacterIds.length === 0) missing.push('character');
    if (selectedLocationIds.length === 0) missing.push('location');
    if (!selectedScenarioId && inScopeScenarioIds.size === 0) missing.push('scenario');

    const toggle = (setter) => (id) => setter((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
    const toggleCharacter = toggle(setSelectedCharacterIds);
    const toggleLocation = toggle(setSelectedLocationIds);

    const handleAddObject = async () => {
        const name = newObjectName.trim();
        if (!name || createCharacter.isPending) return;
        try {
            const created = await createCharacter.mutateAsync({
                name,
                description: newObjectDesc.trim() || 'An inanimate object in the story.',
                world_id: scopeWorldId || undefined,
            });
            setExtraCharacters((prev) => [created, ...prev]);
            setSelectedCharacterIds((prev) => [...prev, created.id]);
            setNewObjectName('');
            setNewObjectDesc('');
        } catch {
            // The mutation's own error surface handles the toast; keep the form.
        }
    };

    const handleConfirm = () => {
        if (missing.length > 0) return;
        const firstLocId = selectedLocationIds[0] || null;
        const firstLoc = firstLocId ? locations.find((l) => l.id === firstLocId) : null;
        onConfirm({
            title: title.trim(),
            world_id: scopeWorldId || null,
            character_ids: selectedCharacterIds,
            location_ids: selectedLocationIds,
            scenario_id: selectedScenarioId || null,
            persona_id: selectedPersonaId || null,
            start_day: startDay || 1,
            start_tick: effectiveTick,
            start_location_id: firstLocId,
            start_location_label: firstLoc?.name || null,
            require_anchor: true,
        });
    };

    const checkRow = (item, active, onToggle, sub) => (
        <label
            key={item.id}
            className="flex items-center gap-2 px-3 py-2 rounded-lg border border-white/10 bg-gray-800/30 text-gray-200 cursor-pointer text-sm"
            onClick={(e) => { e.preventDefault(); onToggle(item.id); }}
        >
            <input type="checkbox" checked={active} readOnly className="accent-indigo-500" />
            <span className="truncate">{item.name}{sub ? <span className="text-xs text-gray-500"> — {sub}</span> : null}</span>
        </label>
    );

    const disabledRow = (item) => (
        <label key={item.id} className="flex items-center gap-2 px-3 py-2 rounded-lg border border-white/5 bg-gray-800/10 text-gray-600 cursor-not-allowed text-sm">
            <input type="checkbox" disabled className="accent-indigo-500" />
            <span className="truncate">{item.name}<span className="text-xs text-gray-500"> — {worldBadge(item, worlds, bucketId)} · crossover needed</span></span>
        </label>
    );

    return (
        <ModalOverlay onClose={onClose} className="z-50">
            <div
                role="dialog"
                aria-modal="true"
                aria-labelledby="create-story-title"
                className="glass-panel p-6 rounded-2xl border border-white/10 w-full max-w-md mx-4 space-y-4 max-h-[85vh] overflow-y-auto custom-scrollbar"
                onClick={(e) => e.stopPropagation()}
            >
                <h3 id="create-story-title" className="text-lg font-bold text-white">Create Story</h3>
                <div className="space-y-2">
                    <label className="block text-xs font-semibold text-gray-400 uppercase tracking-wider">World</label>
                    {worlds.length > 0 ? (
                        <select
                            aria-label="World"
                            data-testid="create-story-world-select"
                            value={scopeWorldId || ''}
                            onChange={(e) => onWorldChange?.(e.target.value)}
                            className="w-full bg-gray-800/50 border border-gray-700/50 rounded-lg px-3 py-2 text-sm text-gray-200 focus:outline-none focus:border-blue-500/50"
                        >
                            {worlds.map((w) => <option key={w.id} value={w.id}>{w.name}{w.is_shared_bucket ? ' (shared)' : ''}</option>)}
                        </select>
                    ) : (
                        <select aria-label="World" data-testid="create-story-world-select" value="" disabled className="w-full bg-gray-800/50 border border-gray-700/50 rounded-lg px-3 py-2 text-sm text-gray-200 focus:outline-none focus:border-blue-500/50"><option value="">Freeform / shared</option></select>
                    )}
                    <p className="text-xs text-gray-500">Every story runs inside a world. <span className="text-gray-300">Freeform / shared</span> is for one-off runs with no world of their own.</p>
                </div>
                <div className="space-y-2">
                    <label className="block text-xs font-semibold text-gray-400 uppercase tracking-wider">Starting World Clock</label>
                    <div className="flex items-center gap-4 rounded-xl border border-white/10 bg-gray-800/30 p-3">
                        <ClockDial
                            cal={worldCal}
                            tick={effectiveTick}
                            onChange={(next) => setStartTick(next)}
                            size={96}
                        />
                        <div className="flex-1 space-y-2 min-w-0">
                            <div className="flex items-center gap-2">
                                <span className="text-xs text-gray-400">{worldCal.day_noun}</span>
                                <input
                                    type="number"
                                    min="1"
                                    aria-label="Story start day"
                                    value={startDay}
                                    onChange={(e) => setStartDay(Math.max(1, Number(e.target.value) || 1))}
                                    className="w-20 bg-gray-800/70 border border-gray-700/60 rounded-lg px-2.5 py-1.5 text-sm text-gray-200 focus:outline-none focus:border-blue-500/50"
                                />
                            </div>
                            <p className="text-xs text-cyan-300/90 truncate" data-testid="create-story-clock-preview">
                                {formatWorldClock(worldCal, startDay || 1, effectiveTick)}
                            </p>
                            <p className="text-[11px] text-gray-500">Scrub the dial to anchor when this story timeline begins.</p>
                        </div>
                    </div>
                </div>
                <input
                    autoFocus
                    type="text"
                    value={title}
                    onChange={(e) => onTitleChange(e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Enter') handleConfirm(); }}
                    placeholder="Story title..."
                    className="w-full bg-gray-800/50 border border-gray-700/50 rounded-lg px-3 py-2 text-sm text-gray-200 placeholder-gray-500 focus:outline-none focus:border-blue-500/50"
                />
                <div className="space-y-2">
                    <label className="block text-xs font-semibold text-gray-400 uppercase tracking-wider">Cast (at least one)</label>
                    <div className="space-y-1.5 max-h-40 overflow-y-auto custom-scrollbar">
                        {charParts.mine.map((c) => checkRow(c, selectedCharacterIds.includes(c.id), toggleCharacter, null))}
                        {charParts.shared.map((c) => checkRow(c, selectedCharacterIds.includes(c.id), toggleCharacter, 'Shared'))}
                        {charParts.foreign.map(disabledRow)}
                        {charactersError ? (
                            <QueryErrorState noun="characters" error={charactersError} onRetry={onRetryCharacters} />
                        ) : allCharacters.length === 0 ? <p className="text-xs text-gray-500">No characters yet — create one below or from the Characters page.</p> : null}
                    </div>
                    <div className="rounded-lg border border-dashed border-white/10 p-3 space-y-2">
                        <p className="text-xs text-gray-400">New inanimate object (a prop can be a cast member)</p>
                        <div className="flex gap-2">
                            <input type="text" value={newObjectName} onChange={(e) => setNewObjectName(e.target.value)} placeholder="e.g. The Brass Compass" className="flex-1 bg-gray-800/50 border border-gray-700/50 rounded-lg px-2 py-1.5 text-sm text-gray-200 placeholder-gray-500 focus:outline-none focus:border-blue-500/50" />
                            <input type="text" value={newObjectDesc} onChange={(e) => setNewObjectDesc(e.target.value)} placeholder="One-line description (optional)" className="flex-1 bg-gray-800/50 border border-gray-700/50 rounded-lg px-2 py-1.5 text-sm text-gray-200 placeholder-gray-500 focus:outline-none focus:border-blue-500/50" />
                            <button type="button" onClick={handleAddObject} disabled={!newObjectName.trim() || createCharacter.isPending} className="px-3 py-1.5 text-sm bg-indigo-500/20 text-indigo-300 rounded-lg hover:bg-indigo-500/30 transition-colors disabled:opacity-40">{createCharacter.isPending ? 'Adding…' : 'Add'}</button>
                        </div>
                    </div>
                </div>
                <div className="space-y-2">
                    <label className="block text-xs font-semibold text-gray-400 uppercase tracking-wider">Locations (at least one)</label>
                    <div className="space-y-1.5 max-h-40 overflow-y-auto custom-scrollbar">
                        {locParts.mine.map((l) => checkRow(l, selectedLocationIds.includes(l.id), toggleLocation, null))}
                        {locParts.shared.map((l) => checkRow(l, selectedLocationIds.includes(l.id), toggleLocation, 'Shared'))}
                        {locParts.foreign.map(disabledRow)}
                        {locationsError ? (
                            <QueryErrorState noun="locations" error={locationsError} onRetry={onRetryLocations} />
                        ) : locations.length === 0 ? <p className="text-xs text-gray-500">No locations yet — create one from the World page first.</p> : null}
                    </div>
                </div>
                <div className="space-y-2">
                    <label className="block text-xs font-semibold text-gray-400 uppercase tracking-wider">Scenario</label>
                    <select
                        aria-label="Scenario"
                        data-testid="create-story-scenario-select"
                        value={selectedScenarioId}
                        onChange={(e) => setSelectedScenarioId(e.target.value)}
                        className="w-full bg-gray-800/50 border border-gray-700/50 rounded-lg px-3 py-2 text-sm text-gray-200 focus:outline-none focus:border-blue-500/50"
                    >
                        <option value="">World default scenario</option>
                        {scenarioGroups
                            .filter((g) => g.variants.some((v) => inScopeScenarioIds.has(v.id)))
                            .map((g) => (g.variants.length > 1
                                ? <optgroup key={g.key} label={`${g.label} (+${g.variants.length - 1} variants)`}>{g.variants.filter((v) => inScopeScenarioIds.has(v.id)).map((v) => <option key={v.id} value={v.id}>{v.name}</option>)}</optgroup>
                                : <option key={g.key} value={g.variants[0].id}>{g.variants[0].name}</option>))}
                    </select>
                    {scenariosError ? (
                        <QueryErrorState noun="scenarios" error={scenariosError} onRetry={onRetryScenarios} />
                    ) : inScopeScenarioIds.size === 0 ? (
                        <p className="text-xs text-amber-300/90">This world has no scenario yet — a story needs one. Create one from the World page.</p>
                    ) : null}
                </div>
                {personas.length > 0 && (
                    <div className="space-y-2">
                        <label className="block text-xs font-semibold text-gray-400 uppercase tracking-wider">Reader Persona (Optional)</label>
                        <select
                            aria-label="Persona"
                            data-testid="create-story-persona-select"
                            value={selectedPersonaId}
                            onChange={(e) => setSelectedPersonaId(e.target.value)}
                            className="w-full bg-gray-800/50 border border-gray-700/50 rounded-lg px-3 py-2 text-sm text-gray-200 focus:outline-none focus:border-blue-500/50"
                        >
                            <option value="">Third-person / no persona</option>
                            {personas.map((p) => (
                                <option key={p.id} value={p.id}>{p.name}</option>
                            ))}
                        </select>
                    </div>
                )}
                <div className="flex flex-col items-end gap-2">
                    <div className="flex gap-2">
                        <button
                            onClick={onClose}
                            className="px-4 py-2 text-sm rounded-lg text-gray-400 hover:bg-white/10 transition-colors"
                        >
                            Cancel
                        </button>
                        <button
                            onClick={handleConfirm}
                            disabled={!title.trim() || missing.length > 0}
                            className="px-4 py-2 text-sm rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white transition-colors disabled:opacity-40"
                        >
                            Create
                        </button>
                    </div>
                    {missing.length > 0 && (
                        <p className="text-xs text-amber-300/90" data-testid="create-story-missing">
                            Story needs at least: 1 character, 1 location, 1 scenario. Missing: {missing.join(', ')}.
                        </p>
                    )}
                </div>
            </div>
        </ModalOverlay>
    );
});
