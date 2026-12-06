import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';
import ModelPicker from './ModelPicker';

describe('ModelPicker', () => {
    it('commits a typed model on blur, not per keystroke', () => {
        const onChange = vi.fn();
        render(<ModelPicker idBase="test-blur" value="" onChange={onChange} />);

        const input = screen.getByLabelText('Model ID');
        fireEvent.change(input, { target: { value: 'custom/model' } });
        expect(onChange).not.toHaveBeenCalled();

        fireEvent.blur(input);
        expect(onChange).toHaveBeenCalledTimes(1);
        expect(onChange).toHaveBeenCalledWith('custom/model');
    });

    it('commits on Enter', () => {
        const onChange = vi.fn();
        render(<ModelPicker idBase="test-enter" value="" onChange={onChange} />);

        const input = screen.getByLabelText('Model ID');
        fireEvent.change(input, { target: { value: 'entered-id' } });
        fireEvent.keyDown(input, { key: 'Enter' });

        expect(onChange).toHaveBeenCalledWith('entered-id');
    });

    it('renders options and extra options in the datalist', () => {
        const { container } = render(
            <ModelPicker
                idBase="test-options"
                value=""
                onChange={vi.fn()}
                options={[{ id: 'alpha', label: 'Alpha' }]}
                extraOptions={[{ id: 'disabled', label: 'Disabled' }]}
            />
        );

        const values = [...container.querySelectorAll('datalist option')].map((option) => option.value);
        expect(values).toEqual(['alpha', 'disabled']);
    });

    it('fires onProviderChange from the provider select', () => {
        const onProviderChange = vi.fn();
        render(
            <ModelPicker
                idBase="test-provider"
                value=""
                onChange={vi.fn()}
                providers={[{ id: 'provider-1' }, { id: 'provider-2' }]}
                providerId=""
                onProviderChange={onProviderChange}
            />
        );

        fireEvent.change(screen.getByLabelText('Provider'), { target: { value: 'provider-2' } });

        expect(onProviderChange).toHaveBeenCalledWith('provider-2');
    });

    it('clears the value through onClear', () => {
        const onClear = vi.fn();
        render(<ModelPicker idBase="test-clear" value="pinned" onChange={vi.fn()} onClear={onClear} />);

        fireEvent.click(screen.getByText('Use registry default'));

        expect(onClear).toHaveBeenCalledTimes(1);
        expect(screen.getByLabelText('Model ID')).toHaveValue('');
    });
});
