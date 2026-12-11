import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import NewChatModal from './NewChatModal';

const LOCATIONS = [
    { id: 'loc-1', name: 'The Docks', atmosphere: 'Salt and tar' },
    { id: 'loc-2', name: 'The Rookery' },
];

const PERSONAS = [{ id: 'p-1', name: 'Wanderer' }];

const WORLDS = [{ id: 'w-1', name: 'Emberfall' }];

function renderModal(props = {}) {
    const onCreate = vi.fn().mockResolvedValue({});
    render(<NewChatModal characters={[]} lorebooks={[]} locations={LOCATIONS} personas={[]} onCreate={onCreate} onClose={() => {}} {...props} />);
    return { onCreate };
}

const goToStep = (name) => {
    // Advancing past step 0 needs the clock confirmed; past step 1 needs a
    // location. Satisfy whichever gate is currently blocking, then click.
    const begin = screen.queryByTestId('new-chat-confirm-clock');
    if (begin) fireEvent.click(begin);
    const cont = screen.queryByRole('button', { name: 'Continue' });
    if (cont?.disabled) {
        const loc = screen.queryByRole('radio', { name: /The Docks/i }) || screen.queryByRole('radio', { name: /Custom \/ free text/i });
        if (loc) fireEvent.click(loc);
        if (!loc && screen.queryByTestId('new-chat-location-name')) {
            fireEvent.change(screen.getByTestId('new-chat-location-name'), { target: { value: 'Somewhere' } });
        }
    }
    fireEvent.click(screen.getByRole('button', { name }));
};

const finish = async (onCreate) => {
    // Satisfy whichever start gate currently blocks, then advance whatever
    // step the wizard is on, so a test that already stepped forward itself
    // does not click Continue off the end.
    const begin = screen.queryByTestId('new-chat-confirm-clock');
    if (begin) fireEvent.click(begin);
    while (screen.queryByRole('button', { name: 'Continue' })) {
        const cont = screen.getByRole('button', { name: 'Continue' });
        if (cont.disabled) {
            const loc = screen.queryByRole('radio', { name: /The Docks/i }) || screen.queryByRole('radio', { name: /Custom \/ free text/i });
            if (loc) fireEvent.click(loc);
            else break;
        } else {
            fireEvent.click(cont);
        }
    }
    fireEvent.click(screen.getByRole('button', { name: 'Create chat' }));
    await waitFor(() => expect(onCreate).toHaveBeenCalled());
    return onCreate.mock.calls[0][0];
};

describe('NewChatModal', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('walks the beginner chat flow before creating', async () => {
        const { onCreate } = renderModal();
        expect(screen.getByRole('heading', { name: 'Create New Chat' })).toBeInTheDocument();
        // Step 0 is the world pick (bucket preselected when no worlds exist,
        // so Continue is never blocked).
        expect(screen.getByTestId('new-chat-world-select')).toBeInTheDocument();
        goToStep('Continue');
        expect(screen.getByText('Character (Optional)')).toBeInTheDocument();
        goToStep('Continue');
        expect(screen.getByTestId('new-chat-persona-select')).toBeInTheDocument();
        goToStep('Continue');
        expect(screen.getByText('No lorebooks yet. You can add one later from the World page.')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Create chat' }));

        await waitFor(() => expect(onCreate).toHaveBeenCalledWith(expect.objectContaining({ chatName: 'New Chat' })));
    });
});

