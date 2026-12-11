import React, { useContext, useMemo } from 'react';
import { QueryClientContext } from '@tanstack/react-query';
import { ImageIcon, X, Layers, Check, Settings, Book, Calendar, Tag, PenTool, Edit2, Plus, MapPin, Eye, Target, Sparkles, Clock, MessageSquare, Activity, Package } from 'lucide-react';
import clsx from 'clsx';
import { assetUrl } from '../../utils/assetUrl';
import { parseGalleryDate } from '../../utils/dateTime';
import { formatWorldClock, resolveCalendar } from '../../utils/worldClock';
import SamplingControls from '../common/SamplingControls';
import { QueryErrorState } from '../common/QueryState';
import EntityContextInspector from '../workspace/EntityContextInspector';
import WorldLinkRow from '../workspace/WorldLinkRow';
import TensionMeter from '../workspace/TensionMeter';
import TimelineSpine from '../chat/TimelineSpine';
import StoryOutlinePanel from './StoryOutlinePanel';
import ModelPicker from '../llm/ModelPicker';
import FallbackTargetsEditor from '../llm/FallbackTargetsEditor';
import { ensureCrossover } from '../workspace/crossoverGate';
import { useConfirmation } from '../../store/confirmationStore';
import { grantCrossover } from '../../hooks/useWorlds';

