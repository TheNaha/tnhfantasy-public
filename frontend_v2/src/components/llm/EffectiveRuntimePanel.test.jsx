import React from 'react';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, it, expect } from 'vitest';
import EffectiveRuntimePanel from './EffectiveRuntimePanel';

const routing = {
    roles: {
    rp: {
        resolved: { model_id: 'rp-model', provider_id: 'llm-a', source: 'role_target' },
        chain: ['rp-model', 'rp-model-2'],
        context_budget: 8192,
    },
    util: {
        resolved: { model_id: 'util-model', provider_id: null, source: 'registry' },
        chain: ['util-model'],
        context_budget: 4096,
    },
    decisions: {
        resolved: { model_id: 'disabled', provider_id: 'llm-a', source: 'role_target' },
        chain: [],
        context_budget: null,
    },
    },
};

const runtimeDefaults = {
    max_context_tokens: 4096,
    temperature: 0.8,
    top_p: 0.95,
    max_output_tokens: 2048,
    rag_max_distance: 0.6,
    memory_extraction_enabled: false,
    llm_timeout: 120,
    llm_max_retries: 3,
};

function renderPanel() {
    return render(
        <MemoryRouter>
            <EffectiveRuntimePanel routing={routing} runtimeDefaults={runtimeDefaults} />
        </MemoryRouter>
    );
}

describe('EffectiveRuntimePanel', () => {
    it('shows each role resolved target and context budget', () => {
        renderPanel();

        expect(screen.getByText('Effective runtime')).toBeInTheDocument();
        expect(screen.getByText('rp-model')).toBeInTheDocument();
        expect(screen.getAllByText('llm-a').length).toBeGreaterThan(0);
        expect(screen.getByText('8,192 tok')).toBeInTheDocument();
        expect(screen.getByText('util-model')).toBeInTheDocument();
    });

    it('labels the disabled Director mode and read-only app settings', () => {
        renderPanel();

        expect(screen.getByText('Rules only (Director disabled)')).toBeInTheDocument();
        expect(screen.getByText('Off')).toBeInTheDocument();
        expect(screen.getByText('120s')).toBeInTheDocument();
    });

    it('links to the editors that own each value', () => {
        renderPanel();

        expect(screen.getByRole('link', { name: /edit inference defaults/i })).toHaveAttribute(
            'href',
            '/llm-studio?tab=runtime'
        );
        expect(screen.getByRole('link', { name: /llm job timeouts live in settings/i })).toHaveAttribute(
            'href',
            '/settings'
        );
    });
});