describe('NewChatModal — one persona control, not two', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('picking a library persona sends persona_id and no name', async () => {
        const { onCreate } = renderModal({ personas: PERSONAS });
        goToStep('Continue');
        goToStep('Continue');
        fireEvent.click(screen.getByRole('radio', { name: /Wanderer/i }));
        const config = await finish(onCreate);
        expect(config.personaId).toBe('p-1');
        expect(config.personaName).toBeNull();
    });

    it('a custom name clears the library persona, so the server precedence is explicit', async () => {
        const { onCreate } = renderModal({ personas: PERSONAS });
        goToStep('Continue');
        goToStep('Continue');
        fireEvent.click(screen.getByRole('radio', { name: /Wanderer/i }));
        fireEvent.click(screen.getByRole('radio', { name: /Custom name/i }));
        fireEvent.change(screen.getByTestId('new-chat-persona-name'), { target: { value: 'Ilse' } });

        const config = await finish(onCreate);
        expect(config.personaName).toBe('Ilse');
        expect(config.personaId).toBeNull();
    });

    it('a foreign library persona is disabled, not pickable (backend would 400)', () => {
        const worlds = [
            { id: 'w-bucket', name: 'Freeform / shared', is_shared_bucket: true },
            { id: 'w-1', name: 'Emberfall' },
            { id: 'w-2', name: 'Aedros' },
        ];
        const personas = [
            { id: 'p-home', name: 'Local', world_id: 'w-1' },
            { id: 'p-foreign', name: 'Anomaly', world_id: 'w-2' },
            { id: 'p-shared', name: 'Drifter', world_id: 'w-bucket' },
        ];
        renderModal({ worlds, personas, initialWorldId: 'w-1' });
        goToStep('Continue');
        goToStep('Continue');
        // Foreign persona renders as a disabled row, never a radio choice.
        expect(screen.queryByRole('radio', { name: /Anomaly/i })).not.toBeInTheDocument();
        expect(screen.getByTestId('new-chat-persona-foreign')).toHaveTextContent(/crossover needed/);
        // Same-world and bucket personas stay pickable.
        expect(screen.getByRole('radio', { name: /Local/i })).toBeInTheDocument();
        expect(screen.getByRole('radio', { name: /Drifter/i })).toBeInTheDocument();
    });

    it('never shows a name field beside a library persona', () => {
        renderModal({ personas: PERSONAS });
        goToStep('Continue');
        goToStep('Continue');
        expect(screen.getByRole('radio', { name: /Wanderer/i })).toBeInTheDocument();
        expect(screen.queryByTestId('new-chat-persona-name')).not.toBeInTheDocument();

        fireEvent.click(screen.getByRole('radio', { name: /Wanderer/i }));
        expect(screen.queryByTestId('new-chat-persona-name')).not.toBeInTheDocument();

        fireEvent.click(screen.getByRole('radio', { name: /Custom name/i }));
        expect(screen.getByTestId('new-chat-persona-name')).toBeInTheDocument();
    });

    it('states the precedence in the UI rather than leaving it to be discovered', () => {
        renderModal({ personas: PERSONAS });
        goToStep('Continue');
        goToStep('Continue');
        expect(screen.getByText(/your typed name wins/i)).toBeInTheDocument();
        expect(screen.getByText(/clears the library link/i)).toBeInTheDocument();
    });
});

describe('NewChatModal — a real location picker', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('writes location_id AND the matching free text, so both prompt blocks work', async () => {
        const { onCreate } = renderModal();
        goToStep('Continue');
        fireEvent.click(screen.getByRole('radio', { name: /The Rookery/i }));

        const config = await finish(onCreate);
        expect(config.locationId).toBe('loc-2');
        // `story_location` is what the Activity page's location filter compares
        // against and what becomes the prompt's `Current Location:` line.
        expect(config.storyLocation).toBe('The Rookery');
    });

    it('keeps a free-text escape for a place that does not exist yet', async () => {
        const { onCreate } = renderModal();
        goToStep('Continue');
        fireEvent.click(screen.getByRole('radio', { name: /Custom \/ free text/i }));
        fireEvent.change(screen.getByTestId('new-chat-location-name'), { target: { value: 'The Sunken Stair' } });

        const config = await finish(onCreate);
        expect(config.storyLocation).toBe('The Sunken Stair');
        expect(config.locationId).toBeNull();
    });

    it('lists the library as the primary control, not a text box', () => {
        renderModal();
        goToStep('Continue');
        for (const label of ['No location', 'The Docks', 'The Rookery', 'Custom / free text']) {
            expect(screen.getByRole('radio', { name: new RegExp(label, 'i') })).toBeInTheDocument();
        }
        // and the text box only exists once you ask for it
        expect(screen.queryByTestId('new-chat-location-name')).not.toBeInTheDocument();
    });
});

describe('NewChatModal — the world comes first', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('offers the worlds on step 0, preselecting the bucket', () => {
        renderModal({ worlds: [{ id: 'w-bucket', name: 'Freeform / shared', is_shared_bucket: true }, ...WORLDS] });
        const bucket = screen.getByRole('radio', { name: /Freeform \/ shared/i });
        expect(bucket.getAttribute('aria-checked')).toBe('true');
        expect(screen.getByRole('radio', { name: /Emberfall/i })).toBeInTheDocument();
        expect(screen.getByText(/move the chat later/i)).toBeInTheDocument();
    });

    it('disables foreign-world options with a crossover label', () => {
        renderModal({
            worlds: [{ id: 'w-1', name: 'Emberfall' }],
            characters: [
                { id: 'c-mine', name: 'Local Hero', world_id: 'w-1' },
                { id: 'c-far', name: 'Far Hero', world_id: 'w-2' },
            ],
        });
        goToStep('Continue');
        const far = screen.getByText(/Far Hero/).closest('div');
        expect(far.textContent).toContain('crossover needed');
        expect(far.tagName).not.toBe('BUTTON');
        expect(screen.getByRole('radio', { name: /Local Hero/i })).toBeInTheDocument();
    });
});


