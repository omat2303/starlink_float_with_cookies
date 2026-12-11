import type { AccountOut, Client, Cycle } from './api';

// Un límite de 100.000 GB es cómo Starlink reporta "ilimitado".
export const gb = (value: number | null) => (value == null ? '—' : `${value.toFixed(1)} GB`);

export const isUnlimited = (limit: number | null) => limit == null || limit >= 100000;

export const cyclePct = (consumed: number | null, limit: number | null) =>
  isUnlimited(limit) ? null : Math.min(100, ((consumed ?? 0) / (limit || 1)) * 100);

export const daysUntilDate = (iso: string) => {
  const start = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  return Math.round((start(new Date(iso)) - start(new Date())) / 86_400_000);
};

export const hasUnknownBalance = (a: AccountOut) =>
  a.balance_due == null || a.balance_stale || a.balance_error != null;

// La cobranza es sólo Venezuela en dólares; el resto no entra en los totales.
export const isVeUsd = (a: AccountOut) =>
  a.region_code === 'VE' && (a.currency_code ?? '').toUpperCase() === 'USD';

export type DebtState = 'debe' | 'aldia' | 'revisar';

export const debtState = (c: Client): DebtState => {
  const ve = c.accounts.filter(isVeUsd);
  if (ve.some((a) => (a.balance_due ?? 0) > 0)) return 'debe';
  if (ve.some(hasUnknownBalance)) return 'revisar';
  return 'aldia';
};

// Conexión real: telemetría del equipo; `active` sólo es "registrada".
export type ConnectionState = 'online' | 'offline' | 'unknown';
export const connectionState = (a: {
  is_offline?: boolean | null;
  last_telemetry_at?: string | null;
}): ConnectionState => {
  if (a.is_offline === false) return 'online';
  if (a.is_offline === true) return 'offline';
  if (a.last_telemetry_at) {
    const minutes = (Date.now() - new Date(a.last_telemetry_at).getTime()) / 60_000;
    if (minutes <= 15) return 'online';
    if (minutes >= 60) return 'offline';
  }
  return 'unknown';
};

export type ServiceState = 'active' | 'paused' | 'suspended';
export const serviceState = (a: {
  is_suspended?: boolean;
  is_standby?: boolean | null;
}): ServiceState => (a.is_suspended ? 'suspended' : a.is_standby ? 'paused' : 'active');

export interface Forecast100 {
  projected: number;
  over: number;
  comparable: boolean;
}

// Sólo itinerantes de 100 GB: los ilimitados no tienen % ni se pueden proyectar.
export const forecast100 = (
  plan: string | null,
  cycles: Cycle[],
  currentGb: number | null,
  limitGb: number | null
): Forecast100 | null => {
  if (!plan?.startsWith('Itinerante')) return null;
  if (limitGb == null || limitGb < 50 || limitGb > 200) return null;

  const now = Date.now();
  const closed = cycles
    .filter((c) => c.end && (c.gb ?? 0) > 0 && new Date(c.end).getTime() < now)
    .sort((a, b) => new Date(a.end as string).getTime() - new Date(b.end as string).getTime())
    .slice(-3);
  if (closed.length < 2) return null;

  const avg = closed.reduce((n, c) => n + (c.gb ?? 0), 0) / closed.length;
  const open = cycles.find((c) => !c.end && c.start);
  const pace =
    open && currentGb != null
      ? (currentGb /
          Math.max((now - new Date(open.start as string).getTime()) / 86_400_000, 0.5)) *
        30
      : 0;
  const projected = Math.max(avg, pace);
  return {
    projected,
    over: projected - limitGb,
    comparable: avg <= limitGb * 2,
  };
};
