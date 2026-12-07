import React from 'react';
import { Link } from 'react-router-dom';

const ROLE_LABELS = {
    rp: 'Roleplay (rp)',
    util: 'Utility (util)',
    decisions: 'Director (decisions)',
};

function directorModeLabel(modelId) {
    if (modelId === 'disabled') return 'Rules only (Director disabled)';
    if (modelId === 'same_as_util') return 'Util JSON fallback';
    return 'Laya cascade (remote → Modal/Beam → local CPU → util JSON)';
}

function capabilityChips(capability) {
    if (!capability) return 'unknown';
    const chips = [];
    if (capability.supports_vision === true) chips.push('vision');
    if (capability.supports_tools === true) chips.push('tools');
    if (capability.supports_json_schema === true) chips.push('JSON');
    return chips.length ? chips.join(' · ') : 'unknown';
}

function fallbackSummary(info) {
    const chain = info.resolved?.fallbacks || [];
    if (!chain.length) return 'none';
    return chain.map((f) => f.model_id).join(' → ');
}

function Stat({ label, value }) {
    return (
        <div className="rounded-xl bg-black/20 border border-white/5 px-3 py-2">
            <div className="text-3xs uppercase tracking-wider text-gray-500">{label}</div>
            <div className="text-xs font-mono text-gray-200 truncate" title={String(value ?? '—')}>
                {value ?? '—'}
            </div>
        </div>
    );
}

/**
 * Read-only answer to "what is actually running?".
 *
 * Every value here is owned and edited elsewhere: role targets in the cards
 * above, sampling in the Runtime tab, job timeouts in Settings → Backend.
 * Showing the effective copy in one place is what makes the split legible.
 */
export default function EffectiveRuntimePanel({ routing, runtimeDefaults }) {
    const roles = routing?.roles || {};
    const directorModel = roles.decisions?.resolved?.model_id;

    return (
        <div className="glass-panel p-5 rounded-2xl border border-white/10 space-y-4">
            <div>
                <h3 className="font-bold text-xs uppercase tracking-wider text-white">
                    Effective runtime
                </h3>
                <p className="text-3xs text-gray-400">
                    The values the backend will use after role targets and config defaults are resolved.
                </p>
            </div>

            <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                    <thead className="text-3xs uppercase tracking-wider text-gray-500">
                        <tr>
                            <th className="py-1.5 pr-3 font-semibold">Role</th>
                            <th className="py-1.5 pr-3 font-semibold">Resolved model</th>
                            <th className="py-1.5 pr-3 font-semibold">Provider</th>
                            <th className="py-1.5 pr-3 font-semibold">Context</th>
                            <th className="py-1.5 pr-3 font-semibold">Output</th>
                            <th className="py-1.5 pr-3 font-semibold">Caps</th>
                            <th className="py-1.5 font-semibold">Fallback chain</th>
                        </tr>
                    </thead>
                    <tbody className="text-gray-300">
                        {Object.keys(ROLE_LABELS).map((role) => {
                            const info = roles[role] || {};
                            const effective = info.effective || {};
                            return (
                                <tr key={role} className="border-t border-white/5">
                                    <td className="py-2 pr-3 font-semibold text-gray-200">{ROLE_LABELS[role]}</td>
                                    <td className="py-2 pr-3 font-mono">
                                        {info.resolved?.model_id || '—'}
                                        <span className="ml-1 text-3xs text-gray-500">
                                            {info.resolved?.source || ''}
                                        </span>
                                    </td>
                                    <td className="py-2 pr-3 font-mono text-gray-400">
                                        {info.resolved?.provider_id || 'Auto'}
                                    </td>
                                    <td className="py-2 pr-3 font-mono">
                                        {effective.context_budget
                                            ? `${effective.context_budget.toLocaleString()} tok`
                                            : info.context_budget
                                              ? `${info.context_budget.toLocaleString()} tok`
                                              : '—'}
                                        {effective.sources?.context && (
                                            <span className="ml-1 text-3xs text-gray-500">{effective.sources.context}</span>
                                        )}
                                    </td>
                                    <td className="py-2 pr-3 font-mono">
                                        {effective.max_output_tokens ?? '—'}
                                        {effective.sources?.output && (
                                            <span className="ml-1 text-3xs text-gray-500">{effective.sources.output}</span>
                                        )}
                                    </td>
                                    <td className="py-2 pr-3 text-gray-400">{capabilityChips(info.capability)}</td>
                                    <td className="py-2 font-mono text-gray-400">{fallbackSummary(info)}</td>
                                </tr>
                            );
                        })}
                    </tbody>
                </table>
            </div>

            <div className="text-3xs text-gray-400">
                Director mode: <span className="text-gray-200">{directorModeLabel(directorModel)}</span>
                {routing?.decision_pipeline && (
                    <span className="ml-2 text-gray-500">
                        {routing.decision_pipeline.steps?.length || 0} steps · on exhaustion:{' '}
                        {routing.decision_pipeline.on_exhausted || 'fail'}
                    </span>
                )}
            </div>

            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
                <Stat label="Global context fallback" value={runtimeDefaults?.max_context_tokens} />
                <Stat label="Global temperature" value={runtimeDefaults?.temperature} />
                <Stat label="Global top P" value={runtimeDefaults?.top_p} />
                <Stat label="Global max output" value={runtimeDefaults?.max_output_tokens} />
                <Stat label="RAG cutoff" value={runtimeDefaults?.rag_max_distance} />
                <Stat
                    label="Memory extraction"
                    value={runtimeDefaults?.memory_extraction_enabled === false ? 'Off' : 'On'}
                />
                <Stat label="LLM timeout" value={runtimeDefaults?.llm_timeout != null ? `${runtimeDefaults.llm_timeout}s` : '—'} />
                <Stat label="LLM retries" value={runtimeDefaults?.llm_max_retries} />
            </div>

            <div className="flex flex-wrap gap-x-4 gap-y-1 text-3xs">
        <Link to="/llm-studio?tab=runtime" className="text-blue-400 hover:underline">
                    Edit inference defaults
                </Link>
                <Link to="/settings" className="text-blue-400 hover:underline">
                    LLM job timeouts live in Settings → Backend
                </Link>
                <span className="text-gray-500">Context budget is the default; per-chat/story overrides win.</span>
            </div>
        </div>
    );
}
