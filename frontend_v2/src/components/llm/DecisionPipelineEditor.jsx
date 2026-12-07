import { useMemo } from 'react';
import { ArrowDown, ArrowUp, Loader2, Plus, Save, Trash2 } from 'lucide-react';
import ModelPicker from './ModelPicker';
import { useLLMProviderModels } from '../../hooks/useLLMProviderStatus';

const STEP_KINDS = [
    { id: 'remote_laya', label: 'Remote agent Laya' },
    { id: 'modal_laya', label: 'Modal Laya (CPU)' },
    { id: 'beam_laya', label: 'Beam Laya (CPU)' },
    { id: 'local_laya', label: 'Local Laya (backend CPU)' },
    { id: 'generative_json', label: 'Generative JSON (LLM)' },
    { id: 'remote_decisions', label: 'Provider /v1/decisions' },
];

const SELECT_CLASS =
    'rounded-lg border border-gray-700 bg-gray-800/80 px-2 py-1.5 text-xs text-white outline-none focus:border-blue-500';

function StepRow({ step, index, total, providers, onChange, onMove, onRemove }) {
    const { data: providerModels = [] } = useLLMProviderModels(step.provider_id);
    const options = useMemo(
        () => (providerModels || []).map((m) => ({ id: m.id, label: m.name || m.id, ...m })),
        [providerModels],
    );
    const needsProvider = ['remote_laya', 'remote_decisions', 'generative_json'].includes(step.kind);

    return (
        <div className="grid gap-2 rounded-xl border border-white/10 bg-white/[0.02] p-2 md:grid-cols-[1.2fr_1fr_1.2fr_auto_auto]">
            <select
                aria-label={`Step ${index + 1} kind`}
                value={step.kind}
                onChange={(e) => onChange({ ...step, kind: e.target.value })}
                className={SELECT_CLASS}
            >
                {STEP_KINDS.map((k) => (
                    <option key={k.id} value={k.id}>{k.label}</option>
                ))}
            </select>

            {needsProvider ? (
                <select
                    aria-label={`Step ${index + 1} provider`}
                    value={step.provider_id || ''}
                    onChange={(e) => onChange({ ...step, provider_id: e.target.value || null })}
                    className={SELECT_CLASS}
                >
                    <option value="">Resolved provider</option>
                    {(providers || []).map((p) => (
                        <option key={p.id} value={p.id}>{p.id}</option>
                    ))}
                </select>
            ) : (
                <span className="text-3xs text-gray-500 self-center">local CPU</span>
            )}

            <ModelPicker
                idBase={`decision-step-${index}`}
                ariaLabel={`Step ${index + 1} model`}
                value={step.model_id || ''}
                onChange={(value) => onChange({ ...step, model_id: value || null })}
                options={options}
                providerId={step.provider_id || ''}
                onProviderChange={(value) => onChange({ ...step, provider_id: value || null })}
                placeholder={step.target === 'decisions' ? 'Decisions role model' : 'Util role model'}
                caption=""
            />

            <div className="flex items-center gap-1">
                <input
                    type="number"
                    min="1"
                    max="60"
                    aria-label={`Step ${index + 1} timeout`}
                    value={step.timeout_seconds ?? 15}
                    onChange={(e) => onChange({ ...step, timeout_seconds: Number(e.target.value) || 15 })}
                    className="w-14 rounded-lg border border-gray-700 bg-gray-800/80 px-2 py-1.5 text-xs text-white"
                />
                <label className="flex items-center gap-1 text-3xs text-gray-400">
                    <input
                        type="checkbox"
                        checked={step.enabled !== false}
                        onChange={(e) => onChange({ ...step, enabled: e.target.checked })}
                    />
                    on
                </label>
            </div>

            <div className="flex items-center gap-1">
                <button type="button" aria-label={`Move step ${index + 1} up`} disabled={index === 0} onClick={() => onMove(index, -1)} className="rounded p-1 text-gray-400 hover:text-white disabled:opacity-30">
                    <ArrowUp size={13} />
                </button>
                <button type="button" aria-label={`Move step ${index + 1} down`} disabled={index === total - 1} onClick={() => onMove(index, 1)} className="rounded p-1 text-gray-400 hover:text-white disabled:opacity-30">
                    <ArrowDown size={13} />
                </button>
                <button type="button" aria-label={`Remove step ${index + 1}`} onClick={() => onRemove(index)} className="rounded p-1 text-gray-400 hover:text-red-400">
                    <Trash2 size={13} />
                </button>
            </div>
        </div>
    );
}

