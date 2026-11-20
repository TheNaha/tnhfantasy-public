import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import api, { ApiError } from './client';

describe('ApiClient', () => {
    beforeEach(() => {
        vi.stubGlobal('fetch', vi.fn());
    });

    afterEach(() => {
        vi.unstubAllGlobals();
    });

    describe('ApiError', () => {
        it('should create an ApiError instance', () => {
            const error = new ApiError('Test error', 400, { detail: 'error details' });
            expect(error).toBeInstanceOf(Error);
            expect(error).toBeInstanceOf(ApiError);
            expect(error.message).toBe('Test error');
            expect(error.status).toBe(400);
            expect(error.data).toEqual({ detail: 'error details' });
        });
    });

    describe('request', () => {
        it('should handle successful JSON responses', async () => {
            const mockData = { success: true };
            fetch.mockResolvedValue({
                ok: true,
                headers: new Headers({ 'content-type': 'application/json' }),
                json: async () => mockData,
            });

            const result = await api.get('/test');
            expect(result).toEqual(mockData);
            expect(fetch).toHaveBeenCalledWith(expect.stringContaining('/test'), expect.objectContaining({
                method: 'GET',
                headers: expect.objectContaining({
                    'Content-Type': 'application/json'
                })
            }));
        });

        it('should handle successful non-JSON responses', async () => {
            const mockResponse = {
                ok: true,
                headers: new Headers({ 'content-type': 'image/png' }),
            };
            fetch.mockResolvedValue(mockResponse);

            const result = await api.get('/image');
            expect(result).toBe(mockResponse);
        });

        it('should handle non-JSON error responses (the specific gap)', async () => {
            fetch.mockResolvedValue({
                ok: false,
                status: 500,
                headers: new Headers({ 'content-type': 'text/plain' }),
            });

            await expect(api.get('/error')).rejects.toThrow(ApiError);
            try {
                await api.get('/error');
            } catch (error) {
                expect(error.message).toBe('Request failed');
                expect(error.status).toBe(500);
            }
        });

        it('should handle JSON error responses with data.error', async () => {
            const errorData = { error: 'Specific error message' };
            fetch.mockResolvedValue({
                ok: false,
                status: 400,
                headers: new Headers({ 'content-type': 'application/json' }),
                json: async () => errorData,
            });

            await expect(api.get('/error')).rejects.toThrow('Specific error message');
            try {
                await api.get('/error');
            } catch (error) {
                expect(error.status).toBe(400);
                expect(error.data).toEqual(errorData);
            }
        });

        it('should handle JSON error responses with data.detail', async () => {
            const errorData = { detail: 'Detail error message' };
            fetch.mockResolvedValue({
                ok: false,
                status: 400,
                headers: new Headers({ 'content-type': 'application/json' }),
                json: async () => errorData,
            });

            await expect(api.get('/error')).rejects.toThrow('Detail error message');
        });

        it('should extract nested structured error messages', async () => {
            const errorData = {
                detail: {
                    error: 'missing_models',
                    message: 'No provider has all required models installed',
                    global_missing: {
                        checkpoints: ['pony-v7.safetensors'],
                    },
                },
            };
            fetch.mockResolvedValue({
                ok: false,
                status: 400,
                headers: new Headers({ 'content-type': 'application/json' }),
                json: async () => errorData,
            });

            await expect(api.get('/error')).rejects.toThrow('No provider has all required models installed');
        });

        it('should surface per-field 422 messages instead of the generic envelope', async () => {
            const errorData = {
                error: 'Request validation failed',
                code: 'REQUEST_VALIDATION_ERROR',
                detail: [
                    { field: 'body.max_agentic_depth', message: 'Input should be less than or equal to 10' },
                ],
            };
            fetch.mockResolvedValue({
                ok: false,
                status: 422,
                headers: new Headers({ 'content-type': 'application/json' }),
                json: async () => errorData,
            });

            try {
                await api.get('/error');
                throw new Error('expected rejection');
            } catch (error) {
                expect(error.status).toBe(422);
                expect(error.message).toBe(
                    'max_agentic_depth: Input should be less than or equal to 10'
                );
                expect(error.message).not.toContain('Request validation failed');
            }
        });

        it('should read FastAPI default detail[{loc,msg}] and strip the request part', async () => {
            const errorData = {
                detail: [
                    { type: 'less_than_equal', loc: ['body', 'max_images'], msg: 'Input should be <= 10' },
                    { type: 'missing', loc: ['body', 'name'], msg: 'Field required' },
                ],
            };
            fetch.mockResolvedValue({
                ok: false,
                status: 422,
                headers: new Headers({ 'content-type': 'application/json' }),
                json: async () => errorData,
            });

            await expect(api.get('/error')).rejects.toThrow(
                'max_images: Input should be <= 10; name: Field required'
            );
        });

        it('caps the number of field messages so a wide failure stays readable', async () => {
            const detail = Array.from({ length: 9 }, (_, i) => ({
                field: `body.field_${i}`,
                message: 'invalid',
            }));
            fetch.mockResolvedValue({
                ok: false,
                status: 422,
                headers: new Headers({ 'content-type': 'application/json' }),
                json: async () => ({ error: 'Request validation failed', detail }),
            });

            try {
                await api.get('/error');
                throw new Error('expected rejection');
            } catch (error) {
                expect(error.message).toContain('field_0: invalid');
                // Five named fields, then a count of the rest (9 - 5 = 4).
                expect(error.message).toContain('…and 4 more');
                expect(error.message).not.toContain('field_5');
            }
        });

        it('should handle network failures', async () => {
            fetch.mockRejectedValue(new Error('Network failure'));

            await expect(api.get('/test')).rejects.toThrow(ApiError);
            try {
                await api.get('/test');
            } catch (error) {
                expect(error.message).toBe('Network failure');
                expect(error.status).toBe(0);
            }
        });

        it('should handle FormData correctly', async () => {
            const formData = new FormData();

            fetch.mockResolvedValue({
                ok: true,
                headers: new Headers({ 'content-type': 'application/json' }),
                json: async () => ({ success: true }),
            });

            await api.post('/upload', formData);

            const call = fetch.mock.calls[0];
            expect(call[1].headers['Content-Type']).toBeUndefined();
            expect(call[1].body).toBe(formData);
        });

        it('should append params to the query string', async () => {
            fetch.mockResolvedValue({
                ok: true,
                headers: new Headers({ 'content-type': 'application/json' }),
                json: async () => ({ success: true }),
            });

            await api.get('/api/v2/chats', { params: { workspace: 'chat', limit: 25, offset: 50 } });

            const [url, config] = fetch.mock.calls[0];
            expect(url).toBe('/api/v2/chats?workspace=chat&limit=25&offset=50');
            // params must NOT leak into the fetch config
            expect(config.params).toBeUndefined();
        });

        it('should append params to an endpoint that already has a query string', async () => {
            fetch.mockResolvedValue({
                ok: true,
                headers: new Headers({ 'content-type': 'application/json' }),
                json: async () => ({ success: true }),
            });

            await api.get('/api/files?directory=output', { params: { limit: 20 } });

            const [url] = fetch.mock.calls[0];
            expect(url).toBe('/api/files?directory=output&limit=20');
        });

        it('should serialize array params as comma-joined values', async () => {
            fetch.mockResolvedValue({
                ok: true,
                headers: new Headers({ 'content-type': 'application/json' }),
                json: async () => ({ success: true }),
            });

            await api.get('/api/test', { params: { ids: ['a', 'b'] } });

            const [url] = fetch.mock.calls[0];
            expect(url).toBe('/api/test?ids=a%2Cb');
        });

        it('should skip undefined/null params and support URLSearchParams', async () => {
            fetch.mockResolvedValue({
                ok: true,
                headers: new Headers({ 'content-type': 'application/json' }),
                json: async () => ({ success: true }),
            });

            await api.get('/api/test', { params: { a: undefined, b: null, c: 'x' } });
            expect(fetch.mock.calls[0][0]).toBe('/api/test?c=x');

            await api.get('/api/test', { params: new URLSearchParams({ d: '1', e: '2' }) });
            expect(fetch.mock.calls[1][0]).toBe('/api/test?d=1&e=2');
        });
    });

    describe('helper methods', () => {
        beforeEach(() => {
            fetch.mockResolvedValue({
                ok: true,
                headers: new Headers({ 'content-type': 'application/json' }),
                json: async () => ({ success: true }),
            });
        });

        it('should perform GET request', async () => {
            await api.get('/test');
            expect(fetch).toHaveBeenCalledWith(expect.any(String), expect.objectContaining({ method: 'GET' }));
        });

        it('should perform POST request', async () => {
            await api.post('/test', { data: 'test' });
            expect(fetch).toHaveBeenCalledWith(expect.any(String), expect.objectContaining({
                method: 'POST',
                body: JSON.stringify({ data: 'test' })
            }));
        });

        it('should perform PUT request', async () => {
            await api.put('/test', { data: 'test' });
            expect(fetch).toHaveBeenCalledWith(expect.any(String), expect.objectContaining({
                method: 'PUT',
                body: JSON.stringify({ data: 'test' })
            }));
        });

        it('should perform PATCH request', async () => {
            await api.patch('/test', { data: 'test' });
            expect(fetch).toHaveBeenCalledWith(expect.any(String), expect.objectContaining({
                method: 'PATCH',
                body: JSON.stringify({ data: 'test' })
            }));
        });

        it('should perform DELETE request', async () => {
            await api.delete('/test');
            expect(fetch).toHaveBeenCalledWith(expect.any(String), expect.objectContaining({ method: 'DELETE' }));
        });
    });
});
