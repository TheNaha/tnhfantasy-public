import { useMemo, useRef, useState } from 'react';
import { AlertTriangle, Loader2, Sparkles } from 'lucide-react';
import { Button } from '../ui/Button';
import { Dialog, DialogContent } from '../ui/Dialog';
import { QueryErrorState } from '../common/QueryState';
import {
    useApplyWorldAdditions,
    usePreviewWorldAdditions,
} from '../../hooks/useWorldOnboarding';

const KIND_LABELS = {
    character: 'Character',
    location: 'Place',
    edge: 'Connection',
    persona: 'Persona',
    scenario: 'Opening',
    lorebook: 'Lorebook',
};

function humanize(value) {
    return String(value || '')
        .split('.')
        .at(-1)
        .replace(/[_-]+/g, ' ')
        .replace(/([a-z])([A-Z])/g, '$1 $2')
        .replace(/^./, (first) => first.toUpperCase());
}

function fieldValue(target, field) {
    if (!target || !field) return undefined;
    return field.split('.').reduce((value, key) => value?.[key], target);
}

function proposalTitle(proposal, targets) {
    const kind = KIND_LABELS[proposal.kind] || humanize(proposal.kind) || 'Addition';
    const value = proposal.value;
    const target = targets.get(`${proposal.kind}:${proposal.id}`);
    const name = target?.name || target?.title || value?.name || value?.title || value?.label;
    const subject = name ? `${kind}: ${name}` : kind;
    const field = proposal.field ? humanize(proposal.field.replace(/_ids?$/, '')) : null;
    return field ? `${subject} — ${field}` : subject;
}

function isEmpty(value) {
    return value === undefined
        || value === null
        || value === ''
        || (Array.isArray(value) && value.length === 0);
}

function displayReference(value) {
    if (value?.$proposal_ref) return value.name || 'New addition';
    if (value?.id && value?.name && Object.keys(value).length === 2) return value.name;
    return value;
}

function ValuePreview({ value }) {
    if (isEmpty(value)) {
        return <span className="text-[var(--atelier-text-muted)] italic">Empty</span>;
    }

    const display = displayReference(value);
    const content = typeof display === 'string'
        ? display
        : JSON.stringify(display, (_key, item) => displayReference(item), 2);

    return typeof display === 'string' ? (
        <p className="whitespace-pre-wrap break-words text-sm text-[var(--atelier-text)]">{content}</p>
    ) : (
        <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-[var(--atelier-canvas)]/70 p-2 text-xs text-[var(--atelier-text)]">
            {content}
        </pre>
    );
}

function warningText(warning) {
    if (typeof warning === 'string') return warning;
    if (!warning || typeof warning !== 'object') return String(warning);

    const detail = warning.reason || warning.message || warning.detail || warning.warning;
    const subject = warning.name || warning.label || warning.target;
    const kind = warning.kind ? humanize(warning.kind) : null;
    if (detail || subject || kind) {
        return [kind, subject, detail].filter(Boolean).join(': ');
    }
    return JSON.stringify(warning);
}

function isStaleConflict(error) {
    return error?.status === 409
        || error?.data?.field === 'world_revision'
        || error?.data?.details?.field === 'world_revision';
}

function errorText(error) {
    return error?.data?.error || error?.message || 'The request could not be completed.';
}

function addPrerequisites(selected, proposal, proposalByRef) {
    const next = new Set(selected);
    const visit = (ref, visited) => {
        if (visited.has(ref)) return;
        visited.add(ref);
        const required = proposalByRef.get(ref);
        if (!required) return;
        if (typeof required.ref === 'string') next.add(required.ref);
        for (const prerequisite of Array.isArray(required.requires) ? required.requires : []) {
            visit(prerequisite, visited);
        }
    };
    for (const prerequisite of Array.isArray(proposal.requires) ? proposal.requires : []) {
        visit(prerequisite, new Set());
    }
    if (typeof proposal.ref === 'string') next.add(proposal.ref);
    return next;
}

