import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('../../hooks/useLLMProviderStatus', () => ({
    useLLMProviderModels: () => ({ data: [{ id: 'm1', name: 'Model One' }] }),
}));

import DecisionPipelineEditor from './DecisionPipelineEditor';

const pipeline = {
    steps: [
        { kind: 'local_laya', provider_id: null, model_id: 'laya', target: 'decisions', enabled: true, timeout_seconds: 15 },
        { kind: 'generative_json', provider_id: null, model_id: null, target: 'util', enabled: true, timeout_seconds: 15 },
    ],
    on_exhausted: 'fail',
    deadline_seconds: null,
};

describe('DecisionPipelineEditor', () => {
    it('reorders steps and saves the new order', () => {
        const onChange = vi.fn();
        const onSave = vi.fn();
        const { rerender } = render(
            <DecisionPipelineEditor value={pipeline} onChange={onChange} onSave={onSave} providers={[]} />,
        );

        fireEvent.click(screen.getByLabelText('Move step 2 up'));
        const next = onChange.mock.calls[0][0];
        expect(next.steps.map((s) => s.kind)).toEqual(['generative_json', 'local_laya']);

        rerender(<DecisionPipelineEditor value={next} onChange={onChange} onSave={onSave} providers={[]} />);
        fireEvent.click(screen.getByText('Save pipeline'));
        expect(onSave).toHaveBeenCalled();
    });

    it('removes a step and changes the exhaustion policy', () => {
        const onChange = vi.fn();
        render(<DecisionPipelineEditor value={pipeline} onChange={onChange} onSave={vi.fn()} providers={[]} />);

        fireEvent.click(screen.getByLabelText('Remove step 1'));
        expect(onChange.mock.calls[0][0].steps).toHaveLength(1);

        fireEvent.change(screen.getByLabelText('On exhaustion'), { target: { value: 'heuristic' } });
        expect(onChange.mock.calls.at(-1)[0].on_exhausted).toBe('heuristic');
    });

    it('does not save before the pipeline has loaded', () => {
        const onSave = vi.fn();
        render(<DecisionPipelineEditor value={pipeline} onChange={vi.fn()} onSave={onSave} disabled providers={[]} />);
        fireEvent.click(screen.getByText('Save pipeline'));
        expect(onSave).not.toHaveBeenCalled();
    });
});
