import { useEffect, useRef } from 'react';
import { Command as Cmdk } from 'cmdk';
import { useNavigate } from 'react-router-dom';
import {
    Search, Command, Globe, Wand2, Images, Server, Cpu, Settings2,
    MessageSquare, BookOpen, Palette, Sparkles, Plus, BarChart3, Clock,
    HardDrive, FileText, ImagePlus, Paintbrush, Layers3, Activity
} from 'lucide-react';
import { useEscapeKey } from '../hooks/useEscapeKey';
import { EXPERT_TOOLS } from '../constants/navigation';
import useSettingsStore from '../store/settingsStore';
import { ATELIER_THEMES, withViewTransition } from '../utils/viewTransition';

const QUICK_ACTIONS = [
    { label: 'New Chronicle (Dialogue)', to: '/chat?new=1', icon: MessageSquare, keywords: 'play chat start session chronicle' },
    { label: 'New Chronicle (Prose)', to: '/chat?new=1&mode=write', icon: BookOpen, keywords: 'write story prose chapter chronicle' },
    { label: 'New Image Generation', to: '/generate', icon: Sparkles, keywords: 'create txt2img art' },
    { label: 'Architect a World', to: '/world-architect', icon: Plus, keywords: 'import sillytavern card create world' },
];

const PRIMARY_DESTINATIONS = [
    { label: 'Worlds & Roleplay Home', to: '/worlds', icon: Globe, keywords: 'home roleplay worlds' },
    { label: 'Create Workbench (Txt2Img)', to: '/generate', icon: Wand2, keywords: 'simple generate image studio' },
    { label: 'Gallery', to: '/gallery', icon: Images, keywords: 'outputs masonry feed collections' },
    { label: 'Img2Img Mode', to: '/img2img', icon: ImagePlus, keywords: 'image to image remix' },
    { label: 'Inpaint Mode', to: '/inpaint', icon: Paintbrush, keywords: 'mask edit canvas' },
    { label: 'Batch Generate', to: '/batch-generate', icon: Layers3, keywords: 'bulk grid prompts' },
    { label: 'Advanced Workflow', to: '/advanced', icon: Cpu, keywords: 'comfyui nodes graph' },
    { label: 'Prompt Library', to: '/prompts', icon: FileText, keywords: 'saved styles tags' },
    { label: 'Chronicles (Play & Write)', to: '/chat', icon: MessageSquare, keywords: 'roleplay chat story chronicle prose' },
];

const SYSTEM_DESTINATIONS = [
    { label: 'Providers & Compute', to: '/providers', icon: Server, keywords: 'modal beam workers gpu' },
    { label: 'Provider Cost Dashboard', to: '/providers/cost', icon: BarChart3, keywords: 'billing spend' },
    { label: 'Installed Models', to: '/models/installed', icon: HardDrive, keywords: 'checkpoints loras vae' },
    { label: 'Discover Models', to: '/models/discover', icon: Globe, keywords: 'civitai huggingface download' },
    { label: 'Activity Feed', to: '/activity', icon: Activity, keywords: 'timeline events' },
    { label: 'Background Tasks', to: '/tasks', icon: Clock, keywords: 'queue jobs' },
    { label: 'Statistics', to: '/statistics', icon: BarChart3, keywords: 'analytics charts' },
    { label: 'Settings', to: '/settings', icon: Settings2, keywords: 'preferences config' },
];

