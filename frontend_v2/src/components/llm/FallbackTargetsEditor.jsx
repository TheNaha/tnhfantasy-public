import { useMemo } from 'react';
import { Plus, Trash2 } from 'lucide-react';
import ModelPicker from './ModelPicker';
import { useLLMProviderModels } from '../../hooks/useLLMProviderStatus';

function FallbackRow({ row, index, providers, onChange, onRemove }) {
    const { data: providerModels = [] } = useLLMProviderModels(row.provider_id);
    const options = useMemo(
        () => (providerModels || []).map((m) => ({ id: m.id, label: m.name || m.id, ...m })),
        [providerModels],
    );
    return (
        <div className="grid gap-2 md:grid-cols-[1fr_1.4fr_auto]">
            <select
                aria-label={`Fallback ${index + 1} provider`}
                value={row.provider_id || ''}
                onChange={(e) => onChange({ ...row, provider_id: e.target.value || null })}
                className="rounded-lg border border-gray-700 bg-gray-800/80 px-2 py-1.5 text-xs text-white"
            >
                <option value="">Role provider</option>
                {(providers || []).map((p) => (
                    <option key={p.id} value={p.id}>{p.label || p.id}</option>
                ))}
            </select>
            <ModelPicker
                idBase={`fallback-${index}`}
                ariaLabel={`Fallback ${index + 1} model`}
                value={row.model_id || ''}
                onChange={(value) => onChange({ ...row, model_id: value })}
                options={options}
                providerId={row.provider_id || ''}
                onProviderChange={(value) => onChange({ ...row, provider_id: value || null })}
                placeholder="Fallback model ID…"
                caption=""
            />
            <button
                type="button"
                aria-label={`Remove fallback ${index + 1}`}
                onClick={onRemove}
                className="self-start rounded p-1 text-gray-400 hover:text-red-400"
            >
                <Trash2 size={14} />
            </button>
        </div>
    );
}

/** Ordered fallback targets (max 5) for a role or a chat/story pin. */
export default function FallbackTargetsEditor({ value = [], onChange, providers = [], disabled = false }) {
    const rows = Array.isArray(value) ? value : [];
    const update = (index, next) => onChange(rows.map((r, i) => (i === index ? next : r)));
    const remove = (index) => onChange(rows.filter((_, i) => i !== index));
    const add = () => onChange([...rows, { provider_id: null, model_id: '' }]);

    return (
        <div className="space-y-2">
            <div className="flex items-center justify-between">
                <span className="text-3xs font-semibold uppercase tracking-wider text-gray-400">
                    Fallback models
                </span>
                <button style={{ display: 'none' }} aria-hidden="true" />
                {rows.length < 5 && !disabled && (
                    <button
                        type="button"
                        onClick={add}
                        className="flex items-center gap-1 text-3xs text-blue-300 hover:text-blue-200"
                    >
                        <Plus size={12} /> Add fallback
                    </button>
                )}
            </div>
            {rows.length === 0 ? (
                <p className="text-3xs text-gray-500">None configured.</p>
            ) : (
                rows.map((row, index) => (
                    <FallbackRow
                        key={index}
                        row={row}
                        index={index}
                        providers={providers}
                        onChange={(next) => update(index, next)}
                        onRemove={() => remove(index)}
                    />
                ))
            )}
        </div>
    );
}
