import React, { useEffect, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import toast from 'react-hot-toast';
import { useChat } from '../hooks/useChats';
import { useStory } from '../hooks/useStories';
import { useWorldVaultStore } from '../store/worldVaultStore';

/**
 * RouteQueryGuard - renders children while a detail query is healthy.
 *
 * A 404 means the entity is gone, so it toasts and redirects to the
 * collection's fallback path (as before). Any OTHER failure — a 500, a 503, a
 * dropped connection — is transient and must not throw the user off the page:
 * the guard used to treat `query.isError` as "not found", so one server hiccup
 * unmounted the composer, discarded an unsent draft and told the user their
 * chat had been deleted. Those render an inline retry instead.
 */
function RouteQueryGuard({
    query,
    fallbackPath,
    notFoundMessage,
    loadErrorMessage,
    resetKey,
    children = null,
}) {
    const navigate = useNavigate();
    const notifiedRef = useRef(false);

    const isMissing = query.error?.status === 404;

    useEffect(() => {
        notifiedRef.current = false;
    }, [resetKey]);

    useEffect(() => {
        if (!query.isError || notifiedRef.current) return;
        notifiedRef.current = true;
        if (isMissing) {
            toast.error(notFoundMessage);
            if (fallbackPath === '/chat') {
                useWorldVaultStore.getState().setActiveChat(null);
            }
            navigate(fallbackPath, { replace: true });
        } else {
            toast.error(loadErrorMessage);
        }
    }, [query.isError, isMissing, navigate, fallbackPath, notFoundMessage, loadErrorMessage]);

    if (query.isError) {
        if (isMissing) return null;
        return (
            <div className="flex h-full min-h-[40vh] flex-col items-center justify-center gap-3 p-6 text-center">
                <p className="text-sm text-gray-300">{loadErrorMessage}</p>
                <button
                    type="button"
                    onClick={() => {
                        // Let the next attempt report again if it also fails.
                        notifiedRef.current = false;
                        void query.refetch();
                    }}
                    className="px-4 py-2 rounded-xl border border-white/10 bg-white/5 hover:bg-white/10 text-gray-200 transition-colors text-xs"
                >
                    Retry
                </button>
            </div>
        );
    }
    return children;
}

export function ChatRouteGuard({ chatId, children = null }) {
    const query = useChat(chatId);
    return (
        <RouteQueryGuard
            query={query}
            resetKey={chatId}
            fallbackPath="/chat"
            notFoundMessage="Chat not found or no longer available"
            loadErrorMessage="Could not load this chat. The server may be temporarily unavailable."
        >
            {children}
        </RouteQueryGuard>
    );
}

export function StoryRouteGuard({ storyId, children = null }) {
    const query = useStory(storyId);
    return (
        <RouteQueryGuard
            query={query}
            resetKey={storyId}
            fallbackPath="/story"
            notFoundMessage="Story not found or no longer available"
            loadErrorMessage="Could not load this story. The server may be temporarily unavailable."
        >
            {children}
        </RouteQueryGuard>
    );
}

export default RouteQueryGuard;
