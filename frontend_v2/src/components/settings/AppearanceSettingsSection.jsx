import { Check, Palette, Sparkles, PanelLeft } from 'lucide-react';
import clsx from 'clsx';
import { ATELIER_THEMES } from '../../utils/viewTransition';
import { Switch } from '../ui/Switch';

export default function AppearanceSettingsSection({ settings, onUpdate }) {
    const activeTheme = settings?.theme || 'obsidian';
    const ambientWorldTint = settings?.ambientWorldTint ?? true;
    const railExpanded = settings?.railExpanded ?? false;

    return (
        <div className="space-y-4 pb-6 border-b border-[var(--atelier-border)]">
            <div className="flex items-center gap-2">
                <Palette size={16} className="text-[var(--atelier-accent)]" />
                <div>
                    <h3 className="text-sm font-semibold text-[var(--atelier-text)]">Atelier Theme</h3>
                    <p className="text-xs text-[var(--atelier-text-muted)]">
                        Perceptual OKLCH color presets tuned for long reading and art sessions.
                    </p>
                </div>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2.5">
                {ATELIER_THEMES.map((theme) => {
                    const active = activeTheme === theme.id;
                    return (
                        <button
                            key={theme.id}
                            type="button"
                            onClick={() => onUpdate('theme', theme.id)}
                            aria-pressed={active}
                            style={{
                                background: theme.previewBg,
                                color: theme.previewText,
                            }}
                            className={clsx(
                                'no-touch-padding group relative flex flex-col items-start gap-2 rounded-2xl p-3 text-left border-2 transition-all cursor-pointer shadow-sm',
                                active
                                    ? 'border-[var(--atelier-accent)] ring-2 ring-[var(--atelier-accent-soft)]'
                                    : 'border-[var(--atelier-border-strong)] hover:border-[var(--atelier-accent)]'
                            )}
                        >
                            <div className="flex items-center justify-between w-full">
                                <span
                                    className="flex items-center gap-1.5 rounded-full px-2 py-1"
                                    style={{ background: theme.previewSurface }}
                                >
                                    <span
                                        className="h-2.5 w-2.5 rounded-full"
                                        style={{ background: theme.previewAccent }}
                                    />
                                    <span
                                        className="h-1.5 w-6 rounded-full opacity-50"
                                        style={{ background: theme.previewText }}
                                    />
                                </span>
                                {active && (
                                    <span
                                        className="inline-flex h-5 w-5 items-center justify-center rounded-full"
                                        style={{ background: theme.previewAccent, color: theme.previewBg }}
                                    >
                                        <Check size={12} />
                                    </span>
                                )}
                            </div>
                            <div>
                                <div className="text-xs font-semibold" style={{ color: theme.previewText }}>
                                    {theme.label}
                                </div>
                                <div className="text-2xs line-clamp-2 mt-0.5" style={{ color: theme.previewMuted }}>
                                    {theme.description}
                                </div>
                            </div>
                        </button>
                    );
                })}
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-1">
                <div className="flex items-center justify-between gap-3 rounded-xl bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] px-3.5 py-2.5">
                    <div className="min-w-0">
                        <div className="flex items-center gap-1.5 text-xs font-medium text-[var(--atelier-text)]">
                            <Sparkles size={13} className="text-[var(--atelier-accent)]" />
                            <span>Ambient World Cover Tinting</span>
                        </div>
                        <p className="text-2xs text-[var(--atelier-text-muted)] mt-0.5">
                            Subtly tint atmospheric glows from the active world&apos;s cover art
                        </p>
                    </div>
                    <Switch
                        checked={ambientWorldTint}
                        onCheckedChange={(val) => onUpdate('ambientWorldTint', val)}
                        ariaLabel="Ambient World Cover Tinting"
                    />
                </div>

                <div className="flex items-center justify-between gap-3 rounded-xl bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] px-3.5 py-2.5">
                    <div className="min-w-0">
                        <div className="flex items-center gap-1.5 text-xs font-medium text-[var(--atelier-text)]">
                            <PanelLeft size={13} className="text-[var(--atelier-accent)]" />
                            <span>Expand Desktop Rail by Default</span>
                        </div>
                        <p className="text-2xs text-[var(--atelier-text-muted)] mt-0.5">
                            Show navigation labels instead of the slim 64px icon rail (hotkey: [)
                        </p>
                    </div>
                    <Switch
                        checked={railExpanded}
                        onCheckedChange={(val) => {
                            onUpdate('railExpanded', val);
                            try {
                                localStorage.setItem('tnh_sidebar_collapsed', String(!val));
                            } catch {
                                /* ignore */
                            }
                        }}
                        ariaLabel="Expand Desktop Rail by Default"
                    />
                </div>
            </div>
        </div>
    );
}
