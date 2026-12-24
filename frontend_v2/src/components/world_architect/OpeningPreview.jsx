import { useState } from 'react';
import { Check, Compass, MapPin, Plus, Trash2 } from 'lucide-react';
import { formatWorldClock, phaseAtTick, resolveCalendar } from '../../utils/worldClock';
import StatekeeperTurn0Tab from './StatekeeperTurn0Tab';
import ScenariosMappingTab from './ScenariosMappingTab';

const input = 'block min-w-0 w-full rounded-lg border border-white/15 bg-slate-950/75 px-3 py-2 text-sm text-slate-100 focus:border-emerald-300';
const panel = 'rounded-2xl border border-white/10 bg-white/[.035] p-4 space-y-3 min-w-0';
const action = 'inline-flex items-center justify-center gap-2 min-h-11 rounded-lg border border-white/15 px-3 text-sm hover:bg-white/10';

function Reference({ label, choices, value, onChange, optional = false }) {
    return <label className="min-w-0 space-y-1"><span>{label}</span>
        <select className={input} value={value || ''} onChange={(e) => onChange(e.target.value)}>
            <option value="">{optional ? 'None' : 'Choose…'}</option>
            {value && !choices.some((c) => c.ref === value) && <option value={value}>Missing — choose again</option>}
            {choices.map((c) => <option key={c.ref} value={c.ref}>{c.name || 'Unnamed'}</option>)}
        </select>
    </label>;
}

function SeedList({ title, rows, onChange, children }) {
    if (!rows?.length) return null;
    return <fieldset className="space-y-2">
        <legend className="font-semibold text-slate-100">{title}</legend>
        {rows.map((row, index) => <div key={row.id} className="flex items-start gap-1">
            <div className="flex-1 min-w-0 grid gap-2 sm:grid-cols-2">
                {children(row, (values) => onChange(rows.map((item, i) => i === index ? { ...row, ...values } : item)))}
            </div>
            <button type="button" className={action} aria-label={`Remove ${row.name || row.goal || row.summary}`}
                onClick={() => onChange(rows.filter((_, i) => index !== i))}><Trash2 size={15} /></button>
        </div>)}
    </fieldset>;
}

function OpeningSeed({ opening, actors, places, onEdit }) {
    const seed = opening.initial_state_snapshot || {};
    const holders = [{ ref: 'persona', name: 'You' }, ...actors.map((c) => ({ ...c, ref: `character:${c.ref}` })),
        ...places.map((l) => ({ ...l, ref: `location:${l.ref}` }))];
    const change = (key) => (rows) => onEdit({ initial_state_snapshot: { ...seed, [key]: rows } });
    return <div className="space-y-4">
        <SeedList title="Objects & possessions" rows={seed.objects} onChange={change('objects')}>
            {(obj, edit) => <>
                <label>Object<input className={input} value={obj.name} onChange={(e) => edit({ name: e.target.value })} /></label>
                <Reference label="Held by / placed at" choices={obj.portable ? holders : holders.filter((c) => c.ref.startsWith('location:'))}
                    value={obj.holder} onChange={(holder) => edit({ holder })} />
            </>}
        </SeedList>
        <SeedList title="Obligations & clues" rows={seed.consequence_threads} onChange={change('consequence_threads')}>
            {(th, edit) => <>
                <label>What’s at stake<input className={input} value={th.summary} onChange={(e) => edit({ summary: e.target.value })} /></label>
                <label>Who knows (names)<input className={input} value={(th.witnesses || []).join(',')}
                    onChange={(e) => edit({ witnesses: e.target.value.split(','), visibility: 'on_scene' })} /></label>
            </>}
        </SeedList>
        <SeedList title="Independent plans" rows={seed.npc_plans} onChange={change('npc_plans')}>
            {(plan, edit) => <>
                <label className="sm:col-span-2">Intention · {plan.action}<input className={input} value={plan.goal} onChange={(e) => edit({ goal: e.target.value })} /></label>
                <Reference label="Who" choices={actors} value={plan.actor_id} onChange={(actor_id) => edit({ actor_id })} />
                <Reference label="Where" choices={places} value={plan.location_id} onChange={(location_id) => edit({ location_id })} />
                {['meet', 'tell', 'give'].includes(plan.action) && <Reference label="With whom" choices={actors} value={plan.target_id} onChange={(target_id) => edit({ target_id })} />}
                {['give', 'repair'].includes(plan.action) && <Reference label="Item" choices={(seed.objects || []).map((o) => ({ ref: o.id, name: o.name }))} value={plan.object_id} onChange={(object_id) => edit({ object_id })} />}
                {(plan.thread_id || plan.action === 'tell') && <Reference label="Obligation" optional={plan.action !== 'tell'} choices={(seed.consequence_threads || []).map((t) => ({ ref: t.id, name: t.summary }))} value={plan.thread_id} onChange={(thread_id) => edit({ thread_id: thread_id || null })} />}
                <label>Due after (ticks)<input className={input} type="number" min={1} value={plan.due_in_ticks ?? ''}
                    placeholder={plan.due_day ? `Day ${plan.due_day}, tick ${plan.due_tick}` : 'Delay'}
                    onChange={(e) => edit({ due_in_ticks: Number(e.target.value), due_day: undefined, due_tick: undefined })} /></label>
            </>}
        </SeedList>
        <button type="button" className={action} onClick={() => change('objects')([...(seed.objects || []), {
            id: crypto.randomUUID(), name: '', portable: true, condition: 'intact', holder: 'persona',
        }])}><Plus size={14} /> Add object</button>
    </div>;
}

