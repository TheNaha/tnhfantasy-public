import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import toast from 'react-hot-toast';
import { api } from '../api';
import { buildQueryKey, QUERY_KEYS } from '../constants/queryKeys';
import { invalidateVaultAggregates } from './useWorldVaultResource';

const MESSAGES_ROOT_KEY = buildQueryKey(QUERY_KEYS.MESSAGES);
const MESSAGE_KEY_LENGTH = 9;

export const messageQueryKey = ({ chatId, limit = 100, offset = 0, branchId = null, search = null, tail = false, view = 'director' } = {}) =>
    buildQueryKey(QUERY_KEYS.MESSAGES, chatId, limit, offset, branchId ?? 'active', search ?? '', tail ? 'tail' : 'asc', view);

export const matchesMessageQueryScope = (queryKey, { chatId, branchId = null, view = 'director' } = {}) =>
    Array.isArray(queryKey)
    && queryKey.length === MESSAGE_KEY_LENGTH
    && queryKey[0] === MESSAGES_ROOT_KEY[0]
    && queryKey[1] === MESSAGES_ROOT_KEY[1]
    && queryKey[2] === chatId
    && queryKey[5] === (branchId ?? 'active')
    && queryKey[8] === view;

function cachedMessageQueries(queryClient, chatId) {
    return queryClient.getQueryCache().findAll({ queryKey: buildQueryKey(QUERY_KEYS.MESSAGES, chatId) });
}

function messageScopesFor(queryClient, chatId, messageId) {
    const scopes = new Map();
    for (const query of cachedMessageQueries(queryClient, chatId)) {
        const messages = query.state.data;
        if (!Array.isArray(messages) || !messages.some((message) => message?.id === messageId)) continue;
        const branchId = query.queryKey[5] === 'active' ? null : query.queryKey[5];
        const view = query.queryKey[8];
        if (view) scopes.set(`${branchId ?? ''}\u0000${view}`, { branchId, view });
    }
    return [...scopes.values()];
}

function mutationScopes(queryClient, variables, messageId) {
    const fromCache = messageId ? messageScopesFor(queryClient, variables.chatId, messageId) : [];
    return fromCache.length ? fromCache : [{ branchId: variables.branchId ?? null, view: variables.view ?? 'play' }];
}

function messageQueryPredicate(chatId, scopes) {
    return ({ queryKey }) => scopes.some((scope) => matchesMessageQueryScope(queryKey, { chatId, ...scope }));
}

function invalidateMessageScopes(queryClient, chatId, scopes) {
    if (scopes?.length) {
        queryClient.invalidateQueries({
            queryKey: buildQueryKey(QUERY_KEYS.MESSAGES, chatId),
            predicate: messageQueryPredicate(chatId, scopes),
        });
    }
}

function cancelMessageScopes(queryClient, chatId, scopes) {
    return scopes?.length
        ? queryClient.cancelQueries({
            queryKey: buildQueryKey(QUERY_KEYS.MESSAGES, chatId),
            predicate: messageQueryPredicate(chatId, scopes),
        })
        : Promise.resolve();
}

function invalidateForMessage(queryClient, variables, messageId) {
    invalidateMessageScopes(queryClient, variables.chatId, mutationScopes(queryClient, variables, messageId));
}

export const useMessages = (chatId, { limit = 100, offset = 0, branchId = null, search = null, tail = false, view = 'director' } = {}, options = {}) => {
    return useQuery({
        queryKey: messageQueryKey({ chatId, limit, offset, branchId, search, tail, view }),
        queryFn: ({ signal }) => {
            if (!chatId) return [];
            const params = { view };
            if (limit) params.limit = limit;
            if (offset) params.offset = offset;
            if (branchId) params.branch_id = branchId;
            if (search) params.q = search;
            if (tail) params.tail = true;
            return api.get(`/api/v2/chats/${chatId}/messages`, { params, signal });
        },
        enabled: !!chatId,
        ...options,
    });
};

export const useEditMessage = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ chatId, msgId, content }) =>
            api.patch(`/api/v2/chats/${chatId}/messages/${msgId}`, { content }),
        onMutate: async (variables) => {
            const { chatId, msgId, content } = variables;
            const scopes = mutationScopes(queryClient, variables, msgId);
            const queries = cachedMessageQueries(queryClient, chatId).filter((query) =>
                scopes.some((scope) => matchesMessageQueryScope(query.queryKey, { chatId, ...scope }))
                && Array.isArray(query.state.data)
                && query.state.data.some((message) => message?.id === msgId)
                && !query.queryKey[6]
            );
            await Promise.all(queries.map(({ queryKey }) => queryClient.cancelQueries({ queryKey, exact: true })));
            const previous = queries.map(({ queryKey }) => [queryKey, queryClient.getQueryData(queryKey)]);
            previous.forEach(([queryKey]) => queryClient.setQueryData(queryKey, (old) =>
                Array.isArray(old) ? old.map((message) => message?.id === msgId ? { ...message, content } : message) : old
            ));
            return { previous, scopes };
        },
        onError: (error, _vars, context) => {
            context?.previous?.forEach(([key, data]) => queryClient.setQueryData(key, data));
            toast.error(error?.message || 'Failed to edit message');
        },
        onSuccess: (_, variables, context) => {
            invalidateMessageScopes(queryClient, variables.chatId, context?.scopes || mutationScopes(queryClient, variables, variables.msgId));
            invalidateVaultAggregates(queryClient);
        }
    });
};

