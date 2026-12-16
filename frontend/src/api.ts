import type { Meter, Reading, Summary, SimulatorState, Tariff, TariffMode } from './types';

const API_URL = (import.meta.env.VITE_API_URL || 'http://127.0.0.1:8000').replace(/\/$/, '');

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_URL}${path}`, {
    ...init,
    headers: { Accept: 'application/json', 'Content-Type': 'application/json', ...init?.headers },
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(body?.detail || `Помилка сервера: ${response.status}`);
  }
  return response.json() as Promise<T>;
}

export const api = {
  health: () => request<{ message: string; status: string; version: string }>('/'),
  meters: () => request<Meter[]>('/api/meters'),
  readings: (meterId = 1) => request<Reading[]>(`/api/readings?meter_id=${meterId}`),
  summary: (meterId = 1) => request<Summary>(`/api/summary?meter_id=${meterId}`),
  simulator: (meterId: number) => request<SimulatorState>(`/api/simulator/${meterId}`),
  configureSimulator: (meterId: number, speed: number, appliances: Record<string, number>) =>
    request<SimulatorState>(`/api/simulator/${meterId}`, { method: 'PUT', body: JSON.stringify({ speed, appliances }) }),
  startSimulator: (meterId: number) => request<SimulatorState>(`/api/simulator/${meterId}/start`, { method: 'POST' }),
  stopSimulator: (meterId: number) => request<SimulatorState>(`/api/simulator/${meterId}/stop`, { method: 'POST' }),
  resetSimulator: (meterId: number) => request<SimulatorState>(`/api/simulator/${meterId}/reset`, { method: 'POST' }),
  saveTariffs: (meterId: number, mode: TariffMode, tariffs: Pick<Tariff, 'code' | 'name' | 'rate' | 'time_from' | 'time_to'>[]) =>
    request<Meter>(`/api/meters/${meterId}/tariffs`, {
      method: 'PUT', body: JSON.stringify({ mode, tariffs }),
    }),
};

export { API_URL };
