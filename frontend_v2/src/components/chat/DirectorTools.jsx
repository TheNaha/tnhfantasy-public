import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useConfirmation } from '../../store/confirmationStore';
import { useCorrect, useIntroduce, useOpenStory } from '../../hooks/useTimeline';

const field = 'block mt-1 min-h-11 w-full rounded-lg bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] px-2';
const button = 'inline-flex items-center min-h-11 rounded-lg px-3 border border-[var(--atelier-border)] hover:bg-white/10 disabled:opacity-50';
const kinds = { link_place: 'Link place', presence: 'Presence', custody: 'Custody', condition: 'Condition', disclose: 'Disclose a fact' };

export default function DirectorTools({ scene, draft, acceptDraft, changeDraft, setComposerMode, closeDirector, onAccepted, onExport }) {
    const { confirm } = useConfirmation();
    const correct = useCorrect();
    const introduce = useIntroduce();
    const openStory = useOpenStory();
    const navigate = useNavigate();
    const [kind, setKind] = useState(draft.error?.field === 'draft' ? 'custody' : 'link_place');
    const [target, setTarget] = useState('');
    const [value, setValue] = useState('');
    const [reason, setReason] = useState('');
    const [changes, setChanges] = useState([]);
    const [record, setRecord] = useState(false);
    const [error, setError] = useState('');
    if (!scene?.characters) return <p className="p-4">Loading Director view…</p>;
    const common = { timelineId: scene.timeline_id, playVersion: scene.play_version };
    const people = scene.characters.filter(c => ['person', 'entity'].includes(c.presence_kind || 'person'));
    const places = scene.locations || [];
    const options = kind === 'link_place' ? [] : kind === 'presence' ? people : kind === 'disclose' ? scene.threads : scene.objects;
    const subject = options.find(o => o.id === target) || options.find(o => o.name && draft.text.toLowerCase().includes(o.name.toLowerCase())) || options[0];
    const recipients = [{ id: 'persona', name: scene.persona.name }, ...people.map(c => ({ id: `character:${c.id}`, name: c.name }))];
    const values = kind === 'link_place' ? places : kind === 'presence' ? [{ id: 'true', name: 'Here' }, { id: 'false', name: 'Elsewhere' }]
        : kind === 'condition' ? ['intact', 'damaged', 'broken'].map(id => ({ id, name: id }))
            : kind === 'disclose' ? recipients : [...recipients, ...places.map(p => ({ id: `location:${p.id}`, name: p.name }))];
    const replacement = values.find(o => o.id === value);
    const pending = correct.isPending || introduce.isPending || openStory.isPending;
    const save = async () => {
        if (!await confirm({ title: 'Record a correction?', confirmText: 'Record correction', message: `${reason} — ${changes.map(c => c.label).join('; ')}${record ? ' · Include this passage' : ''}` })) return;
        try {
            const passage = record ? { content: draft.text, is_cutaway: draft.mode === 'meanwhile',
                cutaway_character_ids: draft.castIds, cutaway_location_id: draft.locationId || null } : undefined;
            const result = await correct.mutateAsync({ ...common, reason, changes: changes.map(c => c.change), passage });
            if (record) acceptDraft();
            else changeDraft({ playVersion: result.play_version });
            closeDirector();
            onAccepted(result);
        } catch (err) { setError(err.data?.error || err.message); }
    };
    const adopt = async () => {
        if (!await confirm({ title: 'Introduce here?', message: 'Add these changes to this path from now on. Earlier moments and other lives will not change.', confirmText: 'Introduce here' })) return;
        try {
            const result = await introduce.mutateAsync({ ...common, world_revision: scene.latest_world_revision });
            closeDirector();
            onAccepted(result);
        } catch (err) { setError(err.data?.error || err.message); }
    };
    const pendingRevision = scene.latest_world_revision > scene.world_revision;
    return <div className="p-4 text-sm space-y-4">
        {error && <p role="alert" className="text-amber-200">{error}</p>}
        {pendingRevision && <section className="rounded-xl border border-amber-300/25 p-3 space-y-2">
            <h4 className="font-semibold">Available in this world</h4>
            <p>{Object.entries(scene.revision_summary?.created || {}).map(([key, n]) => `${key.replaceAll('_', ' ')}: ${n}`).join(', ')} · {scene.revision_summary?.filled || 0} fields filled</p>
            <button className={button} disabled={pending} onClick={adopt}>Introduce here</button>
        </section>}
        <button className={button} onClick={() => { setComposerMode('direct'); closeDirector(); }}>Direct a narrative beat</button>
        <section className="space-y-2">
            <h4 className="font-semibold">Correct this moment</h4>
            <p className="text-xs text-[var(--atelier-text-muted)]">Make a reversible change without advancing time.</p>
            {scene.warnings?.map(w => <p key={w} className="text-amber-200">{w}</p>)}
            <label className="block">Change<select className={field} value={kind} onChange={e => { setKind(e.target.value); setTarget(''); setValue(''); }}>
                {Object.entries(kinds).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
            </select></label>
            {kind !== 'link_place' && <label className="block">Subject<select className={field} value={subject?.id || ''} onChange={e => setTarget(e.target.value)}>
                {options.map(o => <option key={o.id} value={o.id}>{o.name || o.summary}</option>)}
            </select></label>}
            {subject?.holder && <p>Now: {recipients.find(c => c.id === subject.holder)?.name || places.find(p => `location:${p.id}` === subject.holder)?.name} · {subject.condition}</p>}
            <label className="block">Set to<select className={field} value={value} onChange={e => setValue(e.target.value)}>
                <option value="">Choose…</option>
                {values.map(o => <option key={o.id} value={o.id}>{o.name}</option>)}
            </select></label>
            <button className={button} disabled={!replacement || (!subject && kind !== 'link_place')} onClick={() => {
                const change = { kind, id: subject?.id || 'persona', value: kind === 'presence' ? value === 'true' : value };
                setChanges([...changes, { change, label: `${subject?.name || subject?.summary || kinds[kind]} → ${replacement.name}` }]);
                setValue('');
            }}>Add change</button>
            {changes.map((c, i) => <div key={i} className="flex gap-2 items-center justify-between"><span>{c.label}</span><button className={button} onClick={() => setChanges(changes.filter(x => x !== c))}>Remove</button></div>)}
            <label className="block">Reason<textarea className={field} value={reason} onChange={e => setReason(e.target.value)} /></label>
            {draft.text && ['write', 'meanwhile'].includes(draft.mode) && <label className="flex items-center gap-2 min-h-11"><input type="checkbox" checked={record} onChange={e => setRecord(e.target.checked)} />Record this passage with the reviewed changes</label>}
            <button className={`${button} bg-[var(--atelier-accent-soft)]`} disabled={pending || !reason.trim() || (!record && !changes.length)} onClick={save}>Review correction</button>
        </section>
        {!!scene.npc_plans?.length && <section><h4 className="font-semibold">Intentions</h4>
            {scene.npc_plans.map(p => <p className="py-2" key={p.id}>{people.find(c => c.id === p.actor_id)?.name} · {p.goal} · {p.status}</p>)}
        </section>}
        <div className="flex flex-wrap gap-2">
            <button className={button} disabled={pending} onClick={async () => {
                try { const res = await openStory.mutateAsync(common); navigate(`/story/${res.story_id}`); }
                catch (err) { setError(err.message); }
            }}>Open linked Story</button>
            <button className={button} disabled={pending} onClick={onExport}>Export a Story copy</button>
        </div>
    </div>;
}
