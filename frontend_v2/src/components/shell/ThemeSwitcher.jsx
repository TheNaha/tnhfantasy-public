import { Palette, Check, Sparkles } from 'lucide-react';
import clsx from 'clsx';
import useSettingsStore from '../../store/settingsStore';
import { ATELIER_THEMES } from '../../utils/viewTransition';
import { Popover, PopoverTrigger, PopoverContent } from '../ui/Popover';
import { Switch } from '../ui/Switch';

export default function ThemeSwitcher({ compact = false, side = 'right' }) {
    const currentTheme = useSettingsStore((s) => s.settings.ui?.theme || 'obsidian');
    const ambientWorldTint = useSettingsStore((s) => s.settings.ui?.ambientWorldTint ?? true);
    const updateSetting = useSettingsStore((s) => s.updateSetting);

    return (
        <Popover>
            <PopoverTrigger asChild>
                <button
                    type="button"
                    aria-label="Switch theme"
                    title="Appearance & Themes"
                    className={clsx(
                        'no-touch-padding shrink-0 inline-flex items-center justify-center rounded-xl transition-colors cursor-pointer',
                        'text-[var(--atelier-text-muted)] hover:text-[var(--atelier-text)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_6%,transparent)]',
                        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--atelier-accent)]',
                        compact ? 'h-9 w-9 min-w-9 min-h-9' : 'h-9 gap-2.5 px-3 text-xs font-medium'
                    )}
                >
                    <Palette size={16} aria-hidden="true" className="shrink-0" />
                    {!compact && <span className="truncate">Theme</span>}
                </button>
            </PopoverTrigger>
            <PopoverContent align="start" side={side} className="w-64 p-2.5 space-y-2">
                <div className="px-1.5 py-0.5 text-2xs font-semibold uppercase tracking-[0.14em] text-[var(--atelier-text-muted)]">
                    Atelier Theme
                </div>
                <div className="space-y-1">
                    {ATELIER_THEMES.map((theme) => {
                        const active = currentTheme === theme.id;
                        return (
                            <button
                                key={theme.id}
                                type="button"
                                onClick={() => updateSetting('ui', 'theme', theme.id)}
                                className={clsx(
                                    'no-touch-padding w-full flex items-center gap-2.5 rounded-xl px-2.5 py-2 text-left transition-colors cursor-pointer',
                                    active
                                        ? 'bg-[var(--atelier-accent-soft)] text-[var(--atelier-text)]'
                                        : 'text-[var(--atelier-text-secondary)] hover:bg-[color-mix(in_oklch,var(--atelier-text)_6%,transparent)] hover:text-[var(--atelier-text)]'
                                )}
                            >
                                <span
                                    className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-[var(--atelier-border-strong)]"
                                    style={{ background: theme.previewBg }}
                                >
                                    <span
                                        className="h-2 w-2 rounded-full"
                                        style={{ background: theme.previewAccent }}
                                    />
                                </span>
                                <span className="min-w-0 flex-1">
                                    <span className="block text-xs font-medium truncate">{theme.label}</span>
                                </span>
                                {active && <Check size={14} className="text-[var(--atelier-accent)] shrink-0" />}
                            </button>
                        );
                    })}
                </div>
                <div className="pt-2 border-t border-[var(--atelier-border)] px-1.5 flex items-center justify-between gap-2">
                    <span className="inline-flex items-center gap-1.5 text-xs text-[var(--atelier-text-secondary)]">
                        <Sparkles size={13} className="text-[var(--atelier-accent)]" />
                        World ambient tint
                    </span>
                    <Switch
                        checked={ambientWorldTint}
                        onCheckedChange={(val) => updateSetting('ui', 'ambientWorldTint', val)}
                        ariaLabel="Toggle ambient world cover tinting"
                    />
                </div>
            </PopoverContent>
        </Popover>
    );
}
