import { useContext } from 'react';
import { QueryClientContext } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { Images, ArrowUpRight } from 'lucide-react';
import { useGallery } from '../../hooks/useGallery';
import { assetUrl, thumbUrl, assetPath } from '../../utils/assetUrl';
import { withViewTransition } from '../../utils/viewTransition';

function RecentCreateFilmstripInner() {
    const navigate = useNavigate();
    const { data } = useGallery({ sort: 'date_desc', search: '' });
    const recent = (data?.pages?.[0]?.items || []).slice(0, 8);
    if (recent.length === 0) return null;

    return (
        <section className="atelier-surface rounded-2xl p-3 space-y-2.5" aria-label="Recent creations">
            <div className="flex items-center justify-between gap-2">
                <span className="inline-flex items-center gap-1.5 text-2xs font-semibold uppercase tracking-[0.14em] text-[var(--atelier-text-muted)]">
                    <Images size={13} className="text-[var(--atelier-accent)]" />
                    Recent outputs
                </span>
                <button
                    type="button"
                    onClick={() => withViewTransition(() => navigate('/gallery'))}
                    className="no-touch-padding inline-flex items-center gap-1 text-2xs font-medium text-[var(--atelier-accent)] hover:underline cursor-pointer"
                >
                    Open gallery
                    <ArrowUpRight size={12} />
                </button>
            </div>
            <div className="flex items-center gap-2 overflow-x-auto no-scrollbar pb-0.5">
                {recent.map((item) => {
                    const p = assetPath(item);
                    const src = item.thumbnail_medium || thumbUrl(p) || assetUrl(p);
                    return (
                        <button
                            key={item.id || item.name}
                            type="button"
                            onClick={() => withViewTransition(() => navigate('/gallery'))}
                            title={item.name}
                            aria-label={`View ${item.name} in gallery`}
                            className="no-touch-padding group relative h-16 w-16 sm:h-20 sm:w-20 shrink-0 rounded-xl overflow-hidden bg-[var(--atelier-sunken)] border border-[var(--atelier-border)] hover:border-[var(--atelier-accent)] transition-all cursor-pointer"
                        >
                            <img
                                src={src}
                                alt={item.name}
                                loading="lazy"
                                className="h-full w-full object-cover transition-transform duration-300 group-hover:scale-105"
                            />
                        </button>
                    );
                })}
            </div>
        </section>
    );
}

export default function RecentCreateFilmstrip() {
    const queryClient = useContext(QueryClientContext);
    if (!queryClient) return null;
    return <RecentCreateFilmstripInner />;
}