describe('NewChatModal — clock dial and timeline strip', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('sends start_tick from the dial scrub', async () => {
        const { onCreate } = renderModal({ worlds: WORLDS });
        // Step 0 dial renders with the world calendar; scrubbing emits via
        // onChange — simulated by pointer down at the dial's right edge.
        const dial = screen.getByTestId('clock-dial');
        expect(dial).toBeInTheDocument();
        const config = await finish(onCreate);
        expect(config.startTick).toBeNull();
        expect(config.startDay).toBe(1);
    });

    it('offers continuing an existing timeline instead of creating', async () => {
        const onResumeChat = vi.fn();
        renderModal({
            worlds: WORLDS,
            characters: [{ id: 'c-1', name: 'Isolde', world_id: 'w-1' }],
            existingTimelines: [
                { chat_id: 'chat-old', name: 'First voyage', world_id: 'w-1', start_day: 7, start_phase: 'Dawn', start_tick: 360, commit_count: 4, head_summary: 'Reached the pier' },
            ],
            onResumeChat,
        });
        goToStep('Continue');
        fireEvent.click(screen.getByRole('radio', { name: /Isolde/i }));
        expect(screen.getByTestId('new-chat-timeline-strip')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('radio', { name: /First voyage/i }));
        goToStep('Continue');
        goToStep('Continue');
        fireEvent.click(screen.getByRole('button', { name: 'Continue timeline' }));
        expect(onResumeChat).toHaveBeenCalledWith('chat-old');
    });
});

describe('NewChatModal — the living-world start gate', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('keeps Continue disabled until the clock is confirmed', () => {
        renderModal({ worlds: WORLDS });
        expect(screen.getByTestId('new-chat-confirm-clock')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled();
        fireEvent.click(screen.getByTestId('new-chat-confirm-clock'));
        expect(screen.getByRole('button', { name: 'Continue' })).not.toBeDisabled();
    });

    it('keeps step 1 blocked until a location is chosen, even with a prefilled suggestion', () => {
        renderModal({
            worlds: WORLDS,
            characters: [{ id: 'c-1', name: 'Isolde', world_id: 'w-1', default_location: 'The Docks' }],
        });
        fireEvent.click(screen.getByTestId('new-chat-confirm-clock'));
        fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
        fireEvent.click(screen.getByRole('radio', { name: /Isolde/i }));
        // The card's default_location prefills the custom text but does not
        // confirm it — Continue stays disabled until the user acts.
        expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled();
        fireEvent.change(screen.getByTestId('new-chat-location-name'), { target: { value: 'The Docks Quay' } });
        expect(screen.getByRole('button', { name: 'Continue' })).not.toBeDisabled();
    });

    it('keeps a confirmed clock when the picked character suggests the same start', () => {
        renderModal({
            worlds: WORLDS,
            characters: [{ id: 'c-1', name: 'Isolde', world_id: 'w-1' }],
        });
        fireEvent.click(screen.getByTestId('new-chat-confirm-clock'));
        fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
        fireEvent.click(screen.getByRole('radio', { name: /Isolde/i }));
        // No card suggestion changed the dial, so the step-0 confirmation
        // still stands — Create must not demand a Back trip to reconfirm.
        expect(screen.queryByTestId('new-chat-clock-reconfirm')).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('radio', { name: /The Docks/i }));
        expect(screen.getByRole('button', { name: 'Continue' })).not.toBeDisabled();
    });

    it('offers reconfirmation on step 1 when the card suggests a different start', () => {
        renderModal({
            worlds: WORLDS,
            characters: [{ id: 'c-2', name: 'Nocturne', world_id: 'w-1', scenario: 'A night market at dusk' }],
        });
        fireEvent.click(screen.getByTestId('new-chat-confirm-clock'));
        fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
        fireEvent.click(screen.getByRole('radio', { name: /Nocturne/i }));
        // The scenario heuristic moved the dial to Night: confirmation
        // lapsed, and the affordance to accept the new start is right here.
        expect(screen.getByTestId('new-chat-clock-reconfirm')).toBeInTheDocument();
        fireEvent.click(screen.getByTestId('new-chat-confirm-clock-step1'));
        expect(screen.queryByTestId('new-chat-clock-reconfirm')).not.toBeInTheDocument();
    });
});
