export type TariffMode = 'single' | 'dual' | 'multi';
export type ServiceType = 'electricity' | 'water' | 'gas';

export interface Tariff {
  code: string;
  name: string;
  rate: number;
  time_from?: string | null;
  time_to?: string | null;
  sort_order?: number;
  current?: number | null;
  previous?: number | null;
  consumption?: number | null;
  cost?: number | null;
  status?: 'ok' | 'waiting_for_readings' | 'reset_detected';
  last_reading_at?: string | null;
}

export interface Meter {
  id: number;
  name: string;
  service_type: ServiceType;
  unit: string;
  tariff_mode: TariffMode;
  tariffs: Tariff[];
}

export interface Reading {
  id: number;
  meter_id: number;
  tariff_code: string;
  value: number;
  unit: string;
  source: string;
  created_at: string;
}

export interface Summary {
  meter: Pick<Meter, 'id' | 'name' | 'service_type' | 'unit' | 'tariff_mode'>;
  tariffs: Tariff[];
  current_total: number | null;
  consumption: number | null;
  cost: number | null;
  message?: string | null;
}

export interface SimulatorState {
  meter_id: number;
  enabled: boolean;
  speed: number;
  appliances: Record<string, number>;
  total_watts: number;
  totals: Record<string, number>;
  last_tick: string;
  source: 'simulation';
}
