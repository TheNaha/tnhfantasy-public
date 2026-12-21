import clsx from 'clsx';
import {
    GitBranch, Bot, Library, Shield, HelpCircle, Activity,
    Database, Server, Sliders, Play
} from 'lucide-react';

export default function LLMStudioTabs({ activeTab, onChange, agentCount = 0 }) {
    const tabs = [
        { id: 'workflow', label: 'Workflow', icon: GitBranch },
        { id: 'agents', label: `Agent Studio (${agentCount})`, icon: Bot },
        { id: 'library', label: 'Prompt Library', icon: Library },
        { id: 'gates', label: '16-Gate Studio', icon: Shield },
        { id: 'questions', label: 'Laya Questions', icon: HelpCircle },
        { id: 'traces', label: 'Decision Traces', icon: Activity },
        { id: 'embeddings', label: 'Embeddings & Reranker', icon: Database },
        { id: 'cluster', label: 'Model Cluster', icon: Server },
        { id: 'runtime', label: 'Inference & Runtime', icon: Sliders },
        { id: 'simulator', label: 'Workflow Simulator', icon: Play },
    ];

    return (
        <div
            aria-label="LLM Studio sections"
            className="flex flex-wrap items-center gap-1 p-1 rounded-2xl bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] min-w-0"
        >
            {tabs.map(({ id, label, icon: Icon }) => {
                const active = activeTab === id;
                return (
                    <button
                        key={id}
                        type="button"
                        aria-pressed={active}
                        onClick={() => onChange(id)}
                        className={clsx(
                            'no-touch-padding inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-medium transition-all shrink-0 cursor-pointer',
                            active
                                ? 'bg-[var(--atelier-elevated)] text-[var(--atelier-text)] border border-[var(--atelier-border-strong)] shadow-xs'
                                : 'text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_5%,transparent)] border border-transparent'
                        )}
                    >
                        <Icon
                            size={14}
                            className={active ? 'text-[var(--atelier-accent)]' : 'text-[var(--atelier-text-muted)]'}
                            aria-hidden="true"
                        />
                        <span>{label}</span>
                    </button>
                );
            })}
        </div>
    );
}
