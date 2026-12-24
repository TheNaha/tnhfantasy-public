import React, { useRef, useState } from 'react';
import { api } from '../../api';
import { chronicleApi } from '../../api/chronicleApi';
import { useAct, usePulse } from '../../hooks/useTimeline';
import { resolveCalendar } from '../../utils/worldClock';
import StreamingInput from './StreamingInput';

const chip = 'min-h-11 inline-flex items-center justify-center gap-1 rounded-lg border border-[var(--atelier-border)] px-3 text-xs hover:bg-white/10 focus-visible:ring-2 disabled:opacity-50';
const accent = `${chip} bg-[var(--atelier-accent-soft)] text-[var(--atelier-accent)]`;
const field = 'max-w-full min-w-0 min-h-11 rounded-lg bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] px-2 text-xs';

export function DraftNotice({ draft, draftStale, changeDraft, retryScene, openDirector, textareaRef, retry, busy }) {
    const problem = draft?.error;
    if (!problem && !draftStale) return null;
    const reload = draftStale || problem?.field === 'play_version';
    const conflicts = problem?.details?.conflicts || [];
    return (
        <div role="alert" className="mb-2 rounded-xl border border-amber-300/30 bg-amber-950/20 px-3 py-1.5 text-xs text-amber-100">
            {reload ? 'This draft belongs to an earlier moment. Check it against the current scene before sending.' : problem.error || problem.message}
            {conflicts.map(({ field, reason }, i) => <p key={i} className="mt-1"><strong>{field}:</strong> {reason}</p>)}
            <div className="flex flex-wrap gap-x-3 font-medium">
                {reload ? <button className="min-h-11" onClick={async () => {
                    const fresh = await retryScene();
                    if (fresh.data && !fresh.error) changeDraft({ playVersion: fresh.data.play_version, error: null });
                }}>Reload and recheck</button> : <>
                    <button className="min-h-11" onClick={() => { changeDraft({ error: null }); textareaRef?.current?.focus(); }}>Revise</button>
                    {problem?.status === 503 && retry && <button className="min-h-11" disabled={busy} onClick={retry}>Retry check</button>}
                </>}
                <button className="min-h-11" onClick={() => openDirector?.('world')}>Open Director</button>
            </div>
        </div>
    );
}

