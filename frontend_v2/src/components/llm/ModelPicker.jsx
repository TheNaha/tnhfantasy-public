import React, { useEffect, useId, useMemo, useState } from 'react';
import clsx from 'clsx';

/**
 * One model-id control for every picker in the app.
 *
 * The backend resolver accepts arbitrary ids for direct providers, so a
 * `<select>` over a server-provided list is always an incomplete answer.
 * This is a free-text combobox (native `<input list>`): the datalist is a
 * suggestion layer, never a gate.
 *
 * `onChange` commits on blur or Enter, not per keystroke. A per-chat model
 * field calls a PATCH mutation; firing that for every typed character would
 * be a request storm and would write transient ids.
 */
function capabilitySuffix(raw) {
    if (typeof raw !== 'object' || !raw) return '';
    const bits = [];
    if (raw.context_window) {
        bits.push(
            raw.context_window >= 1000
                ? `${Math.round(raw.context_window / 1000)}k ctx`
                : `${raw.context_window} ctx`,
        );
    }
    if (raw.supports_vision === true) bits.push('vision');
    if (raw.supports_tools === true) bits.push('tools');
    if (raw.supports_json_schema === true) bits.push('JSON');
    return bits.length ? ` · ${bits.join(' · ')}` : '';
}

function normalizeOptions(options) {
    const seen = new Set();
    const out = [];
    for (const raw of options || []) {
        if (!raw) continue;
        const id = typeof raw === 'string' ? raw : raw.id;
        if (!id || seen.has(id)) continue;
        seen.add(id);
        out.push(
            typeof raw === 'string'
                ? { id, label: id }
                : { ...raw, id, label: `${raw.label || raw.name || id}${capabilitySuffix(raw)}` },
        );
    }
    return out;
}

export default function ModelPicker({
    idBase = 'model-picker',
    value = '',
    onChange,
    options = [],
    extraOptions = [],
    providers = null,
    providerId = '',
    onProviderChange = null,
    onClear = null,
    clearLabel = 'Use registry default',
    placeholder = 'Custom model ID…',
    ariaLabel = 'Model ID',
    caption = null,
    disabled = false,
}) {
    const reactId = useId();
    const datalistId = `${idBase}-${reactId.replace(/[^a-zA-Z0-9_-]/g, '')}-models`;
    const [text, setText] = useState(value ?? '');

    useEffect(() => {
        setText(value ?? '');
    }, [value]);

    const merged = useMemo(
        () => normalizeOptions([...(options || []), ...(extraOptions || [])]),
        [options, extraOptions]
    );

    const commit = () => {
        const next = text ?? '';
        if (next !== (value ?? '')) onChange?.(next);
    };

    const handleClear = () => {
        setText('');
        if (onClear) onClear();
        else onChange?.('');
    };

    return (
        <div className="space-y-1.5">
            {providers && onProviderChange && (
                <select
                    aria-label="Provider"
                    value={providerId || ''}
                    onChange={(e) => onProviderChange(e.target.value)}
                    disabled={disabled}
                    className="w-full bg-black/40 border border-white/10 rounded-xl px-3 py-1.5 text-xs text-white focus:outline-none focus:border-blue-500 disabled:opacity-50"
                >
                    <option value="">Auto-detect (any healthy)</option>
                    {providers.map((p) => (
                        <option key={p.id} value={p.id}>
                            {p.label || p.id}
                        </option>
                    ))}
                </select>
            )}

            <input
                type="text"
                list={datalistId}
                aria-label={ariaLabel}
                value={text}
                onChange={(e) => setText(e.target.value)}
                onBlur={commit}
                onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                        e.preventDefault();
                        commit();
                    }
                }}
                disabled={disabled}
                placeholder={placeholder}
                className={clsx(
                    'w-full bg-black/40 border border-white/10 rounded-xl px-3 py-1.5 text-xs text-white',
                    'font-mono focus:outline-none focus:border-blue-500 disabled:opacity-50'
                )}
            />
            <datalist id={datalistId}>
                {merged.map((option) => (
                    <option key={option.id} value={option.id} disabled={option.disabled}>
                        {option.label}
                    </option>
                ))}
            </datalist>

            {onClear && (
                <button
                    type="button"
                    onClick={handleClear}
                    disabled={disabled}
                    className="text-3xs text-gray-500 hover:text-gray-300 underline underline-offset-2 disabled:opacity-50"
                >
                    {clearLabel}
                </button>
            )}

            {caption && <p className="text-3xs text-gray-500">{caption}</p>}
        </div>
    );
}