export default function DecisionPipelineEditor({
    value,
    onChange,
    onSave,
    isSaving = false,
    disabled = false,
    providers = [],
}) {
    const steps = value?.steps || [];
    const updateStep = (index, next) => {
        const nextSteps = steps.map((s, i) => (i === index ? next : s));
        onChange({ ...value, steps: nextSteps });
    };
    const move = (index, delta) => {
        const target = index + delta;
        if (target < 0 || target >= steps.length) return;
        const nextSteps = [...steps];
        [nextSteps[index], nextSteps[target]] = [nextSteps[target], nextSteps[index]];
        onChange({ ...value, steps: nextSteps });
    };
    const remove = (index) => onChange({ ...value, steps: steps.filter((_, i) => i !== index) });
    const add = () =>
        onChange({
            ...value,
            steps: [
                ...steps,
                {
                    kind: 'remote_laya',
                    provider_id: null,
                    model_id: null,
                    target: 'decisions',
                    path: '/v1/decisions',
                    enabled: true,
                    timeout_seconds: 15,
                },
            ],
        });

    return (
        <div className="space-y-2">
            <div className="flex items-center justify-between">
                <span className="text-3xs font-semibold uppercase tracking-wider text-gray-400">
                    Director cascade
                </span>
                <button type="button" onClick={add} className="flex items-center gap-1 text-3xs text-blue-300 hover:text-blue-200">
                    <Plus size={12} /> Add step
                </button>
            </div>

            {steps.length === 0 ? (
                <p className="text-3xs text-gray-500">No steps: the Director uses the heuristic policy below.</p>
            ) : (
                steps.map((step, index) => (
                    <StepRow
                        key={`${step.kind}-${index}`}
                        step={step}
                        index={index}
                        total={steps.length}
                        providers={providers}
                        onChange={(next) => updateStep(index, next)}
                        onMove={move}
                        onRemove={remove}
                    />
                ))
            )}

            <div className="flex flex-wrap items-center gap-3">
                <label className="text-3xs text-gray-400">
                    On exhaustion
                    <select
                        aria-label="On exhaustion"
                        value={value?.on_exhausted || 'fail'}
                        onChange={(e) => onChange({ ...value, on_exhausted: e.target.value })}
                        className={`${SELECT_CLASS} ml-2`}
                    >
                        <option value="fail">Fail the turn</option>
                        <option value="heuristic">Use heuristic Director</option>
                    </select>
                </label>
                <label className="text-3xs text-gray-400">
                    Deadline (s)
                    <input
                        type="number"
                        min="5"
                        max="300"
                        aria-label="Deadline seconds"
                        value={value?.deadline_seconds ?? ''}
                        placeholder="none"
                        onChange={(e) => onChange({ ...value, deadline_seconds: e.target.value ? Number(e.target.value) : null })}
                        className="ml-2 w-20 rounded-lg border border-gray-700 bg-gray-800/80 px-2 py-1.5 text-xs text-white"
                    />
                </label>
                <button
                    type="button"
                    onClick={onSave}
                    disabled={isSaving || disabled}
                    className="ml-auto flex items-center gap-1.5 rounded-xl bg-blue-600 px-3 py-1.5 text-xs font-semibold text-white shadow-md shadow-blue-500/20 hover:bg-blue-500 disabled:opacity-50"
                >
                    {isSaving ? <Loader2 size={13} className="animate-spin" /> : <Save size={13} />}
                    Save pipeline
                </button>
            </div>
        </div>
    );
}
