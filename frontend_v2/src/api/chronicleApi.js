import { api } from './client';

export const chronicleApi = {
    createProse: (chatId, payload, idempotencyKey = crypto.randomUUID()) =>
        api.post(`/api/v2/chats/${chatId}/prose`, payload, { idempotencyKey }),

    updateProse: (chatId, messageId, payload) =>
        api.put(`/api/v2/chats/${chatId}/messages/${messageId}/prose`, payload),

    restoreProseRevision: (chatId, messageId, revisionIndex) =>
        api.post(`/api/v2/chats/${chatId}/messages/${messageId}/restore-revision`, {
            revision_index: revisionIndex,
        }),

    runProseAction: (chatId, messageId, payload) =>
        api.post(`/api/v2/chats/${chatId}/messages/${messageId}/prose-action`, payload),

    createChapterDivider: (chatId, payload) =>
        api.post(`/api/v2/chats/${chatId}/chapters`, payload),

    updateChapterDivider: (chatId, dividerId, payload) =>
        api.patch(`/api/v2/chats/${chatId}/chapters/${dividerId}`, payload),

    deleteChapterDivider: (chatId, dividerId) =>
        api.delete(`/api/v2/chats/${chatId}/chapters/${dividerId}`),

    novelizeChapter: (chatId, dividerId, payload = {}) =>
        api.post(`/api/v2/chats/${chatId}/chapters/${dividerId}/novelize`, payload),

    getBook: (chatId, options = {}) =>
        api.get(`/api/v2/chats/${chatId}/book`, options),

    getRecap: (chatId, options = {}) =>
        api.get(`/api/v2/chats/${chatId}/recap`, options),

    epubUrl: (chatId, { preferNovelized = true } = {}) =>
        `/api/v2/chats/${chatId}/book/epub?prefer_novelized=${preferNovelized ? 'true' : 'false'}`,

    publicEpubUrl: (token, { preferNovelized = true } = {}) =>
        `/api/v2/public/chronicles/${token}/epub?prefer_novelized=${preferNovelized ? 'true' : 'false'}`,

    publishChronicle: (chatId) =>
        api.post(`/api/v2/chats/${chatId}/publish`),

    unpublishChronicle: (chatId) =>
        api.delete(`/api/v2/chats/${chatId}/publish`),

    getPublicChronicle: (token, options = {}) =>
        api.get(`/api/v2/public/chronicles/${token}`, options),

    upgradeStoryToChronicle: (storyId) =>
        api.post(`/api/v2/stories/${storyId}/upgrade-to-chronicle`),
};

export default chronicleApi;
