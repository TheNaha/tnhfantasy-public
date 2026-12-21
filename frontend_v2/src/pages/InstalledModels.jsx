import { Link } from 'react-router-dom';
import { HardDrive, Globe } from 'lucide-react';
import { useConfirmation } from '../store/confirmationStore';
import { useSettings } from '../store/settingsStore';
import { InstalledTab } from '../components/model-manager';
import SystemHubNav from '../components/system/SystemHubNav';

export default function InstalledModels() {
    const settings = useSettings();
    const { confirm } = useConfirmation();

    return (
        <div className="relative w-full">
            <div className="max-w-7xl mx-auto space-y-5">
                <SystemHubNav />

                <div className="flex flex-wrap items-end justify-between gap-3 pb-4 border-b border-[var(--atelier-border)]">
                    <div>
                        <h1 className="font-display text-2xl sm:text-3xl font-semibold tracking-tight text-[var(--atelier-text)] flex items-center gap-2.5">
                            <HardDrive size={24} className="text-[var(--atelier-accent)]" />
                            Installed Models
                        </h1>
                        <p className="text-xs text-[var(--atelier-text-secondary)] mt-1">
                            Manage locally installed checkpoints, LoRAs, VAEs, and upscalers.
                        </p>
                    </div>
                    <Link
                        to="/models/discover"
                        className="no-touch-padding h-9 px-3.5 rounded-xl bg-[var(--atelier-surface)] border border-[var(--atelier-border)] hover:border-[var(--atelier-border-strong)] text-xs font-medium text-[var(--atelier-text-secondary)] hover:text-[var(--atelier-text)] inline-flex items-center gap-1.5 transition-colors"
                    >
                        <Globe size={14} className="text-[var(--atelier-accent)]" />
                        Discover Models
                    </Link>
                </div>

                <div className="atelier-surface rounded-2xl min-h-[600px] p-4 sm:p-6">
                    <InstalledTab
                        itemsPerPage={settings.models.itemsPerPage}
                        openConfirm={confirm}
                    />
                </div>
            </div>
        </div>
    );
}