export default function GlobalCommandPalette({ onClose }) {
    const navigate = useNavigate();
    const inputRef = useRef(null);
    const updateSetting = useSettingsStore((s) => s.updateSetting);
    const currentTheme = useSettingsStore((s) => s.settings.ui?.theme || 'obsidian');

    useEscapeKey(onClose);

    useEffect(() => {
        inputRef.current?.focus();
    }, []);

    const go = (to) => {
        onClose();
        withViewTransition(() => navigate(to));
    };

    const pickTheme = (themeId) => {
        updateSetting('ui', 'theme', themeId);
        onClose();
    };

    const itemClass =
        'flex items-center gap-3 px-3 py-2.5 rounded-xl text-sm text-[var(--atelier-text-secondary)] cursor-pointer select-none transition-colors ' +
        'data-[selected=true]:bg-[var(--atelier-accent-soft)] data-[selected=true]:text-[var(--atelier-text)]';

    const groupHeadingClass =
        '[&_[cmdk-group-heading]]:px-3 [&_[cmdk-group-heading]]:py-1.5 [&_[cmdk-group-heading]]:text-2xs ' +
        '[&_[cmdk-group-heading]]:font-semibold [&_[cmdk-group-heading]]:uppercase [&_[cmdk-group-heading]]:tracking-[0.14em] ' +
        '[&_[cmdk-group-heading]]:text-[var(--atelier-text-muted)]';

    return (
        <div
            className="fixed inset-0 z-[85] flex items-start justify-center p-4 pt-[12vh] bg-black/70 backdrop-blur-sm"
            onMouseDown={(e) => {
                if (e.target === e.currentTarget) onClose();
            }}
        >
            <Cmdk
                label="Command palette"
                className="atelier-glass-strong atelier-popover-motion w-full max-w-xl rounded-2xl shadow-2xl overflow-hidden"
            >
                <div className="flex items-center gap-3 px-4 py-3.5 border-b border-[var(--atelier-border)]">
                    <Search size={17} className="text-[var(--atelier-text-muted)] shrink-0" />
                    <Cmdk.Input
                        ref={inputRef}
                        placeholder="Jump to a page or action, world, or theme…"
                        aria-label="Command palette search"
                        className="flex-1 bg-transparent text-sm text-[var(--atelier-text)] placeholder:text-[var(--atelier-text-muted)] outline-none"
                    />
                    <span className="inline-flex items-center gap-1 text-2xs font-semibold uppercase tracking-wider text-[var(--atelier-text-muted)] bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] rounded-md px-1.5 py-0.5">
                        <Command size={10} />K
                    </span>
                </div>

                <Cmdk.List className="max-h-[55vh] overflow-y-auto custom-scrollbar p-2 space-y-2">
                    <Cmdk.Empty className="py-10 text-center text-sm text-[var(--atelier-text-muted)]">
                        No matching pages or actions.
                    </Cmdk.Empty>

                    <Cmdk.Group heading="Quick Actions" className={groupHeadingClass}>
                        {QUICK_ACTIONS.map(({ label, to, icon: Icon, keywords }) => (
                            <Cmdk.Item
                                key={`action:${label}`}
                                value={`${label} ${keywords}`}
                                onSelect={() => go(to)}
                                className={itemClass}
                            >
                                <Icon size={15} className="text-[var(--atelier-accent)] shrink-0" />
                                <span className="flex-1 font-medium truncate">{label}</span>
                                <span className="text-2xs text-[var(--atelier-text-muted)]">action</span>
                            </Cmdk.Item>
                        ))}
                    </Cmdk.Group>

                    <Cmdk.Group heading="Studio & Worlds" className={groupHeadingClass}>
                        {PRIMARY_DESTINATIONS.map(({ label, to, icon: Icon, keywords }) => (
                            <Cmdk.Item
                                key={`nav:${label}`}
                                value={`${label} ${keywords}`}
                                onSelect={() => go(to)}
                                className={itemClass}
                            >
                                <Icon size={15} className="text-[var(--atelier-text-muted)] shrink-0" />
                                <span className="flex-1 truncate">{label}</span>
                                <span className="text-2xs font-mono text-[var(--atelier-text-muted)]">{to}</span>
                            </Cmdk.Item>
                        ))}
                    </Cmdk.Group>

                    <Cmdk.Group heading="World & Roleplay Tools" className={groupHeadingClass}>
                        {EXPERT_TOOLS.map(({ label, to, icon: Icon, description }) => (
                            <Cmdk.Item
                                key={`tool:${label}`}
                                value={`${label} ${description || ''}`}
                                onSelect={() => go(to)}
                                className={itemClass}
                            >
                                <Icon size={15} className="text-[var(--atelier-text-muted)] shrink-0" />
                                <span className="flex-1 truncate">{label}</span>
                                <span className="text-2xs font-mono text-[var(--atelier-text-muted)]">{to}</span>
                            </Cmdk.Item>
                        ))}
                    </Cmdk.Group>

                    <Cmdk.Group heading="System" className={groupHeadingClass}>
                        {SYSTEM_DESTINATIONS.map(({ label, to, icon: Icon, keywords }) => (
                            <Cmdk.Item
                                key={`sys:${label}`}
                                value={`${label} ${keywords}`}
                                onSelect={() => go(to)}
                                className={itemClass}
                            >
                                <Icon size={15} className="text-[var(--atelier-text-muted)] shrink-0" />
                                <span className="flex-1 truncate">{label}</span>
                                <span className="text-2xs font-mono text-[var(--atelier-text-muted)]">{to}</span>
                            </Cmdk.Item>
                        ))}
                    </Cmdk.Group>

                    <Cmdk.Group heading="Switch Theme" className={groupHeadingClass}>
                        {ATELIER_THEMES.map((t) => (
                            <Cmdk.Item
                                key={`theme:${t.id}`}
                                value={`Theme ${t.label} ${t.description}`}
                                onSelect={() => pickTheme(t.id)}
                                className={itemClass}
                            >
                                <Palette size={15} className="text-[var(--atelier-accent)] shrink-0" />
                                <span className="flex-1 truncate">{t.label}</span>
                                {currentTheme === t.id && (
                                    <span className="text-2xs font-medium text-[var(--atelier-accent)]">active</span>
                                )}
                            </Cmdk.Item>
                        ))}
                    </Cmdk.Group>
                </Cmdk.List>

                <div className="flex items-center gap-4 px-4 py-2.5 border-t border-[var(--atelier-border)] text-2xs text-[var(--atelier-text-muted)]">
                    <span><kbd className="kbd">↑</kbd> <kbd className="kbd">↓</kbd> navigate</span>
                    <span><kbd className="kbd">Enter</kbd> open</span>
                    <span><kbd className="kbd">Esc</kbd> close</span>
                </div>
            </Cmdk>
        </div>
    );
}
