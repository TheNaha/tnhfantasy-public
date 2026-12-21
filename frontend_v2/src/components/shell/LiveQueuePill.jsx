import { useContext } from 'react';
import { QueryClientContext } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { Activity, Loader2, ArrowUpRight, CheckCircle2 } from 'lucide-react';
import clsx from 'clsx';
import { useActiveJobs } from '../../hooks/useActiveJobs';
import { Popover, PopoverTrigger, PopoverContent } from '../ui/Popover';

function LiveQueuePillInner({ compact = false, side = 'right' }) {
    const { data: activeJobs = [] } = useActiveJobs();
    const count = activeJobs.length;
    const isActive = count > 0;

    return (
        <Popover>
            <PopoverTrigger asChild>
                <button
                    type="button"
                    aria-label={isActive ? `${count} active jobs` : 'Job queue idle'}
                    title={isActive ? `${count} active job${count === 1 ? '' : 's'} running` : 'Job queue idle'}
                    className={clsx(
                        'no-touch-padding relative inline-flex items-center justify-center rounded-xl transition-all duration-150 cursor-pointer',
                        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--atelier-accent)]',
                        compact ? 'h-9 w-9' : 'h-9 w-full gap-2.5 px-3 text-xs font-medium justify-start',
                        isActive
                            ? 'bg-[var(--atelier-accent-soft)] text-[var(--atelier-accent)] border border-[color-mix(in_oklch,var(--atelier-accent)_32%,transparent)]'
                            : 'text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_6%,transparent)] border border-transparent'
                    )}
                >
                    {isActive ? (
                        <Loader2 size={16} className="animate-spin shrink-0" aria-hidden="true" />
                    ) : (
                        <Activity size={16} className="shrink-0" aria-hidden="true" />
                    )}
                    {!compact && (
                        <span className="truncate">
                            {isActive ? `${count} active ${count === 1 ? 'job' : 'jobs'}` : 'Queue idle'}
                        </span>
                    )}
                    {isActive && compact && (
                        <span className="absolute -top-1 -right-1 flex h-4 min-w-4 items-center justify-center rounded-full bg-[var(--atelier-accent-solid)] px-1 text-2xs font-bold text-[var(--atelier-accent-text)] tabular-nums">
                            {count}
                        </span>
                    )}
                </button>
            </PopoverTrigger>
            <PopoverContent align="start" side={side} className="w-80 p-0 overflow-hidden">
                <div className="flex items-center justify-between px-3.5 py-2.5 border-b border-[var(--atelier-border)]">
                    <span className="text-xs font-semibold text-[var(--atelier-text)]">
                        Live Queue
                    </span>
                    <Link
                        to="/tasks"
                        className="no-touch-padding inline-flex items-center gap-1 text-2xs font-medium text-[var(--atelier-accent)] hover:underline"
                    >
                        All tasks
                        <ArrowUpRight size={12} />
                    </Link>
                </div>
                {count === 0 ? (
                    <div className="px-4 py-6 text-center space-y-1.5">
                        <CheckCircle2 size={18} className="mx-auto text-[var(--atelier-success)]" />
                        <p className="text-xs font-medium text-[var(--atelier-text)]">No active jobs</p>
                        <p className="text-2xs text-[var(--atelier-text-muted)]">
                            Image renders, LLM turns, and background tasks appear here live.
                        </p>
                    </div>
                ) : (
                    <div className="max-h-64 overflow-y-auto custom-scrollbar divide-y divide-[var(--atelier-border)]">
                        {activeJobs.slice(0, 8).map((job) => {
                            const pct = typeof job.progress === 'number'
                                ? Math.max(0, Math.min(100, Math.round(job.progress)))
                                : null;
                            const label =
                                job.job_type ||
                                job.type ||
                                job.metadata?.prompt?.slice(0, 42) ||
                                job.id?.slice(0, 10) ||
                                'Job';
                            return (
                                <div key={job.id} className="px-3.5 py-2.5 space-y-1.5">
                                    <div className="flex items-center justify-between gap-2 text-xs">
                                        <span className="font-medium text-[var(--atelier-text)] truncate">
                                            {label}
                                        </span>
                                        <span className="text-2xs font-mono text-[var(--atelier-text-muted)] tabular-nums shrink-0">
                                            {pct !== null ? `${pct}%` : (job.status || 'running')}
                                        </span>
                                    </div>
                                    <div className="h-1 w-full overflow-hidden rounded-full bg-[var(--atelier-sunken)]">
                                        <div
                                            className="h-full rounded-full bg-[var(--atelier-accent)] transition-all duration-300"
                                            style={{ width: `${pct ?? 35}%` }}
                                        />
                                    </div>
                                </div>
                            );
                        })}
                    </div>
                )}
            </PopoverContent>
        </Popover>
    );
}

export default function LiveQueuePill(props) {
    const queryClient = useContext(QueryClientContext);
    if (!queryClient) return null;
    return <LiveQueuePillInner {...props} />;
}
