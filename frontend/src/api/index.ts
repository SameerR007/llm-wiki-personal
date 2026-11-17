import { httpApi } from './http';
import { mockApi } from './mock';
import type { Api } from './types';

export const MOCK = import.meta.env.VITE_MOCK === '1' || import.meta.env.VITE_MOCK === 'true';

export const api: Api = MOCK ? mockApi : httpApi;
export * from './types';