export const useDeleteMessage = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ chatId, msgId }) =>
            api.delete(`/api/v2/chats/${chatId}/messages/${msgId}`),
        onMutate: async (variables) => {
            const { chatId, msgId } = variables;
            const scopes = mutationScopes(queryClient, variables, msgId);
            const queries = cachedMessageQueries(queryClient, chatId).filter((query) =>
                scopes.some((scope) => matchesMessageQueryScope(query.queryKey, { chatId, ...scope }))
                && Array.isArray(query.state.data)
                && query.state.data.some((message) => message?.id === msgId)
            );
            await Promise.all(queries.map(({ queryKey }) => queryClient.cancelQueries({ queryKey, exact: true })));
            const previous = queries.map(({ queryKey }) => [queryKey, queryClient.getQueryData(queryKey)]);
            previous.forEach(([queryKey]) => queryClient.setQueryData(queryKey, (old) =>
                Array.isArray(old) ? old.filter((message) => message?.id !== msgId) : old
            ));
            return { previous, scopes };
        },
        onError: (error, _vars, context) => {
            context?.previous?.forEach(([key, data]) => queryClient.setQueryData(key, data));
            toast.error(error?.message || 'Failed to delete message');
        },
        onSuccess: (_, variables, context) => {
            invalidateMessageScopes(queryClient, variables.chatId, context?.scopes || mutationScopes(queryClient, variables, variables.msgId));
            invalidateVaultAggregates(queryClient);
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS, variables.chatId), exact: true });
        }
    });
};


export const useRollbackChat = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ chatId, messageId }) =>
            api.post(`/api/v2/chats/${chatId}/rollback`, { message_id: messageId }),
        onMutate: async (variables) => {
            const scopes = mutationScopes(queryClient, variables, variables.messageId);
            await cancelMessageScopes(queryClient, variables.chatId, scopes);
            return { scopes };
        },
        onSuccess: (_, variables, context) => {
            invalidateMessageScopes(queryClient, variables.chatId, context?.scopes || mutationScopes(queryClient, variables, variables.messageId));
            invalidateVaultAggregates(queryClient);
            queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS, variables.chatId), exact: true });
        }
    });
};

export const useRegenerateReply = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ chatId, messageId, directive }) =>
            api.post(`/api/v2/chats/${chatId}/regenerate`, {
                ...(messageId ? { message_id: messageId } : {}),
                ...(directive ? { directive } : {}),
            }),
        onSuccess: (_, variables) => {
            if (variables?.chatId) {
                queryClient.invalidateQueries({ queryKey: buildQueryKey(QUERY_KEYS.CHATS, variables.chatId), exact: true });
                invalidateForMessage(queryClient, variables, variables.messageId);
                invalidateVaultAggregates(queryClient);
            }
        }
    });
};

export const useImpersonateMessage = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ chatId, hint }) =>
            api.post(`/api/v2/chats/${chatId}/impersonate`, { hint: hint || '' }),
        onSuccess: (_, variables) => {
            if (variables?.chatId) {
                invalidateForMessage(queryClient, variables);
                invalidateVaultAggregates(queryClient);
            }
        },
    });
};

export const usePinMessage = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ chatId, msgId, pinned }) =>
            api.patch(`/api/v2/chats/${chatId}/messages/${msgId}/pin`, { pinned }),
        onSuccess: (_, variables) => {
            invalidateForMessage(queryClient, variables, variables.msgId);
            invalidateVaultAggregates(queryClient);
        },
    });
};

export const useSwipeMessage = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ chatId, msgId, direction, index }) =>
            api.post(`/api/v2/chats/${chatId}/messages/${msgId}/swipe`, { direction, index }),
        onSuccess: (_, variables) => {
            invalidateForMessage(queryClient, variables, variables.msgId);
            invalidateVaultAggregates(queryClient);
        },
    });
};

export const useGenerateSwipe = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ chatId, msgId, directive }) =>
            api.post(`/api/v2/chats/${chatId}/messages/${msgId}/generate-swipe`, {
                ...(directive ? { directive } : {}),
            }),
        onSuccess: (_, variables) => {
            invalidateForMessage(queryClient, variables, variables.msgId);
            invalidateVaultAggregates(queryClient);
        },
    });
};

export const useNarrateMessage = () => {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: ({ chatId, msgId, voiceId, language }) =>
            api.post(`/api/v2/chats/${chatId}/messages/${msgId}/narrate`, {
                ...(voiceId ? { voice_id: voiceId } : {}),
                ...(language ? { language } : {})
            }),
        onSuccess: (_, variables) => {
            invalidateForMessage(queryClient, variables, variables.msgId);
            invalidateVaultAggregates(queryClient);
        },
    });
};