function syncOpening(sc, cal, places) {
    const tick = sc.start_tick ?? 0;
    const phase = phaseAtTick(cal, tick);
    const name = places.find((l) => l.ref === sc.location_ref)?.name || '';
    const seed = sc.initial_state_snapshot || {};
    return { ...sc, start_phase: phase, story_time: phase, location_name: name, origin: 'user',
        initial_state_snapshot: { ...seed, opening_context: sc.first_mes, world_clock: {
            ...(seed.world_clock || {}), day: sc.start_day, tick, time_of_day: phase, location: name,
        } } };
}

/** A preview selection is local. Only Start here changes the primary. */
export default function OpeningPreview({ draft, onChange, check, onRecheck, onSave, saving, inQueue, onReroll, busy }) {
    const [viewId, setViewId] = useState(null);
    const [detail, setDetail] = useState('people');
    const cal = resolveCalendar(draft.world);
    const openings = draft.scenarios || [];
    const opening = openings.find((s) => s.id === viewId) || openings.find((s) => s.is_primary) || openings[0];
    const actors = [...draft.characters.filter((c) => c.selected !== false), ...(draft.secondary_npcs || []).filter((c) => c.create_character && c.selected !== false)]
        .filter((c) => ['person', 'entity'].includes(c.presence_kind));
    const people = [draft.persona, ...(draft.persona_archetypes || [])].filter((p) => p?.create !== false && p?.selected !== false);
    const places = draft.locations.filter((p) => p.selected !== false);
    const seed = opening?.initial_state_snapshot || {};
    const locks = seed.locked_fields || [];
    const report = draft.analysis_meta?.enrichment_report || {};
    const issues = check?.issues || [];
    const setField = (key, next) => onChange({ ...draft, [key]: next });
    const revise = (key, idx, values) => setField(key, draft[key].map((item, i) => i === idx ? { ...item, ...values, origin: 'user' } : item));
    const setOpenings = (next) => setField('scenarios', next.map((sc) => {
        if (openings.includes(sc)) return sc;
        if (!('cast_refs' in sc)) return syncOpening({ ...sc, cast_refs: [], persona_ref: people[0]?.ref,
            location_ref: places[0]?.ref, start_day: 1, start_tick: cal.phases[0].start_tick }, cal, places);
        return syncOpening(sc, cal, places);
    }));
    const edit = (values) => setOpenings(openings.map((row) => row.id === opening.id ? { ...row, ...values } : row));
    const toggle = (ref) => edit({ cast_refs: opening.cast_refs.includes(ref) ? opening.cast_refs.filter((v) => v !== ref) : [...opening.cast_refs, ref] });
    const editWorld = (values) => setField('world', { ...draft.world, ...values, origin: 'user' });
    const label = (row) => row.origin === 'user' ? 'Edited' : row.origin === 'card' ? 'Source' : 'Suggested';
    const ready = check?.ready && !busy && !saving;
    return <section aria-label="World preview" className="space-y-4 text-sm text-slate-300 min-w-0" onBlur={onRecheck}>
        <div className={panel}>
            <div className="flex gap-2 items-center justify-between flex-wrap">
                <h2 className="font-serif text-2xl text-white">World preview</h2>
                <span className="flex items-center gap-1.5 text-xs text-emerald-200"><Compass size={15} />{report.scale || 'Local'} · {report.tone?.register || draft.world.tone?.register || (typeof report.tone === 'string' ? report.tone : 'Card premise')}</span>
            </div>
            <label className="block">World name<input className={input} value={draft.world.name} onChange={(e) => editWorld({ name: e.target.value })} /></label>
            <p className="leading-relaxed line-clamp-3">{draft.world.description}</p>
            <div className="flex flex-wrap gap-1.5" aria-label="Possible beginnings">
                {openings.map((s, i) => <button type="button" key={s.id} className={`${action} aria-pressed:border-emerald-400 aria-pressed:bg-emerald-400/10`}
                    aria-pressed={s === opening} onClick={() => setViewId(s.id)}>{s.is_primary && <Check size={15} />} {s.title || `Opening ${i + 1}`}</button>)}
            </div>
            {opening && <>
                <blockquote className="rounded-r-xl border-l-2 border-emerald-300/60 bg-black/20 px-4 py-3 leading-relaxed max-h-52 overflow-auto whitespace-pre-wrap break-words text-slate-100">{opening.first_mes}</blockquote>
                <div className="flex items-center justify-between flex-wrap gap-2">
                    <span className="inline-flex items-center gap-2 text-xs"><MapPin size={14} />{formatWorldClock(cal, opening.start_day, opening.start_tick)}</span>
                    {opening.is_primary && opening.selected !== false ? <span className="text-emerald-300">Starting here</span> : <button type="button" className={action} onClick={() => setOpenings(openings.map((r) => ({ ...r, is_primary: r === opening, selected: r === opening || r.selected !== false })))}>Start here</button>}
                </div>
                <div className="grid grid-cols-2 gap-3">
                    <Reference label="Play as" choices={people} value={opening.persona_ref} onChange={(persona_ref) => edit({ persona_ref })} />
                    <Reference label="Start at" choices={places} value={opening.location_ref} onChange={(location_ref) => edit({ location_ref })} />
                    <label>Day<input className={input} type="number" min={1} value={opening.start_day} onChange={(e) => edit({ start_day: Number(e.target.value) })} /></label>
                    <label>Exact tick<input className={input} type="number" min={0} max={cal.ticks_per_day - 1} value={opening.start_tick} onChange={(e) => edit({ start_tick: Number(e.target.value) })} /></label>
                </div>
                <fieldset className="flex flex-wrap gap-x-4"><legend>Here at the start</legend>
                    {actors.map((c) => <label key={c.ref} className="inline-flex gap-2 min-h-11 items-center"><input type="checkbox" checked={opening.cast_refs.includes(c.ref)} onChange={() => toggle(c.ref)} />{c.name}</label>)}
                    {opening.cast_refs.filter((ref) => !actors.some((c) => c.ref === ref)).map((ref) => <button type="button" className={action} key={ref} onClick={() => toggle(ref)}>Remove unavailable actor: {ref}</button>)}
                    {!actors.length && <p className="text-slate-400">Narrator only</p>}
                </fieldset>
                <OpeningSeed opening={opening} actors={actors} places={places} onEdit={edit} />
            </>}
        </div>
        <details className={panel}>
            <summary className="cursor-pointer text-base font-semibold text-slate-100">Edit details</summary>
            <nav className="flex flex-wrap gap-2" aria-label="World details">{['people', 'places', 'openings', 'initial state', 'lore'].map((id) => <button type="button" className={`${action} capitalize aria-pressed:bg-white/10`} key={id} aria-pressed={id === detail} onClick={() => setDetail(id)}>{id}</button>)}</nav>
            {detail === 'people' && <>
                {[draft.persona, ...(draft.persona_archetypes || [])].map((p, i) => <div key={p.ref} className={panel}>
                    {['name', 'description'].map((k) => <label key={k} className="block">Persona {k}<input className={input} value={p[k] || ''} onChange={(e) => i ? revise('persona_archetypes', i - 1, { [k]: e.target.value }) : setField('persona', { ...p, [k]: e.target.value, origin: 'user', create: true })} /></label>)}
                </div>)}
                {['characters', 'secondary_npcs'].flatMap((key) => (draft[key] || []).map((row, i) => {
                    const update = (values) => revise(key, i, values);
                    return <div className={panel} key={row.ref}>
                        <label className="inline-flex gap-2 items-center"><input type="checkbox" checked={row.selected !== false && row.create_character !== false} onChange={(e) => update({ selected: e.target.checked, create_character: e.target.checked })} />Include {row.name} · {label(row)}</label>
                        <label className="block">Name<input className={input} value={row.name} onChange={(e) => update({ name: e.target.value })} /></label>
                        <div className="grid grid-cols-2 gap-2">
                            {Object.entries({ presence_kind: ['person', 'entity', 'interface', 'object', 'place', 'setting'], cast_tier: ['main', 'role'], binding_scope: ['world', 'location', 'user'] }).map(([field, values]) => <Reference key={field} label={field.replace('_', ' ')} value={row[field]} choices={values.map((v) => ({ ref: v, name: v }))} onChange={(v) => update({ [field]: v })} />)}
                            <Reference label="Home" optional choices={places} value={row.default_location_ref} onChange={(default_location_ref) => update({ default_location_ref })} />
                        </div>
                        {['description', 'role_function', ...(row.presence_kind === 'person' ? ['personality'] : [])].map((field) => <label key={field} className="block capitalize">{field.replace('_', ' ')}<textarea className={input} value={row[field] || (field === 'description' ? row.role : '') || ''} onChange={(e) => update({ [field]: e.target.value })} /></label>)}
                        {row.presence_kind === 'entity' && <label><input type="checkbox" checked={!!row.agentive} onChange={(e) => update({ agentive: e.target.checked })} /> Acts independently</label>}
                        {(row.schedule || []).map((slot, j) => <Reference key={slot.phase} label={slot.phase} choices={places} value={slot.location_ref} onChange={(location_ref) => update({ schedule: row.schedule.map((s, n) => n === j ? { ...s, location_ref } : s) })} />)}
                    </div>;
                }))}
            </>}
            {detail === 'places' && <>
                <label className="block">Premise<textarea className={input} value={draft.world.description || ''} onChange={(e) => editWorld({ description: e.target.value })} /></label>
                {draft.locations.map((loc, i) => <div key={loc.ref} className={panel}>
                    <label><input type="checkbox" checked={loc.selected !== false} onChange={(e) => revise('locations', i, { selected: e.target.checked })} /> Include place · {label(loc)}</label>
                    {['name', 'description', 'atmosphere'].map((field) => <label className="block" key={field}>Place {field}<input className={input} value={loc[field] || ''} onChange={(e) => revise('locations', i, { [field]: e.target.value })} /></label>)}
                </div>)}
                <button type="button" className={action} onClick={() => setField('locations', [...draft.locations, { name: '', ref: crypto.randomUUID(), origin: 'user' }])}>Add place</button>
                <h3>Routes</h3>
                {(draft.location_connections || []).map((edge, i) => <div className="grid grid-cols-2 gap-2" key={i}>
                    {['from', 'to'].map((field) => <Reference key={field} label={field} choices={places} value={edge[`${field}_ref`]} onChange={(v) => revise('location_connections', i, { [`${field}_ref`]: v })} />)}
                    <label>Ticks<input type="number" className={input} min={1} value={edge.travel_ticks} onChange={(e) => revise('location_connections', i, { travel_ticks: Number(e.target.value) })} /></label>
                    <label className="self-end"><input type="checkbox" checked={edge.selected !== false} onChange={(e) => revise('location_connections', i, { selected: e.target.checked })} /> Include route</label>
                </div>)}
                <button type="button" className={action} onClick={() => setField('location_connections', [...(draft.location_connections || []), { from_ref: '', to_ref: '', travel_ticks: 15, origin: 'user' }])}>Add route</button>
            </>}
            {detail === 'openings' && <ScenariosMappingTab scenarios={openings} onChangeScenarios={setOpenings} />}
            {detail === 'initial state' && opening && <StatekeeperTurn0Tab snapshot={seed} calendar={draft.world.calendar} lockedFields={locks}
                onToggleLock={(k) => edit({ initial_state_snapshot: { ...seed, locked_fields: locks.includes(k) ? locks.filter((l) => l !== k) : [...locks, k] } })}
                onChangeSnapshot={(snap) => edit({ initial_state_snapshot: snap, start_day: snap.world_clock?.day, start_tick: snap.world_clock?.tick })} />}
            {detail === 'lore' && <>
                <button className={action} type="button" disabled={busy} onClick={() => onReroll('lore')}>Regenerate unedited suggestions</button>
                {(draft.lorebook?.entries || []).map((row, i) => {
                    const update = (values) => setField('lorebook', { ...draft.lorebook, entries: draft.lorebook.entries.map((r, n) => i === n ? { ...r, ...values, origin: 'user' } : r) });
                    return <div key={i} className={panel}>
                        <p>{label(row)} · {row.category || 'Lore'}</p>
                        {row.origin === 'card' ? <p className="whitespace-pre-wrap break-words">{row.content}</p> : <>
                            <label><input type="checkbox" checked={row.selected !== false} onChange={(e) => update({ selected: e.target.checked })} /> Include entry</label>
                            <label className="block">Keys<input className={input} value={(row.keys || []).join(',')} onChange={(e) => update({ keys: e.target.value.split(',') })} /></label>
                            <textarea aria-label="Entry text" className={input} value={row.content} onChange={(e) => update({ content: e.target.value })} />
                        </>}
                    </div>;
                })}
            </>}
        </details>
        <div className={panel}>
            <div role="status" className={check?.ready ? 'text-emerald-200' : 'text-amber-200'}>{busy ? 'Checking this draft…' : check?.ready ? 'Ready to play' : 'Needs review'}</div>
            {issues.map(({ message, path, level }, i) => <p key={`${path}:${i}`} className={level === 'error' ? 'text-rose-200' : 'text-xs text-slate-400'}>{message} <span className="opacity-70">{path}</span></p>)}
            <div className="flex gap-2 flex-wrap justify-end">
                {!check && <button type="button" disabled={busy} className={action} onClick={onRecheck}>Check again</button>}
                {inQueue ? <button type="button" className={action} disabled={busy || !check} onClick={() => onSave(false)}>Return to queue</button> : <>
                    <button type="button" disabled={!ready} className={`${action} disabled:opacity-40`} onClick={() => onSave(false)}>Save world</button>
                    <button type="button" disabled={!ready} className={`${action} font-semibold text-slate-950 bg-emerald-300 hover:!bg-emerald-200 disabled:opacity-40`} onClick={() => onSave(true)}>Create &amp; play</button>
                </>}
            </div>
        </div>
    </section>;
}
