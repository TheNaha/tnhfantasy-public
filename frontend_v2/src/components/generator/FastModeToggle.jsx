export default function FastModeToggle({ fastMode, setFastMode }) {
    return (
        <label
            className={`flex items-center gap-3 rounded-xl border px-4 py-3 cursor-pointer transition-colors ${fastMode ? 'border-amber-400/50 bg-amber-400/10' : 'border-white/10 bg-black/30 hover:border-white/20'}`}
        >
            <input
                type="checkbox"
                checked={Boolean(fastMode)}
                onChange={(event) => setFastMode(event.target.checked)}
                className="h-4 w-4 accent-amber-400"
            />
            <span className="flex-1">
                <span className="block text-sm font-bold text-white">Fast mode</span>
                <span className="block text-xs text-gray-400">
                    Use this provider's fast GPU tier for the next jobs.
                    Standard remains available by turning it off.
                </span>
            </span>
        </label>
    );
}