function removeDependents(selected, ref, proposals) {
    const next = new Set(selected);
    const removed = new Set([ref]);
    next.delete(ref);

    let changed = true;
    while (changed) {
        changed = false;
        for (const proposal of proposals) {
            if (!next.has(proposal.ref)) continue;
            const requirements = Array.isArray(proposal.requires) ? proposal.requires : [];
            if (requirements.some((required) => removed.has(required))) {
                next.delete(proposal.ref);
                removed.add(proposal.ref);
                changed = true;
            }
        }
    }
    return next;
}

export default function EnrichWorldModal({
    worldId,
    characters = [],
    catalog,
    initialCharacterId,
    onClose,
    onApplied,
}) {
    const canonCharacters = useMemo(() => characters.filter((character) => (
        character.has_card_evidence || character.id === initialCharacterId
    )), [characters, initialCharacterId]);
    const [characterId, setCharacterId] = useState(() => {
        if (canonCharacters.some((character) => character.id === initialCharacterId)) {
            return initialCharacterId;
        }
        return canonCharacters.length === 1 ? canonCharacters[0].id : '';
    });
    const [preview, setPreview] = useState(null);
    const [selectedRefs, setSelectedRefs] = useState(() => new Set());
    const [previewError, setPreviewError] = useState(null);
    const [applyError, setApplyError] = useState(null);
    const [previewPending, setPreviewPending] = useState(false);
    const [applyPending, setApplyPending] = useState(false);
    const [applied, setApplied] = useState(false);
    const previewLock = useRef(false);
    const applyLock = useRef(false);
    const previewMutation = usePreviewWorldAdditions();
    const applyMutation = useApplyWorldAdditions();

    const focusedCharacterId = canonCharacters.length === 1
        ? canonCharacters[0].id
        : canonCharacters.some((character) => character.id === characterId)
            ? characterId
            : '';
    const targets = useMemo(() => {
        const rows = new Map();
        for (const kind of ['character', 'location', 'persona', 'scenario']) {
            const members = kind === 'character' ? characters : catalog?.[`${kind}s`];
            for (const member of members || []) rows.set(`${kind}:${member.id}`, member);
        }
        return rows;
    }, [characters, catalog]);
    const proposals = useMemo(() => preview?.proposals || [], [preview]);
    const warnings = Array.isArray(preview?.warnings) ? preview.warnings : [];
    const proposalByRef = useMemo(
        () => new Map(proposals.filter((proposal) => typeof proposal.ref === 'string').map((proposal) => [proposal.ref, proposal])),
        [proposals],
    );
    const acceptedProposals = proposals.filter(
        (proposal) => typeof proposal.ref === 'string' && selectedRefs.has(proposal.ref),
    );
    const busy = previewPending || applyPending;
    const needsSourceSelection = canonCharacters.length > 1 && !focusedCharacterId;
    const canPreview = Boolean(worldId) && !needsSourceSelection && !busy;
    const staleConflict = applyError && isStaleConflict(applyError);

    const resetReview = () => {
        setPreview(null);
        setSelectedRefs(new Set());
        setPreviewError(null);
        setApplyError(null);
        setApplied(false);
    };

    const handlePreview = async () => {
        if (!canPreview || previewLock.current || applyLock.current) return;
        previewLock.current = true;
        setPreviewPending(true);
        resetReview();
        try {
            const result = await previewMutation.mutateAsync({
                worldId,
                ...(focusedCharacterId ? { characterId: focusedCharacterId } : {}),
            });
            const nextProposals = Array.isArray(result?.proposals) ? result.proposals : [];
            setPreview(result || {});
            setSelectedRefs(new Set(
                nextProposals
                    .filter((proposal) => typeof proposal.ref === 'string')
                    .map((proposal) => proposal.ref),
            ));
        } catch (error) {
            setPreviewError(error);
        } finally {
            previewLock.current = false;
            setPreviewPending(false);
        }
    };

    const handleSelection = (proposal) => {
        setSelectedRefs((current) => {
            if (current.has(proposal.ref)) {
                return removeDependents(current, proposal.ref, proposals);
            }
            return addPrerequisites(current, proposal, proposalByRef);
        });
        setApplyError(null);
    };

    const handleApply = async () => {
        if (
            !preview
            || acceptedProposals.length === 0
            || busy
            || applied
            || staleConflict
            || applyLock.current
            || previewLock.current
        ) return;

        applyLock.current = true;
        setApplyPending(true);
        setApplyError(null);
        let result;
        try {
            result = await applyMutation.mutateAsync({
                worldId,
                baseRevision: preview.base_revision,
                reviewId: preview.review_id,
                proposals: acceptedProposals,
            });
        } catch (error) {
            setApplyError(error);
        } finally {
            applyLock.current = false;
            setApplyPending(false);
        }

        if (result !== undefined) {
            setApplied(true);
            onApplied?.(result);
        }
    };

    const handleClose = () => {
        if (!applyLock.current) onClose?.();
    };

    const handleCharacterChange = (event) => {
        if (busy) return;
        setCharacterId(event.target.value);
        resetReview();
    };

    const renderWarnings = warnings.length > 0 && (
        <section
            aria-label="Skipped additions and warnings"
            className="rounded-xl border border-amber-400/25 bg-amber-400/5 p-4"
        >
            <h3 className="text-sm font-semibold text-amber-200">Skipped during preview</h3>
            <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-[var(--atelier-text-secondary)]">
                {warnings.map((warning, index) => (
                    <li key={warning?.ref || warning?.id || index}>{warningText(warning)}</li>
                ))}
            </ul>
        </section>
    );

    return (
        <Dialog open onOpenChange={(open) => { if (!open) handleClose(); }}>
            <DialogContent
                title="Enrich world"
                description="Preview possible additions, then choose exactly what to add to this world."
                maxWidth="max-w-4xl"
                hideClose
                className="border border-[var(--atelier-border)]"
            >
                <div className="space-y-5">
                    <div className="rounded-xl border border-[var(--atelier-border)] bg-[color-mix(in_oklch,var(--atelier-elevated)_55%,transparent)] p-4">
                        <div className="flex items-start gap-3">
                            <Sparkles size={18} className="mt-0.5 shrink-0 text-[var(--atelier-accent)]" aria-hidden="true" />
                            <div className="min-w-0 flex-1 space-y-3">
                                <div>
                                    <p className="text-sm font-medium text-[var(--atelier-text)]">
                                        Apply additions to new lives. Existing Chronicles stay unchanged until you choose Introduce here in Director.
                                    </p>
                                    <p className="mt-1 text-xs leading-relaxed text-[var(--atelier-text-secondary)]">
                                        Preview runs one analysis through your configured AI provider. Provider charges may apply; no additions are saved by previewing.
                                    </p>
                                </div>

                                {canonCharacters.length > 1 ? (
                                    <div className="space-y-1.5">
                                        <label
                                            htmlFor="enrich-world-source-character"
                                            className="block text-xs font-medium text-[var(--atelier-text-secondary)]"
                                        >
                                            Focused card
                                        </label>
                                        <select
                                            id="enrich-world-source-character"
                                            value={focusedCharacterId}
                                            onChange={handleCharacterChange}
                                            disabled={busy}
                                            className="w-full max-w-md rounded-lg border border-[var(--atelier-border-strong)] bg-[var(--atelier-canvas)] px-3 py-2 text-sm text-[var(--atelier-text)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--atelier-accent)] disabled:opacity-60"
                                        >
                                            <option value="">Choose a card to focus the preview</option>
                                            {canonCharacters.map((character) => (
                                                <option key={character.id} value={character.id}>
                                                    {character.name || 'Unnamed character'}
                                                </option>
                                            ))}
                                        </select>
                                        {needsSourceSelection && (
                                            <p className="text-xs text-amber-200" role="status">
                                                Choose which card should guide this preview.
                                            </p>
                                        )}
                                    </div>
                                ) : canonCharacters.length === 1 ? (
                                    <p className="text-xs text-[var(--atelier-text-secondary)]">
                                        Focused card: <span className="font-medium text-[var(--atelier-text)]">{canonCharacters[0].name || 'Unnamed character'}</span>
                                    </p>
                                ) : (
                                    <p className="text-xs text-[var(--atelier-text-secondary)]">
                                        No focused character card is available. The preview will use the world description and its existing members.
                                    </p>
                                )}

                                <Button
                                    variant="secondary"
                                    size="sm"
                                    onClick={handlePreview}
                                    disabled={!canPreview}
                                >
                                    {previewPending ? <Loader2 size={14} className="animate-spin" aria-hidden="true" /> : <Sparkles size={14} aria-hidden="true" />}
                                    {previewPending ? 'Previewing…' : preview ? 'Refresh preview' : 'Preview additions'}
                                </Button>
                            </div>
                        </div>
                    </div>

                    {previewError && (
                        <QueryErrorState
                            noun="world additions preview"
                            error={previewError}
                            onRetry={handlePreview}
                            className="!p-4"
                        />
                    )}

                    {preview && (
                        <div className="space-y-4" aria-live="polite">
                            {proposals.length === 0 ? (
                                <div className="rounded-xl border border-[var(--atelier-border)] bg-[var(--atelier-elevated)]/35 p-5 text-center">
                                    <p className="text-sm font-semibold text-[var(--atelier-text)]">No gaps found</p>
                                    <p className="mt-1 text-xs text-[var(--atelier-text-secondary)]">
                                        No additions were proposed. Your world remains unchanged.
                                    </p>
                                </div>
                            ) : (
                                <section aria-label="Proposed additions" className="space-y-3">
                                    <div className="flex flex-wrap items-baseline justify-between gap-2">
                                        <h3 className="text-sm font-semibold text-[var(--atelier-text)]">Review additions</h3>
                                        <p className="text-xs text-[var(--atelier-text-secondary)]">
                                            {acceptedProposals.length} of {proposals.length} selected
                                        </p>
                                    </div>
                                    <p className="text-xs text-[var(--atelier-text-secondary)]">
                                        Required additions are selected together. Removing a prerequisite also removes anything that depends on it.
                                    </p>
                                    <div className="space-y-3">
                                        {proposals.map((proposal, index) => {
                                            const title = proposalTitle(proposal, targets);
                                            const requires = Array.isArray(proposal.requires) ? proposal.requires : [];
                                            const requiredLabels = requires.map((ref) => {
                                                const required = proposalByRef.get(ref);
                                                return required ? proposalTitle(required, targets) : 'another required addition';
                                            });
                                            const currentTarget = targets.get(`${proposal.kind}:${proposal.id}`);
                                            const before = proposal.op === 'fill'
                                                ? Object.prototype.hasOwnProperty.call(proposal, 'before')
                                                    ? proposal.before
                                                    : fieldValue(currentTarget, proposal.field)
                                                : 'Not in this world';
                                            const checked = selectedRefs.has(proposal.ref);
                                            const selectable = typeof proposal.ref === 'string';

                                            return (
                                                <article
                                                    key={proposal.ref || `${proposal.kind}-${index}`}
                                                    className="rounded-xl border border-[var(--atelier-border)] bg-[var(--atelier-elevated)]/35 p-4"
                                                >
                                                    <div className="flex items-start gap-3">
                                                        <input
                                                            type="checkbox"
                                                            checked={checked}
                                                            disabled={!selectable || busy || applied}
                                                            onChange={() => handleSelection(proposal)}
                                                            aria-label={`Select ${title}`}
                                                            className="mt-1 h-4 w-4 shrink-0 accent-[var(--atelier-accent-solid)]"
                                                        />
                                                        <div className="min-w-0 flex-1 space-y-3">
                                                            <div className="flex flex-wrap items-center gap-2">
                                                                <h4 className="text-sm font-semibold text-[var(--atelier-text)]">{title}</h4>
                                                                <span className="rounded-full border border-[var(--atelier-border)] px-2 py-0.5 text-[10px] uppercase tracking-wide text-[var(--atelier-text-secondary)]">
                                                                    {proposal.op === 'fill' ? 'Fill a gap' : 'New addition'}
                                                                </span>
                                                            </div>
                                                            {proposal.reason && (
                                                                <p className="text-xs leading-relaxed text-[var(--atelier-text-secondary)]">{proposal.reason}</p>
                                                            )}
                                                            {requiredLabels.length > 0 && (
                                                                <p className="text-xs text-[var(--atelier-text-secondary)]">
                                                                    Requires: {requiredLabels.join(', ')}
                                                                </p>
                                                            )}
                                                            <div className="grid gap-3 md:grid-cols-2">
                                                                <div className="min-w-0 rounded-lg border border-[color-mix(in_oklch,var(--atelier-border)_70%,transparent)] p-3">
                                                                    <p className="mb-2 text-[10px] font-semibold uppercase tracking-wider text-[var(--atelier-text-muted)]">Before</p>
                                                                    <ValuePreview value={before} />
                                                                </div>
                                                                <div className="min-w-0 rounded-lg border border-[color-mix(in_oklch,var(--atelier-accent)_25%,transparent)] bg-[color-mix(in_oklch,var(--atelier-accent-soft)_20%,transparent)] p-3">
                                                                    <p className="mb-2 text-[10px] font-semibold uppercase tracking-wider text-[var(--atelier-accent)]">After</p>
                                                                    <ValuePreview value={proposal.value} />
                                                                </div>
                                                            </div>
                                                        </div>
                                                    </div>
                                                </article>
                                            );
                                        })}
                                    </div>
                                </section>
                            )}

                            {renderWarnings}
                        </div>
                    )}

                    {staleConflict && (
                        <div role="alert" className="flex items-start gap-3 rounded-xl border border-amber-400/30 bg-amber-400/10 p-4">
                            <AlertTriangle size={18} className="mt-0.5 shrink-0 text-amber-300" aria-hidden="true" />
                            <div className="min-w-0 flex-1">
                                <h3 className="text-sm font-semibold text-amber-200">This preview is out of date</h3>
                                <p className="mt-1 text-xs leading-relaxed text-amber-100/80">
                                    {errorText(applyError)} Nothing from this review was applied. Refresh the preview to review the current world before trying again.
                                </p>
                                <Button
                                    variant="secondary"
                                    size="sm"
                                    className="mt-3"
                                    onClick={handlePreview}
                                    disabled={!canPreview}
                                >
                                    {previewPending ? <Loader2 size={14} className="animate-spin" aria-hidden="true" /> : <Sparkles size={14} aria-hidden="true" />}
                                    Refresh preview
                                </Button>
                            </div>
                        </div>
                    )}

                    {applyError && !staleConflict && (
                        <div role="alert" className="rounded-xl border border-[color-mix(in_oklch,var(--atelier-danger)_25%,transparent)] bg-[color-mix(in_oklch,var(--atelier-danger)_8%,transparent)] p-4 text-sm text-[var(--atelier-text)]">
                            <p className="font-medium">Could not apply the selected additions.</p>
                            <p className="mt-1 break-words text-xs text-[var(--atelier-text-secondary)]">{errorText(applyError)} Your review is unchanged; retry the same selection or refresh the preview.</p>
                        </div>
                    )}

                    <div className="flex flex-col-reverse gap-2 border-t border-[var(--atelier-border)] pt-4 sm:flex-row sm:items-center sm:justify-between">
                        <Button variant="ghost" onClick={handleClose} disabled={applyPending}>
                            Cancel
                        </Button>
                        <div className="flex flex-col-reverse gap-2 sm:flex-row sm:items-center">
                            {preview && proposals.length > 0 && (
                                <Button
                                    variant="secondary"
                                    onClick={handlePreview}
                                    disabled={!canPreview}
                                >
                                    Refresh preview
                                </Button>
                            )}
                            {preview && proposals.length > 0 ? (
                                <Button
                                    variant="primary"
                                    onClick={handleApply}
                                    disabled={acceptedProposals.length === 0 || busy || applied || Boolean(staleConflict)}
                                >
                                    {applyPending ? <Loader2 size={15} className="animate-spin" aria-hidden="true" /> : null}
                                    {applyPending ? 'Applying…' : applied ? 'Applied' : `Apply selected (${acceptedProposals.length})`}
                                </Button>
                            ) : null}
                        </div>
                    </div>
                </div>
            </DialogContent>
        </Dialog>
    );
}