function ActionChoices({ scene, send, busy, talk }) {
    const [recipient, setRecipient] = useState('');
    const people = scene.present || [];
    const chosen = people.find(c => c.id === recipient) || people[0];
    const here = (scene.objects || []).filter(item => item.holder === 'persona' || item.holder === `location:${scene.location.id}`);
    const action = (label, op, item, target) => <button key={op} type="button" className={chip} disabled={busy}
        aria-label={`${label} ${item.name}${target ? ` to ${target.name}` : ''}`}
        onClick={() => send({ action: op, object_id: item.id, target_id: target?.id })}>{label}</button>;
    return (
        <div className="space-y-1 text-xs">
            {chosen && <div className="flex items-center gap-2">
                <label className="min-w-0 flex gap-2 items-center">With
                    <select aria-label="Recipient" value={chosen.id} className={field} onChange={e => setRecipient(e.target.value)}>
                        {people.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
                    </select>
                </label>
                <button className={chip} onClick={() => talk(chosen.id)}>Talk to {chosen.name}</button>
            </div>}
            {here.map(item => <div key={item.id} className="flex items-center flex-wrap gap-1.5">
                <span className="mr-auto"><strong>{item.name}</strong> · {item.holder === 'persona' ? 'held' : 'here'} · {item.condition}</span>
                {action('Inspect', 'inspect', item)}
                {item.portable && (item.holder === 'persona' ? action('Drop', 'drop', item) : action('Take', 'take', item))}
                {item.portable && item.holder === 'persona' && chosen && action('Give', 'give', item, chosen)}
                {item.condition !== 'broken' && action('Break', 'break', item)}
                {item.condition !== 'intact' && action('Repair', 'repair', item)}
            </div>)}
            {chosen && scene.threads?.map(t => <button key={t.id} className={chip} disabled={busy}
                onClick={() => send({ action: 'tell', thread_id: t.id, target_id: chosen.id })}>Tell {chosen.name}: {t.summary}</button>)}
            <p className="text-[var(--atelier-text-muted)]">Inspect takes no time. An action takes 5 minutes.</p>
        </div>
    );
}

function WaitChoices({ scene, send, busy }) {
    const [custom, setCustom] = useState('');
    const cal = resolveCalendar(scene.calendar);
    const { tick } = scene.world_clock;
    const next = cal.phases.find(p => p.start_tick > tick) || cal.phases[0];
    const until = (next.start_tick - tick + cal.ticks_per_day) % cal.ticks_per_day || cal.ticks_per_day;
    return <div className="flex flex-wrap items-center gap-2 text-xs">
        {[[15, '15 min'], [cal.minutes_per_hour, '1 hour'], [cal.minutes_per_hour * 8, 'Rest 8 hours']].map(([n, label]) => (
            <button className={chip} key={label} disabled={busy || n > 7 * cal.ticks_per_day} onClick={() => send({ minutes_elapsed: n })}>{label}</button>
        ))}
        <button className={chip} disabled={busy} onClick={() => send({ target_phase: next.name })}>Next phase · {next.name} (+{until} min)</button>
        <label>Custom <input aria-label="Custom minutes" type="number" min={1} max={7 * cal.ticks_per_day} className={`${field} w-20`}
            value={custom} onChange={e => setCustom(e.target.value)} /> min</label>
        <button className={accent} disabled={busy || !Number.isInteger(+custom) || +custom < 1 || +custom > 7 * cal.ticks_per_day}
            onClick={() => send({ minutes_elapsed: +custom })}>Wait {custom || '…'} min</button>
    </div>;
}

export default function SceneComposer({
    scene, activeChatId, draft, changeDraft, acceptDraft, draftStale, retryScene, openDirector,
    textareaRef, setMessage, setTargetCharacterId, switchMode, onAccepted, onOpenLedger, composerHeight,
}) {
    const act = useAct();
    const pulse = usePulse();
    const sending = useRef(false);
    const [busy, setBusy] = useState(false);
    const [feedback, setFeedback] = useState('');
    const [bookOnly, setBookOnly] = useState(false);
    const [chapter, setChapter] = useState('');
    const [continuation, setContinuation] = useState(null);
    const { mode, text, pov, castIds, locationId, elapsedTicks } = draft;
    const meanwhile = mode === 'meanwhile';
    const writing = meanwhile || mode === 'write';
    const blocked = busy || draftStale || !scene;
    const submit = async (body = {}) => {
        if (blocked || sending.current) return;
        sending.current = true;
        setBusy(true);
        setFeedback('');
        const playVersion = scene.play_version;
        const common = { timelineId: scene.timeline_id, playVersion };
        try {
            let result;
            if (mode === 'act') {
                result = await act.mutateAsync({ ...common, ...body });
                setFeedback(result.result || result.events?.[0]?.summary || 'Nothing changes.');
            } else if (mode === 'wait') {
                result = await pulse.mutateAsync({ ...common, ...body });
                setFeedback(result.chronicle);
            } else if (body.chapter) {
                await chronicleApi.createChapterDivider(activeChatId, { chapter_title: chapter.trim() });
                setChapter('');
                onAccepted?.({ chat_id: activeChatId });
                return;
            } else if (mode === 'direct') {
                result = await api.post(`/api/v2/chats/${activeChatId}/narrative-beat`, {
                    prompt: text.trim(), minutes_advance: elapsedTicks || 0, run_pulse: elapsedTicks > 0, play_version: playVersion,
                }, { idempotencyKey: crypto.randomUUID() });
            } else {
                const payload = body.continueOnly || {
                    mode: bookOnly || body.authorOnly ? 'author' : text.trim() ? 'author_and_continue' : 'continue',
                    content: text.trim(), prose_pov: pov, is_cutaway: meanwhile,
                    cutaway_location_id: meanwhile && locationId ? locationId : undefined,
                    cutaway_character_ids: meanwhile ? castIds : [], elapsed_ticks: elapsedTicks,
                    skip_state_update: bookOnly,
                };
                result = await chronicleApi.createProse(activeChatId, { ...payload, play_version: playVersion });
                setContinuation(result.continuation_error ? { ...payload, mode: 'continue', content: '', elapsed_ticks: 0 } : null);
                setFeedback(result.continuation_error || (result.message_id ? 'Passage saved.' : ''));
            }
            if (body.text || mode === 'direct' || (writing && !body.continueOnly)) acceptDraft();
            else if (result.changed) changeDraft({ playVersion: result.play_version });
            onAccepted?.(result);
        } catch (error) {
            changeDraft({ error: { error: error.message, ...error.data, status: error.status, retry: body } });
        } finally {
            sending.current = false;
            setBusy(false);
        }
    };
    const send = () => submit(mode === 'act' ? { text: text.trim() } : {});
    const canSend = !blocked && (mode !== 'act' && !bookOnly || text.trim());
    const label = meanwhile ? 'Write a simultaneous cutaway' : writing ? 'Write a passage' : mode === 'act' ? 'Describe an attempt' : 'Direct the next beat';
    const cast = scene?.characters?.filter(c => !c.presence_kind || ['person', 'entity'].includes(c.presence_kind)) || [];
    return <div className="space-y-2 text-[var(--atelier-text)]">
        <DraftNotice {...{ draft, draftStale, changeDraft, retryScene, openDirector, textareaRef, busy }} retry={() => submit(draft.error.retry)} />
        {feedback && <div role="status" className="text-sm flex items-center justify-between gap-2">
            <span>{feedback}</span>
            {continuation ? <button className={chip} disabled={blocked} onClick={() => submit({ continueOnly: continuation })}>Retry continuation</button>
                : !writing && <button className={chip} onClick={() => onOpenLedger?.('journal')}>Why?</button>}
        </div>}
        {mode === 'wait' && scene && <WaitChoices scene={scene} send={submit} busy={blocked} />}
        {mode === 'act' && scene && <ActionChoices scene={scene} send={submit} busy={blocked} talk={id => {
            setTargetCharacterId(id); switchMode('speak');
        }} />}
        {meanwhile && <section aria-label="Cutaway scene" className="space-y-1 rounded-xl border border-amber-300/20 bg-amber-300/5 p-2 text-xs">
            <p className="font-semibold text-amber-200">Author view · Your persona won't witness this scene.</p>
            <div className="flex flex-wrap items-center gap-2">
                <select aria-label="Cutaway location" value={locationId} className={field} onChange={e => changeDraft({ locationId: e.target.value })}>
                    <option value="">Elsewhere</option>
                    {(scene?.locations || []).map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
                </select>
                <label className="inline-flex min-h-11 items-center gap-1.5"><input type="checkbox" checked={!elapsedTicks}
                    onChange={e => changeDraft({ elapsedTicks: e.target.checked ? 0 : 15 })} />Simultaneous</label>
                {!!elapsedTicks && <label>Elapsed minutes <input type="number" min="1" max="10080" value={elapsedTicks}
                    className={`${field} w-20`} onChange={e => changeDraft({ elapsedTicks: +e.target.value })} /></label>}
            </div>
            <div className="flex gap-1 overflow-x-auto">{cast.map(c => <button key={c.id} aria-pressed={castIds.includes(c.id)}
                className={`${castIds.includes(c.id) ? accent : chip} shrink-0`} onClick={() => changeDraft({
                    castIds: castIds.includes(c.id) ? castIds.filter(id => id !== c.id) : [...castIds, c.id],
                })}>{c.name}</button>)}</div>
        </section>}
        {mode === 'direct' && <div className="flex flex-wrap items-center gap-2 text-xs">
            <strong>Director</strong>
            <label>Skip <input className={`${field} w-20`} type="number" min={0} value={elapsedTicks || 0}
                onChange={e => changeDraft({ elapsedTicks: +e.target.value })} /> min</label>
            <input className={field} value={chapter} onChange={e => setChapter(e.target.value)} placeholder="Chapter title" aria-label="Chapter title" />
            <button className={chip} disabled={!chapter.trim() || blocked} onClick={() => submit({ chapter: true })}>Insert chapter</button>
        </div>}
        {writing && <div className="flex flex-wrap items-center gap-2 text-xs">
            <button className={chip} onClick={() => changeDraft({ pov: pov === 'third_person' ? 'second_person' : 'third_person' })}>POV: {pov === 'third_person' ? '3rd' : '2nd'}</button>
            <label className="inline-flex min-h-11 items-center gap-1.5"><input type="checkbox" checked={bookOnly} onChange={e => setBookOnly(e.target.checked)} />Book-only prose</label>
            <button className={`${accent} ml-auto`} disabled={!text.trim() || blocked} onClick={() => submit({ authorOnly: true })}>Add only</button>
        </div>}
        {mode !== 'wait' && <div className="relative">
            <StreamingInput compact textareaRef={textareaRef} value={text} placeholder={label} disabled={busy}
                composerHeight={composerHeight} onChange={e => setMessage(e.target.value)} onKeyDown={e => {
                    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                        e.preventDefault(); if (canSend) send();
                    }
                }} />
            <button className={`${accent} absolute right-1.5 bottom-1.5`} disabled={!canSend} onClick={send}>
                {busy ? 'Checking…' : mode === 'act' ? 'Attempt' : mode === 'direct' ? 'Advance' : bookOnly ? 'Save to Book' : text.trim() ? 'Add & continue' : 'Continue'}
            </button>
        </div>}
    </div>;
}