export default React.memo(function StoryContextPanel({
    activeTab = 'all', // 'all' | 'state' | 'cast' | 'ai' | 'timeline'
    activeStory,
    activeChapter,
    characters,
    lorebooks,
    locations,
    worlds = [],
    scenarios = [],
    personas = [],
    queryErrors = {},
    storyImages,
    chapters,
    llmModels,
    defaultLlmConfig,
    onClose,
    onShowGallery,
    onUpdateStory,
    onEditCharacter,
    onEditLorebook,
    onEditLocation,
    onOpenRevisions,
    onSnapshotChapter,
    isSnapshotting,
    onStartChat,
    isStartingChat = false,
}) {
    const lorebookContextText = useMemo(
        () => [activeStory?.memory, activeChapter?.content].filter(Boolean).join('\n'),
        [activeStory?.memory, activeChapter?.content]
    );
    const { confirm } = useConfirmation();
    const queryClient = useContext(QueryClientContext);
    const gatedUpdateStory = async (data) => {
        // Crossover gate (see ChatContextPanel): foreign attachments ask for
        // a grant first; declining aborts the save.
        const scopeWorldId = data?.world_id || activeStory?.world_id || null;
        if (scopeWorldId && data && typeof data === 'object') {
            const grant = (vars) => grantCrossover(vars, queryClient);
            const byId = (list) => (id) => (list || []).find((x) => x.id === id);
            const candidates = [];
            for (const cid of data.character_ids || []) candidates.push(byId(characters)(cid));
            for (const bid of data.lorebook_ids || []) candidates.push(byId(lorebooks)(bid));
            for (const lid of data.location_ids || []) candidates.push(byId(locations)(lid));
            if (data.scenario_id) candidates.push(byId(scenarios)(data.scenario_id));
            if (data.persona_id) candidates.push(byId(personas)(data.persona_id));
            for (const item of candidates.filter(Boolean)) {
                const ok = await ensureCrossover({ item, scopeWorldId, worlds, confirm, grant });
                if (!ok) return null;
            }
        }
        return onUpdateStory(data);
    };

    const showTab = (tabId) => activeTab === 'all' || activeTab === tabId;

    return (
        <>
            {activeTab === 'all' && (
                <>
                    <div className="lg:hidden absolute top-3 right-4 z-50">
                        <button onClick={onClose} aria-label="Close story context" className="p-2 bg-gray-800 rounded-full text-white">
                            <X size={16} />
                        </button>
                    </div>
                    <div className="h-16 border-b border-white/5 flex items-center px-4 shrink-0 bg-gray-900/60 backdrop-blur-md">
                        <h3 className="font-semibold text-gray-200 flex items-center gap-2">
                            <ImageIcon size={16} className="text-indigo-400" />
                            Story Context
                        </h3>
                    </div>
                </>
            )}

            <div className="flex-1 overflow-y-auto p-4 custom-scrollbar space-y-4">
                {/* TAB 1: WORLD & STATE */}
                <div className={clsx("space-y-4", !showTab('state') && "hidden")}>
                {(() => {
                    const snap = activeStory?.state_snapshot && typeof activeStory.state_snapshot === 'object' ? activeStory.state_snapshot : {};
                    const wc = snap.world_clock && typeof snap.world_clock === 'object' ? snap.world_clock : {};
                    const activeWorld = (worlds || []).find((w) => w.id === activeStory?.world_id) || null;
                    const worldCal = resolveCalendar(activeWorld);
                    const formattedClock = (wc.day || wc.tick != null || wc.time_of_day)
                        ? formatWorldClock(worldCal, wc.day || 1, wc.tick ?? null, wc.time_of_day)
                        : null;
                    const inv = Array.isArray(snap.inventory) ? snap.inventory : [];
                    const rels = Array.isArray(snap.relationships) ? snap.relationships : [];
                    const statekeeperOn = activeStory?.statekeeper_enabled !== false;
                    const tension = Number(snap.scene_tension ?? 2);
                    return (
                        <div className="glass-panel p-4 rounded-xl border border-cyan-500/15 bg-gradient-to-b from-cyan-950/20 to-gray-900/40 space-y-3" data-testid="story-world-state-card">
                            <div className="flex items-center justify-between gap-2">
                                <h4 className="text-xs font-semibold text-cyan-300 uppercase tracking-widest flex items-center gap-1.5">
                                    <Clock size={12} className="shrink-0" /> World State
                                </h4>
                                <label className="flex items-center gap-1.5 text-[11px] text-gray-400 cursor-pointer select-none">
                                    <input
                                        type="checkbox"
                                        checked={statekeeperOn}
                                        onChange={(e) => gatedUpdateStory({ statekeeper_enabled: e.target.checked })}
                                        className="accent-cyan-500 rounded"
                                    />
                                    Statekeeper
                                </label>
                            </div>

                            {/* Interactive 5-Segment Scene Tension Meter */}
                            <div className="space-y-1">
                                <div className="flex items-center justify-between text-3xs uppercase tracking-wider text-gray-400 font-semibold">
                                    <span>Scene Tension</span>
                                    <span className="font-mono text-amber-300">{tension}/5</span>
                                </div>
                                <TensionMeter
                                    value={tension}
                                    onChange={(nextLevel) => gatedUpdateStory({
                                        state_snapshot: { ...snap, scene_tension: nextLevel },
                                    })}
                                    showLabel={false}
                                />
                            </div>

                            <div className="space-y-1.5 text-xs text-gray-300">
                                {formattedClock && (
                                    <div className="flex items-center gap-1.5 text-cyan-200/90 font-medium">
                                        <Clock size={12} className="shrink-0 text-cyan-400" />
                                        <span className="truncate">{formattedClock}</span>
                                    </div>
                                )}
                                {wc.location && (
                                    <div className="flex items-center gap-1.5 text-gray-200">
                                        <MapPin size={12} className="shrink-0 text-emerald-400" />
                                        <span className="truncate">{wc.location}</span>
                                    </div>
                                )}
                                {(snap.character_mood || snap.current_activity || snap.weather) && (
                                    <div className="flex flex-wrap gap-1.5 pt-1">
                                        {snap.character_mood && (
                                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-purple-500/15 border border-purple-500/20 text-[11px] text-purple-200">
                                                <Activity size={10} /> {snap.character_mood}
                                            </span>
                                        )}
                                        {snap.weather && (
                                            <span className="px-2 py-0.5 rounded-full bg-sky-500/15 border border-sky-500/20 text-[11px] text-sky-200">
                                                {snap.weather}
                                            </span>
                                        )}
                                    </div>
                                )}
                                {snap.current_activity && (
                                    <p className="text-[11px] text-gray-400 line-clamp-2">{snap.current_activity}</p>
                                )}
                                {inv.length > 0 && (
                                    <div className="pt-1">
                                        <div className="text-[10px] uppercase tracking-wider text-gray-500 flex items-center gap-1 mb-1">
                                            <Package size={10} /> Inventory
                                        </div>
                                        <div className="flex flex-wrap gap-1">
                                            {inv.slice(0, 8).map((item, idx) => (
                                                <span key={`${item}-${idx}`} className="px-2 py-0.5 rounded bg-white/5 border border-white/10 text-[11px] text-gray-300">
                                                    {typeof item === 'string' ? item : item?.name || JSON.stringify(item)}
                                                </span>
                                            ))}
                                        </div>
                                    </div>
                                )}
                                {rels.length > 0 && (
                                    <div className="pt-1 space-y-1">
                                        <div className="text-[10px] uppercase tracking-wider text-gray-500">Relationships</div>
                                        {rels.slice(0, 4).map((rel, idx) => (
                                            <div key={`${rel.target_name}-${idx}`} className="flex items-center justify-between gap-2 text-[11px] text-gray-300">
                                                <span className="font-medium truncate">{rel.target_name}</span>
                                                <span className="text-gray-400 truncate max-w-[60%]">{rel.status}</span>
                                            </div>
                                        ))}
                                    </div>
                                )}
                                {!formattedClock && !wc.location && !snap.character_mood && (
                                    <p className="text-[11px] text-gray-500">Statekeeper updates the world clock, location, mood, and inventory as you continue the story.</p>
                                )}
                            </div>
                            {onStartChat && (
                                <button
                                    type="button"
                                    onClick={onStartChat}
                                    disabled={isStartingChat}
                                    className="w-full flex items-center justify-center gap-2 px-3 py-2 rounded-lg bg-cyan-500/15 hover:bg-cyan-500/25 border border-cyan-500/30 text-xs font-semibold text-cyan-200 transition-colors disabled:opacity-50"
                                >
                                    <MessageSquare size={13} />
                                    {isStartingChat ? 'Opening Chat Mode…' : 'Open in Chat Mode'}
                                </button>
                            )}
                        </div>
                    );
                })()}

                <WorldLinkRow
                    worldId={activeStory?.world_id}
                    worlds={worlds}
                    onChange={(next) => gatedUpdateStory({ world_id: next })}
                    queryErrors={queryErrors}
                />

                {/* `Story.scenario_id` is written by Scenarios → Apply and was
                    read by nothing in the UI, so a scenario applied to a story
                    was a write into a void the user could not see or undo. It
                    is not a void server-side — `stories.py` injects the
                    scenario's `prompt_template` into every continuation — which
                    is exactly why it needed a row: the user has to be able to
                    see it and take it off. */}
                <div className="glass-panel p-4 rounded-xl border border-white/5" data-testid="story-scenario-row">
                    <div className="flex items-center justify-between gap-2 mb-3">
                        <h4 className="text-xs font-semibold text-gray-400 uppercase tracking-widest flex items-center gap-1.5 min-w-0">
                            <Sparkles size={12} className="text-purple-400 shrink-0" /> Scenario
                        </h4>
                        {(queryErrors.scenarios || scenarios.length > 0) ? (
                            // A failed scenarios fetch removed the control
                            // instead of reporting the failure, so an applied
                            // scenario became invisible and untakeable — the
                            // same "write into a void" this row exists to end.
                            queryErrors.scenarios ? (
                                <QueryErrorState
                                    noun={queryErrors.scenarios.noun}
                                    error={queryErrors.scenarios.error}
                                    onRetry={queryErrors.scenarios.refetch}
                                />
                            ) : (
                            <select
                                aria-label="Scenario"
                                data-testid="story-scenario-select"
                                value={activeStory?.scenario_id || ''}
                                onChange={(e) => gatedUpdateStory({ scenario_id: e.target.value || null })}
                                className={clsx(
                                    'bg-gray-800 border text-xs rounded px-2 py-1 text-gray-300 focus:outline-none min-w-0 truncate max-w-[60%]',
                                    activeStory?.scenario_id ? 'border-purple-500/30' : 'border-gray-700'
                                )}
                            >
                                <option value="">No scenario</option>
                                {scenarios.map(s => (
                                    <option key={s.id} value={s.id}>{s.name}</option>
                                ))}
                            </select>
                            )
                        ) : null}
                    </div>
                    {(() => {
                        const applied = scenarios.find(s => s.id === activeStory?.scenario_id);
                        if (!activeStory?.scenario_id) {
                            return (
                                <p className="text-xs text-gray-500">
                                    {scenarios.length === 0
                                        ? 'No scenarios yet. A scenario supplies the prompt template used for every continuation.'
                                        : "A scenario's prompt template is injected into every continuation. Applied ones show here."}
                                </p>
                            );
                        }
                        return (
                            <div className="space-y-1.5">
                                <p className="text-xs text-purple-300">
                                    Injected into every continuation of this story.
                                </p>
                                {applied?.description && (
                                    <p className="text-xs text-gray-400 leading-relaxed line-clamp-2">{applied.description}</p>
                                )}
                                {!applied && (
                                    <p className="text-2xs text-gray-500">
                                        Applied scenario <code className="text-gray-600">{activeStory.scenario_id.slice(0, 8)}</code> is no longer in the library.
                                    </p>
                                )}
                            </div>
                        );
                    })()}
                </div>

                <StoryOutlinePanel
                    storyId={activeStory?.id}
                    chapters={chapters}
                    activeChapterId={activeChapter?.id}
                    wordCountGoal={activeStory?.word_count_goal}
                    onOpenRevisions={onOpenRevisions}
                    onSnapshot={onSnapshotChapter}
                    isSnapshotting={isSnapshotting}
                    chaptersError={queryErrors.chapters?.error}
                    onRetryChapters={queryErrors.chapters?.refetch}
                />

                <div className="glass-panel p-4 rounded-xl border border-white/5">
                    <h4 className="text-xs font-semibold text-gray-400 uppercase tracking-widest mb-3 flex items-center gap-2">
                        <Book size={14} /> Story Info
                    </h4>
                    <div className="space-y-3 text-xs text-gray-400">
                        <p>Chapters: {chapters?.length || 0}</p>
                        <div className="flex items-center justify-between gap-2">
                            <p>Status: {activeStory?.is_archived ? 'Archived' : 'Active'}</p>
                            <button
                                onClick={() => gatedUpdateStory({ is_archived: !activeStory?.is_archived })}
                                disabled={!activeStory}
                                className={clsx(
                                    "text-2xs font-medium px-1.5 py-0.5 rounded transition-colors",
                                    activeStory?.is_archived
                                        ? "bg-emerald-500/10 text-emerald-300 hover:bg-emerald-500/20"
                                        : "bg-amber-500/10 text-amber-300 hover:bg-amber-500/20"
                                )}
                                title={activeStory?.is_archived ? 'Restore this story to Active' : 'Archive this story'}
                            >
                                {activeStory?.is_archived ? 'Unarchive' : 'Archive'}
                            </button>
                        </div>
                        {activeStory?.created_at && (
                            <p className="flex items-center gap-1">
                                <Calendar size={10} className="text-gray-600" />
                                Created: {parseGalleryDate(activeStory.created_at).toLocaleDateString()}
                            </p>
                        )}
                    </div>
                </div>

                {/* Description */}
                <div className="glass-panel p-4 rounded-xl border border-white/5">
                    <label className="block text-xs font-semibold text-gray-400 uppercase tracking-wider mb-2">
                        Description
                    </label>
                    <textarea
                        key={`story-description-${activeStory?.id || 'none'}`}
                        defaultValue={activeStory?.description || ''}
                        onBlur={(e) => {
                            const value = e.target.value.trim() || null;
                            if (value !== (activeStory?.description || null)) {
                                gatedUpdateStory({ description: value });
                            }
                        }}
                        aria-label="Story description" placeholder="A brief description of this story world..."
                        rows={3}
                        className="w-full bg-gray-800/50 border border-gray-700/50 rounded-lg px-3 py-2 text-sm text-gray-200 placeholder-gray-500 focus:outline-none focus:border-purple-500/50 resize-none"
                    />
                </div>
                </div>

                {/* TAB 2: CAST, LORE & GALLERY */}
                <div className={clsx("space-y-4", !showTab('cast') && "hidden")}>
                <EntityContextInspector
                    title="Entity Inspector"
                    subtitle="What this story currently feeds the model"
                    characters={characters}
                    characterIds={activeStory?.character_ids || []}
                    lorebooks={lorebooks}
                    characterLorebookLinks={characters.flatMap(c => (c.lorebook_ids || []).map(lorebookId => ({ lorebookId, characterName: c.name })))}
                    lorebookIds={activeStory?.lorebook_ids || []}
                    locations={locations}
                    locationIds={activeStory?.location_ids || []}
                    contextText={lorebookContextText}
                    onEditCharacter={onEditCharacter}
                    onEditLorebook={onEditLorebook}
                    onEditLocation={onEditLocation}
                    extraLinks={[
                        { to: '/activity', label: 'Activity', icon: Calendar },
                        { to: '/world-graph', label: 'Relationships', icon: Layers },
                    ]}
                />

                <div className="glass-panel p-4 rounded-xl border border-white/5">
                    <h4 className="text-xs font-semibold text-gray-400 uppercase tracking-widest mb-3 flex items-center gap-2">
                        <Layers size={14} /> Characters
                    </h4>
                    {queryErrors.characters ? (
                        <QueryErrorState
                            noun={queryErrors.characters.noun}
                            error={queryErrors.characters.error}
                            onRetry={queryErrors.characters.refetch}
                        />
                    ) : characters.length === 0 ? (
                        <p className="text-sm text-gray-500 text-center py-3 border border-dashed border-gray-700/50 rounded-lg">No characters</p>
                    ) : (
                        <div className="space-y-2">
                            {characters.map(char => {
                                const isActive = (activeStory?.character_ids || []).includes(char.id);
                                return (
                                    <div key={char.id} className={clsx(
                                        "w-full flex items-center justify-between px-3 py-2 rounded-lg text-sm transition-colors group",
                                        isActive ? "bg-indigo-500/20 text-indigo-300 border border-indigo-500/30" : "bg-gray-800/30 text-gray-400 hover:bg-white/5 border border-transparent"
                                    )}>
                                        <button
                                            onClick={() => {
                                                const current = activeStory?.character_ids || [];
                                                const newIds = isActive ? current.filter(id => id !== char.id) : [...current, char.id];
                                                gatedUpdateStory({ character_ids: newIds });
                                            }}
                                            className="flex-1 text-left flex items-center gap-2 min-w-0"
                                        >
                                            {isActive ? <Check size={14} className="text-indigo-400 shrink-0" /> : <div className="w-3.5 h-3.5 rounded border border-gray-600 shrink-0" />}
                                            <div className="min-w-0">
                                                <p className="truncate font-medium">{char.name}</p>
                                            </div>
                                        </button>
                                        <button
                                            onClick={(e) => {
                                                e.stopPropagation();
                                                onEditCharacter?.(char);
                                            }}
                                            className="p-1 rounded text-gray-500 hover:text-indigo-400 hover:bg-white/10 opacity-0 group-hover:opacity-100 transition-opacity"
                                            title="Edit Character"
                                        >
                                            <Edit2 size={12} />
                                        </button>
                                    </div>
                                );
                            })}
                        </div>
                    )}
                </div>

                <div className="glass-panel p-4 rounded-xl border border-white/5">
                    <div className="flex items-center justify-between mb-3">
                        <h4 className="text-xs font-semibold text-gray-400 uppercase tracking-widest flex items-center gap-2">
                            <Layers size={14} /> Lorebooks
                        </h4>
                        <button
                            onClick={() => onEditLorebook?.(null)}
                            className="p-1 rounded text-gray-500 hover:text-indigo-400 hover:bg-white/10 transition-colors"
                            title="New Lorebook"
                        >
                            <Plus size={14} />
                        </button>
                    </div>
                    {queryErrors.lorebooks ? (
                        <QueryErrorState
                            noun={queryErrors.lorebooks.noun}
                            error={queryErrors.lorebooks.error}
                            onRetry={queryErrors.lorebooks.refetch}
                        />
                    ) : lorebooks.length === 0 ? (
                        <p className="text-sm text-gray-500 text-center py-3 border border-dashed border-gray-700/50 rounded-lg">No lorebooks</p>
                    ) : (
                        <div className="space-y-2">
                            {lorebooks.map(lb => {
                                const isActive = (activeStory?.lorebook_ids || []).includes(lb.id);
                                return (
                                    <div key={lb.id} className={clsx(
                                        "w-full flex items-center justify-between px-3 py-2 rounded-lg text-sm transition-colors group",
                                        isActive ? "bg-indigo-500/20 text-indigo-300 border border-indigo-500/30" : "bg-gray-800/30 text-gray-400 hover:bg-white/5 border border-transparent"
                                    )}>
                                        <button
                                            onClick={() => {
                                                const current = activeStory?.lorebook_ids || [];
                                                const newIds = isActive ? current.filter(id => id !== lb.id) : [...current, lb.id];
                                                gatedUpdateStory({ lorebook_ids: newIds });
                                            }}
                                            className="flex-1 text-left flex items-center gap-2 min-w-0"
                                        >
                                            {isActive ? <Check size={14} className="text-indigo-400 shrink-0" /> : <div className="w-3.5 h-3.5 rounded border border-gray-600 shrink-0" />}
                                            <div className="min-w-0">
                                                <p className="truncate font-medium">{lb.name}</p>
                                                {lb.description && <p className="text-xs text-gray-500 truncate">{lb.description}</p>}
                                            </div>
                                        </button>
                                        <button
                                            onClick={(e) => {
                                                e.stopPropagation();
                                                onEditLorebook?.(lb);
                                            }}
                                            className="p-1 rounded text-gray-500 hover:text-indigo-400 hover:bg-white/10 opacity-0 group-hover:opacity-100 transition-opacity"
                                            title="Edit Lorebook"
                                        >
                                            <Edit2 size={12} />
                                        </button>
                                    </div>
                                );
                            })}
                        </div>
                    )}
                </div>

                <div className="glass-panel p-4 rounded-xl border border-white/5">
                    <div className="flex items-center justify-between mb-3">
                        <h4 className="text-xs font-semibold text-gray-400 uppercase tracking-widest flex items-center gap-2">
                            <MapPin size={14} className="text-emerald-400" /> Locations
                        </h4>
                        <button
                            onClick={() => onEditLocation?.(null)}
                            className="p-1 rounded text-gray-500 hover:text-emerald-400 hover:bg-white/10 transition-colors"
                            title="New Location"
                        >
                            <Plus size={14} />
                        </button>
                    </div>
                    {queryErrors.locations ? (
                        <QueryErrorState
                            noun={queryErrors.locations.noun}
                            error={queryErrors.locations.error}
                            onRetry={queryErrors.locations.refetch}
                        />
                    ) : locations.length === 0 ? (
                        <p className="text-sm text-gray-500 text-center py-3 border border-dashed border-gray-700/50 rounded-lg">No locations</p>
                    ) : (
                        <div className="space-y-2">
                            {locations.map(loc => {
                                const isActive = (activeStory?.location_ids || []).includes(loc.id);
                                return (
                                    <div key={loc.id} className={clsx(
                                        "w-full flex items-center justify-between px-3 py-2 rounded-lg text-sm transition-colors group",
                                        isActive ? "bg-emerald-500/20 text-emerald-300 border border-emerald-500/30" : "bg-gray-800/30 text-gray-400 hover:bg-white/5 border border-transparent"
                                    )}>
                                        <button
                                            onClick={() => {
                                                const current = activeStory?.location_ids || [];
                                                const newIds = isActive ? current.filter(id => id !== loc.id) : [...current, loc.id];
                                                gatedUpdateStory({ location_ids: newIds });
                                            }}
                                            className="flex-1 text-left flex items-center gap-2 min-w-0"
                                        >
                                            {isActive ? <Check size={14} className="text-emerald-400 shrink-0" /> : <div className="w-3.5 h-3.5 rounded border border-gray-600 shrink-0" />}
                                            <div className="min-w-0">
                                                <p className="truncate font-medium">{loc.name}</p>
                                                {loc.description && <p className="text-xs text-gray-500 truncate">{loc.description}</p>}
                                            </div>
                                        </button>
                                        <button
                                            onClick={(e) => {
                                                e.stopPropagation();
                                                onEditLocation?.(loc);
                                            }}
                                            className="p-1 rounded text-gray-500 hover:text-emerald-400 hover:bg-white/10 opacity-0 group-hover:opacity-100 transition-opacity"
                                            title="Edit Location"
                                        >
                                            <Edit2 size={12} />
                                        </button>
                                    </div>
                                );
                            })}
                        </div>
                    )}
                </div>

                <div className="glass-panel p-4 rounded-xl border border-white/5">
                    <div className="flex items-center justify-between mb-3">
                        <h4 className="text-xs font-semibold text-gray-400 uppercase tracking-widest flex items-center gap-2">
                            <ImageIcon size={14} /> Chapter Images
                        </h4>
                        <button
                            onClick={onShowGallery}
                            className="text-xs text-indigo-400 hover:text-indigo-300 transition-colors"
                        >
                            View all ({storyImages.length})
                        </button>
                    </div>
                    {activeChapter?.image_paths?.length > 0 ? (
                        <div className="space-y-2">
                            {activeChapter.image_paths.map((path, idx) => (
                                <div key={idx} className="rounded-lg overflow-hidden border border-white/10">
                                    <img src={assetUrl(path)} alt={`Scene ${idx + 1}`} loading="lazy" decoding="async" className="w-full h-auto" />
                                </div>
                            ))}
                        </div>
                    ) : (
                        <div className="h-32 border border-dashed border-gray-700 rounded-xl flex flex-col items-center justify-center text-gray-500 gap-2">
                            <ImageIcon size={24} className="opacity-50" />
                            <p className="text-xs">No illustrations yet</p>
                        </div>
                    )}
                </div>
                </div>

                {/* TAB 3: AI MODEL & STYLE */}
                <div className={clsx("space-y-4", !showTab('ai') && "hidden")}>
                 <div className="bg-gray-800/50 p-4 rounded-xl border border-gray-700/50 space-y-4">
                     <div className="flex items-center gap-2 mb-2">
                         <Settings size={16} className="text-gray-400" />
                         <h3 className="font-semibold text-gray-200">AI Model Settings</h3>
                     </div>
                     <div>
                         <label className="text-xs font-semibold text-gray-400 uppercase tracking-wider block mb-2">Text Model</label>
                        <ModelPicker
                            idBase="story-ai-model"
                            ariaLabel="Per-story model"
                            value={activeStory?.llm_model || ''}
                            onChange={(value) => gatedUpdateStory({ llm_model: value || null })}
                            options={(llmModels || [])
                                .filter((m) => !m?.is_placeholder)
                                .map((m) => (typeof m === 'string' ? m : { ...m, id: m.id, label: m.name || m.id }))}
                            placeholder={`Provider Default (${defaultLlmConfig?.model_id || 'default'})`}
                            onClear={() => gatedUpdateStory({ llm_model: null })}
                            caption="Model pin only — the provider is the rp role target."
                        />
                         <p className="text-xs text-gray-500 mt-1">Per-story model override; used for continuations and titles.</p>
                        <FallbackTargetsEditor
                            value={activeStory?.llm_fallback_targets || []}
                            onChange={(value) => gatedUpdateStory({ llm_fallback_targets: value })}
                            providers={[]}
                        />
                     </div>
                     <SamplingControls values={activeStory || {}} onChange={onUpdateStory} />
                      <div>
                          <div className="flex items-center justify-between mb-1.5">
                              <p className="text-xs text-gray-300 font-medium">Autonomous Illustration</p>
                              <span className="text-xs text-gray-500 font-mono">
                                  {activeStory?.max_agentic_images != null
                                      ? (activeStory.max_agentic_images > 0
                                          ? `${activeStory.max_agentic_images} image${activeStory.max_agentic_images === 1 ? '' : 's'} max`
                                          : 'Off')
                                      : 'Global default (2)'}
                              </span>
                          </div>
                          <input
                              type="range"
                              min="0"
                              max="10"
                              step="1"
                              value={activeStory?.max_agentic_images ?? 2}
                              onChange={(e) => gatedUpdateStory({ max_agentic_images: parseInt(e.target.value) })}
                              className="w-full accent-purple-500"
                              title="How many images the AI may spend on one story continuation. 0 disables autonomous illustration." 
                          />
                          <div className="flex justify-between text-2xs text-gray-600 mt-0.5">
                              <span>Off</span><span>5</span><span>10</span>
                          </div>
                          <p className="text-xs text-gray-500 mt-1">While continuing the story, the AI can illustrate scenes itself; generated art attaches to this chapter.</p>
                          {activeStory?.max_agentic_images != null && (
                              <button
                                  onClick={() => gatedUpdateStory({ max_agentic_images: null })}
                                  className="mt-1 text-2xs text-gray-500 hover:text-red-400 transition-colors"
                              >
                                  Reset to global default
                              </button>
                          )}
                      </div>

                      <div>
                          <p className="text-xs text-gray-300 font-medium mb-1.5">Reader character</p>
                          {(queryErrors.personas || personas.length > 0) && (
                              <div className="mb-2">
                                  <label htmlFor="story-library-persona" className="block text-2xs font-semibold text-gray-500 uppercase tracking-wider mb-1">
                                      Library Persona
                                  </label>
                                  {queryErrors.personas ? (
                                      <QueryErrorState
                                          noun={queryErrors.personas.noun}
                                          error={queryErrors.personas.error}
                                          onRetry={queryErrors.personas.refetch}
                                      />
                                  ) : (
                                      <select
                                          id="story-library-persona"
                                          data-testid="story-persona-select"
                                          value={activeStory?.persona_id || ''}
                                          onChange={(e) => gatedUpdateStory({ persona_id: e.target.value || null })}
                                          className="w-full bg-gray-900 border border-white/10 text-xs rounded-lg px-2.5 py-1.5 text-gray-300 focus:outline-none focus:border-purple-500/60"
                                      >
                                          <option value="">None (custom fields only)</option>
                                          {personas.map(p => (
                                              <option key={p.id} value={p.id}>{p.name}</option>
                                          ))}
                                      </select>
                                  )}
                              </div>
                          )}
                          <input
                              key={`story-persona-name-${activeStory?.id}-${activeStory?.persona_name ?? ''}`}
                              defaultValue={activeStory?.persona_name ?? ''}
                              onBlur={(e) => {
                                  const val = e.target.value.trim() || null;
                                  if (val !== (activeStory?.persona_name || null)) {
                                      gatedUpdateStory({ persona_name: val });
                                  }
                              }}
                              placeholder="Who “you” are in this story"
                              className="w-full bg-gray-900 border border-white/10 rounded-lg px-2.5 py-1.5 text-xs text-gray-200 placeholder:text-gray-600 focus:outline-none focus:border-purple-500/60"
                              title="The character you play. The model writes the world's reaction to this person."
                          />
                          <textarea
                              key={`story-persona-desc-${activeStory?.id}-${activeStory?.persona_description ?? ''}`}
                              defaultValue={activeStory?.persona_description ?? ''}
                              onBlur={(e) => {
                                  const val = e.target.value.trim() || null;
                                  if (val !== (activeStory?.persona_description || null)) {
                                      gatedUpdateStory({ persona_description: val });
                                  }
                              }}
                              rows={2}
                              placeholder="A tired courier with a bad knee…"
                              className="mt-1.5 w-full bg-gray-900 border border-white/10 rounded-lg px-2.5 py-1.5 text-xs text-gray-200 placeholder:text-gray-600 resize-none focus:outline-none focus:border-purple-500/60"
                              title="How you present: appearance, manner, what others notice first."
                          />
                          {(activeStory?.persona_name || activeStory?.persona_description || activeStory?.persona_id) && (
                              <button
                                  onClick={() => gatedUpdateStory({ persona_name: null, persona_description: null, persona_id: null })}
                                  className="mt-1 text-2xs text-gray-500 hover:text-red-400 transition-colors"
                              >
                                  Clear
                              </button>
                          )}
                      </div>
                 </div>

                {/* Genre */}
                <div className="glass-panel p-4 rounded-xl border border-white/5">
                    <label className="block text-xs font-semibold text-gray-400 uppercase tracking-wider mb-2 flex items-center gap-1.5">
                        <Tag size={12} className="text-purple-400" /> Genre
                    </label>
                    <input
                        key={`story-genre-${activeStory?.id || 'none'}`}
                        type="text"
                        defaultValue={activeStory?.genre || ''}
                        onBlur={(e) => {
                            const value = e.target.value.trim() || null;
                            if (value !== (activeStory?.genre || null)) {
                                gatedUpdateStory({ genre: value });
                            }
                        }}
                        placeholder="e.g. Fantasy, Cyberpunk, Horror"
                        className="w-full bg-gray-800/50 border border-gray-700/50 rounded-lg px-3 py-2 text-sm text-gray-200 placeholder-gray-500 focus:outline-none focus:border-purple-500/50 transition-colors"
                    />
                    <p className="text-xs text-gray-500 mt-1">Steer story continuation tone/style.</p>
                </div>

                {/* Writing preferences */}
                <div className="glass-panel p-4 rounded-xl border border-white/5 space-y-3">
                    <label className="block text-xs font-semibold text-gray-400 uppercase tracking-wider flex items-center gap-1.5">
                        <Eye size={12} className="text-sky-400" /> Writing Preferences
                    </label>
                    <div>
                        <label className="block text-xs text-gray-500 mb-1">Narration perspective</label>
                        <select
                            value={activeStory?.pov || ''}
                            onChange={(e) => {
                                gatedUpdateStory({ pov: e.target.value || null });
                            }}
                            className="w-full bg-gray-800/50 border border-gray-700/50 rounded-lg px-3 py-2 text-sm text-gray-200 focus:outline-none focus:border-purple-500/50 transition-colors"
                        >
                            <option value="">Story default</option>
                            <option value="first">First person (I)</option>
                            <option value="second">Second person (You)</option>
                            <option value="third">Third person (He/She/They)</option>
                        </select>
                    </div>
                    <div>
                        <label className="block text-xs text-gray-500 mb-1">Word count goal (optional)</label>
                        <input
                            key={`story-word-count-${activeStory?.id || 'none'}`}
                            type="number"
                            min="0"
                            defaultValue={activeStory?.word_count_goal ?? ''}
                            onBlur={(e) => {
                                const value = parseInt(e.target.value, 10);
                                const nextValue = Number.isFinite(value) && value > 0 ? value : null;
                                if (nextValue !== (activeStory?.word_count_goal ?? null)) {
                                    gatedUpdateStory({ word_count_goal: nextValue });
                                }
                            }}
                            placeholder="e.g. 50000"
                            className="w-full bg-gray-800/50 border border-gray-700/50 rounded-lg px-3 py-2 text-sm text-gray-200 placeholder-gray-500 focus:outline-none focus:border-purple-500/50 transition-colors"
                        />
                        <p className="text-xs text-gray-500 mt-1"><Target size={9} className="inline mr-0.5 -mt-px" />Shows a progress bar in the editor.</p>
                    </div>
                </div>

                {/* Memory / Author's Note */}
                <div className="glass-panel p-4 rounded-xl border border-white/5">
                    <label className="block text-xs font-semibold text-gray-400 uppercase tracking-wider mb-2 flex items-center gap-1.5">
                        <PenTool size={12} className="text-amber-400" /> Memory (Author&apos;s Note)
                    </label>
                    <textarea
                        key={`story-memory-${activeStory?.id || 'none'}`}
                        defaultValue={activeStory?.memory || ''}
                        onBlur={(e) => {
                            const value = e.target.value.trim() || null;
                            if (value !== (activeStory?.memory || null)) {
                                gatedUpdateStory({ memory: value });
                            }
                        }}
                        aria-label="Persistent facts the AI should always remember" placeholder="Persistent facts the AI should always remember (e.g. the protagonist is cursed to turn to stone at midnight)..."
                        rows={3}
                        className="w-full bg-gray-800/50 border border-gray-700/50 rounded-lg px-3 py-2 text-sm text-gray-200 placeholder-gray-500 focus:outline-none focus:border-amber-500/50 resize-none"
                    />
                    <p className="text-xs text-gray-500 mt-1">Injected into every story continuation prompt.</p>
                </div>
                </div>

                {/* TAB 4: TIMELINE */}
                <div className={clsx("space-y-4", !showTab('timeline') && "hidden")}>
                    <TimelineSpine kind="story" ownerId={activeStory?.id} />
                </div>
            </div>
        </>
    );
});
