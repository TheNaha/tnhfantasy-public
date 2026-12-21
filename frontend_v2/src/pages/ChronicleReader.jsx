import { useParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { Loader2, BookOpen } from 'lucide-react';
import { chronicleApi } from '../api/chronicleApi';
import { ChronicleBookRenderer } from '../components/chronicle/ChronicleBookView';

export default function ChronicleReader() {
    const { token } = useParams();
    const { data: book, isLoading, isError } = useQuery({
        queryKey: ['public-chronicle', token],
        queryFn: ({ signal }) => chronicleApi.getPublicChronicle(token, { signal }),
        enabled: Boolean(token),
        retry: false,
    });

    if (isLoading) {
        return (
            <div className="min-h-screen flex items-center justify-center atelier-canvas">
                <Loader2 size={28} className="animate-spin text-[var(--atelier-accent)]" />
            </div>
        );
    }

    if (isError || !book) {
        return (
            <div className="min-h-screen flex flex-col items-center justify-center gap-3 p-6 text-center atelier-canvas">
                <BookOpen size={32} className="text-[var(--atelier-text-muted)]" />
                <h1 className="font-display text-2xl font-semibold text-[var(--atelier-text)]">
                    Chronicle Not Found
                </h1>
                <p className="text-sm text-[var(--atelier-text-secondary)] max-w-md">
                    This public reader link may have been unpublished or expired.
                </p>
            </div>
        );
    }

    return (
        <div className="h-[100dvh] flex flex-col">
            <ChronicleBookRenderer book={book} readOnly />
        </div>
    );
}
