import { Zap } from 'lucide-react';

export default function FastModeToggle({ fastMode, setFastMode }) {
    const enabled = Boolean(fastMode);

    return (
        <label
            title="Use this provider's fast GPU tier for the next jobs. Turn off to use the standard tier."
            className={`group flex items-center justify-between gap-3 rounded-xl border px-3 py-2 cursor-pointer transition-colors ${
                enabled
                    ? 'border-amber-400/50 bg-amber-400/10'
                    : 'border-white/10 bg-black/30 hover:border-white/20'
            }`}
        >
            <span className="flex items-center gap-2 min-w-0">
                <Zap
                    size={14}
                    className={`shrink-0 transition-colors ${
                        enabled ? 'text-amber-400 fill-amber-400/30' : 'text-gray-400 group-hover:text-gray-300'
                    }`}
                    aria-hidden="true"
                />
                <span className="text-xs font-semibold text-white truncate">Fast mode</span>
                <span className="text-2xs text-gray-400 truncate">Fast GPU tier</span>
            </span>

            <span className="relative inline-flex h-5 w-9 shrink-0 items-center">
                <input
                    type="checkbox"
                    checked={enabled}
                    onChange={(event) => setFastMode(event.target.checked)}
                    className="peer sr-only"
                />
                <span
                    aria-hidden="true"
                    className={`h-5 w-9 rounded-full border transition-colors peer-focus-visible:ring-2 peer-focus-visible:ring-amber-400/70 ${
                        enabled
                            ? 'bg-amber-400/90 border-amber-300/60'
                            : 'bg-black/50 border-white/15'
                    }`}
                />
                <span
                    aria-hidden="true"
                    className={`pointer-events-none absolute left-0.5 h-4 w-4 rounded-full bg-white shadow-sm transition-transform duration-150 ${
                        enabled ? 'translate-x-4' : 'translate-x-0'
                    }`}
                />
            </span>
        </label>
    );
}
