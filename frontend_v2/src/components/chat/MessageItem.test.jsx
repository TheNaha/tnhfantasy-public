import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

vi.mock('../../store/confirmationStore', () => ({
    useConfirmation: () => ({ confirm: vi.fn(async () => true) }),
}));

vi.mock('../../hooks/useWorldVault', () => ({
    getAvatarUrl: () => null,
}));

vi.mock('./TavernMessage', () => ({
    default: ({ content }) => <div>{content}</div>,
}));

vi.mock('./ContextTracePanel', () => ({
    default: () => null,
}));

import MessageItem from './MessageItem';

const msg = {
    id: 'm1',
    role: 'char',
    kind: null,
    content: 'The bell tolls twice.',
    message_metadata: {},
    created_at: '2026-12-08T00:00:00Z',
};

describe('MessageItem TTS button visibility', () => {
    it('renders Generate TTS when voices exist even if ttsEnabled is off', () => {
        render(
            <MessageItem
                msg={msg}
                linkedCharacter={null}
                activeChat={null}
                canRegenerate={false}
                onGenerateTTS={vi.fn()}
                ttsEnabled={false}
                voices={[{ id: 'v1', name: 'Voice One' }]}
            />
        );
        expect(screen.getByTitle('Generate TTS')).toBeInTheDocument();
    });

    it('hides Generate TTS when TTS is off and no voices exist', () => {
        render(
            <MessageItem
                msg={msg}
                linkedCharacter={null}
                activeChat={null}
                canRegenerate={false}
                onGenerateTTS={vi.fn()}
                ttsEnabled={false}
                voices={[]}
            />
        );
        expect(screen.queryByTitle('Generate TTS')).not.toBeInTheDocument();
    });
});
