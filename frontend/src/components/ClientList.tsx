'use client';

import { useMemo, useState } from 'react';
import { useRouter } from 'next/navigation';
import { api, type AntennaOut, type Client } from '@/lib/api';
import {
  connectionState,
  daysUntilDate,
  debtState,
  forecast100,
  hasUnknownBalance,
  isUnlimited,
  isVeUsd,
  serviceState,
} from '@/lib/consumo';
import Donut from './Donut';

const gb = (value: number | null) => (value == null ? '—' : `${value.toFixed(1)} GB`);

const fmtDate = (iso: string) =>
  new Date(iso).toLocaleDateString('es-ES', { day: '2-digit', month: '2-digit', year: 'numeric' });

const money = (n: number) =>
  n.toLocaleString('es-ES', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

const daysSince = (iso: string) =>
  Math.floor((Date.now() - new Date(iso).getTime()) / 86_400_000);

const corteLabel = (iso: string) => {
  const d = daysUntilDate(iso);
  const date = fmtDate(iso);
  if (d === 0) return `Corte ${date} · hoy`;
  if (d === 1) return `Corte ${date} · mañana`;
  if (d > 1) return `Corte ${date} · en ${d} días`;
  return `Corte ${date} · hace ${Math.abs(d)} día(s)`;
};

const freshness = (iso: string | null) => {
  if (!iso) return 'sin actualizar';
  const h = (Date.now() - new Date(iso).getTime()) / 3_600_000;
  if (h < 1) return `actualizado hace ${Math.max(1, Math.round(h * 60))} min`;
  return `actualizado hace ${Math.round(h)} h`;
};

type Filter =
  | 'todas'
  | 'deben'
  | 'aldia'
  | 'revisar'
  | 'suspendidas'
  | 'pausadas'
  | 'corte';

// Suspendida = pago/suscripción suspendida. Pausada (standby) es otro estado.
const isSuspended = (c: Client) =>
  c.is_suspended || c.accounts.some((a) => a.antennas.some((t) => t.is_suspended));

const isPaused = (c: Client) =>
  c.accounts.some((a) => a.antennas.some((t) => t.is_standby));

const corte72h = (c: Client) =>
  c.accounts.some((a) => {
    if (!isVeUsd(a) || !a.cutoff_date) return false;
    const d = daysUntilDate(a.cutoff_date);
    return d >= 0 && d <= 3;
  });

const veCutoff = (c: Client) => {
  const dates = c.accounts
    .filter((a) => isVeUsd(a) && a.cutoff_date)
    .map((a) => a.cutoff_date as string)
    .sort();
  return dates[0] ?? null;
};

const owedByCurrency = (c: Client) => {
  const map = new Map<string, number>();
  for (const a of c.accounts) {
    if (isVeUsd(a) && (a.balance_due ?? 0) > 0) {
      const k = a.currency_code ?? '—';
      map.set(k, (map.get(k) ?? 0) + (a.balance_due ?? 0));
    }
  }
  return Array.from(map.entries());
};

// Los que cortan antes van primero; sin fecha, al final.
const dueKey = (c: Client) => {
  const iso = c.cutoff_date ?? c.next_due_date;
  return iso ? new Date(iso).getTime() : Infinity;
};

type Kind = 'todos' | 'residencial' | 'itinerante' | 'mixto' | 'espera';

const planKind = (plan: string | null) =>
  plan?.startsWith('Residencial') ? 'res' : plan?.startsWith('Itinerante') ? 'iti' : 'otro';

// Res = sólo residencial, Iti = sólo itinerante, Mixto = tiene de las dos (una sola
// tarjeta con sus cuentas juntas), En espera = pausadas/sin plan res-iti.
const kindOf = (c: Client): Kind => {
  const plans = c.accounts.flatMap((a) => a.antennas.map((t) => planKind(t.plan)));
  const res = plans.includes('res');
  const iti = plans.includes('iti');
  if (res && iti) return 'mixto';
  if (res) return 'residencial';
  if (iti) return 'itinerante';
  return 'espera';
};

// region_code vive en la cuenta; un cliente con cuentas en dos países sale en los dos.
const countriesOf = (c: Client) =>
  Array.from(new Set(c.accounts.map((a) => a.region_code).filter(Boolean) as string[]));

export default function ClientList({ clients }: { clients: Client[] }) {
  const [query, setQuery] = useState('');
  const [filter, setFilter] = useState<Filter>('todas');
  const [country, setCountry] = useState('VE');
  const [kind, setKind] = useState<Kind>('todos');
  const needle = query.trim().toLowerCase();

  const filtered = useMemo(() => {
    let list = clients;
    if (filter === 'deben') list = list.filter((c) => debtState(c) === 'debe');
    if (filter === 'aldia') list = list.filter((c) => debtState(c) === 'aldia');
    if (filter === 'revisar') list = list.filter((c) => debtState(c) === 'revisar');
    if (filter === 'suspendidas') list = list.filter(isSuspended);
    if (filter === 'pausadas') list = list.filter(isPaused);
    if (filter === 'corte') list = list.filter(corte72h);
    if (country !== 'todos') list = list.filter((c) => countriesOf(c).includes(country));
    if (kind !== 'todos') list = list.filter((c) => kindOf(c) === kind);
    if (['deben', 'aldia', 'revisar', 'corte'].includes(filter)) {
      list = [...list].sort((a, b) => dueKey(a) - dueKey(b));
    }
    if (!needle) return list;
    return list.filter(
      (c) =>
        c.client_name.toLowerCase().includes(needle) ||
        c.accounts.some(
          (a) =>
            a.account_number.toLowerCase().includes(needle) ||
            a.account_name.toLowerCase().includes(needle) ||
            a.antennas.some(
            (t) =>
              t.kit_number.toLowerCase().includes(needle) ||
              (t.custom_name ?? '').toLowerCase().includes(needle) ||
              (t.service_line_number ?? '').toLowerCase().includes(needle)
          )
        )
    );
  }, [clients, needle, filter, country, kind]);

  const chips: { key: Filter; label: string }[] = [
    { key: 'todas', label: `Todas (${clients.length})` },
    { key: 'deben', label: `Deben (${clients.filter((c) => debtState(c) === 'debe').length})` },
    { key: 'aldia', label: `Al día (${clients.filter((c) => debtState(c) === 'aldia').length})` },
    { key: 'revisar', label: `Revisar (${clients.filter((c) => debtState(c) === 'revisar').length})` },
    { key: 'suspendidas', label: `Suspendidas (${clients.filter(isSuspended).length})` },
    { key: 'pausadas', label: `Pausadas (${clients.filter(isPaused).length})` },
    { key: 'corte', label: `Corte <72h (${clients.filter(corte72h).length})` },
  ];

  const countryChips = [
    { key: 'todos', label: 'Todos' },
    ...Array.from(new Set(clients.flatMap(countriesOf)))
      .map((cc) => ({ key: cc, label: cc, n: clients.filter((c) => countriesOf(c).includes(cc)).length }))
      .sort((a, b) => b.n - a.n)
      .map(({ key, label, n }) => ({ key, label: `${label} (${n})` })),
  ];

  const kindChips: { key: Kind; label: string }[] = [
    { key: 'todos', label: 'Todos' },
    {
      key: 'residencial',
      label: `Residencial (${clients.filter((c) => kindOf(c) === 'residencial').length})`,
    },
    {
      key: 'itinerante',
      label: `Itinerante (${clients.filter((c) => kindOf(c) === 'itinerante').length})`,
    },
    { key: 'mixto', label: `Mixto (${clients.filter((c) => kindOf(c) === 'mixto').length})` },
    {
      key: 'espera',
      label: `En espera / pausadas (${clients.filter((c) => kindOf(c) === 'espera').length})`,
    },
  ];

  return (
    <div>
      <div className="flex flex-wrap items-center gap-2 mb-4">
        <input
          className="input max-w-md"
          placeholder="Buscar cliente, cuenta, kit o SL…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <ChipRow items={chips} value={filter} onChange={setFilter} />
      </div>

      <div className="flex flex-wrap items-center gap-2 mb-2">
        <span className="text-xs text-gray-500 uppercase tracking-wider w-10">País</span>
        <ChipRow items={countryChips} value={country} onChange={setCountry} />
      </div>

      <div className="flex flex-wrap items-center gap-2 mb-4">
        <span className="text-xs text-gray-500 uppercase tracking-wider w-10">Tipo</span>
        <ChipRow items={kindChips} value={kind} onChange={setKind} />
      </div>

      {filtered.length === 0 ? (
        <p className="text-gray-500 text-sm">Sin resultados.</p>
      ) : (
        <div className="space-y-6">
          {filtered.map((c) => (
            <ClientBlock key={c.client_name} client={c} />
          ))}
        </div>
      )}
    </div>
  );
}

function ChipRow<T extends string>({
  items,
  value,
  onChange,
}: {
  items: { key: T; label: string }[];
  value: T;
  onChange: (v: T) => void;
}) {
  return (
    <>
      {items.map((c) => (
        <button
          key={c.key}
          onClick={() => onChange(c.key)}
          className={`px-3 py-1.5 rounded-lg text-sm border ${
            value === c.key
              ? 'bg-accent-blue/20 border-accent-blue text-accent-blue'
              : 'border-dark-600 text-gray-400 hover:text-gray-200'
          }`}
        >
          {c.label}
        </button>
      ))}
    </>
  );
}

function ClientBlock({ client }: { client: Client }) {
  const antennas = client.accounts.reduce((n, a) => n + a.antennas.length, 0);
  const regions = Array.from(
    new Set(client.accounts.map((a) => a.region_code).filter(Boolean) as string[])
  );
  const g = client.gestion;
  const cutoff = veCutoff(client);

  return (
    <section className="card">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 mb-3">
        <h2 className="text-lg font-bold text-white">{client.client_name}</h2>
        {client.is_suspended && <span className="badge-offline">Suspendido</span>}
        {isPaused(client) && <span className="badge-degraded">Pausado</span>}
        {!g.is_administered && <span className="badge-degraded">Solo acceso</span>}
        {g.is_paid_by_us && <span className="badge-degraded">Paga Omar</span>}
        {debtState(client) === 'debe' &&
          owedByCurrency(client).map(([currency, amount]) => (
            <span key={currency} className="badge-offline">
              Debe {money(amount)} {currency}
            </span>
          ))}
        {debtState(client) === 'revisar' && <span className="badge-degraded">Revisar saldo</span>}
        {corte72h(client) && (
          <span className={debtState(client) === 'debe' ? 'badge-offline' : 'badge-degraded'}>
            Corte &lt;72h
          </span>
        )}
        <span className="text-xs text-gray-500">{antennas} antena(s)</span>
        {regions.length > 0 && (
          <span className="text-xs text-gray-500">País: {regions.join(' / ')}</span>
        )}
        {client.currencies.length > 0 && (
          <span className="text-xs text-gray-500">Monedas: {client.currencies.join(' / ')}</span>
        )}
        {cutoff && (
          <span
            className={`text-xs ${
              (debtState(client) === 'debe' && corte72h(client))
                ? 'text-red-400'
                : corte72h(client)
                  ? 'text-amber-400'
                  : 'text-gray-500'
            }`}
          >
            {corteLabel(cutoff)}
          </span>
        )}
      </div>

      <div className="space-y-4">
        {client.accounts.map((a) => (
          <div key={a.account_number}>
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-gray-400 mb-1">
              <span className="font-mono text-gray-300">{a.account_number}</span>
              {a.account_name !== client.client_name && <span>({a.account_name})</span>}
              {a.is_billing_suspended && <span className="text-red-400">Pago pendiente</span>}
              {isVeUsd(a) && a.cutoff_date && (
                <span
                  className={
                    (a.balance_due ?? 0) > 0
                      ? 'text-red-400'
                      : hasUnknownBalance(a)
                        ? 'text-amber-400'
                        : 'text-gray-400'
                  }
                >
                  {corteLabel(a.cutoff_date)}
                </span>
              )}
              {isVeUsd(a) && hasUnknownBalance(a) ? (
                <span className="text-amber-400" title={a.balance_error ?? undefined}>
                  Saldo: sin dato
                </span>
              ) : (
                <span
                  className={
                    isVeUsd(a) && (a.balance_due ?? 0) > 0
                      ? 'text-red-400'
                      : 'text-gray-400'
                  }
                >
                  Saldo: {a.balance_due == null ? '—' : `${money(a.balance_due)} ${a.currency_code ?? ''}`}
                </span>
              )}
              <span className="text-gray-500">{freshness(a.balance_synced_at)}</span>
              <VerifyButton accountNumber={a.account_number} />
            </div>

            <table className="w-full text-sm">
              <thead>
                <tr className="text-gray-500 text-xs uppercase tracking-wider">
                  <th className="text-left py-1 font-medium">Kit / Subscripción</th>
                  <th className="text-left py-1 font-medium">Modelo</th>
                  <th className="text-left py-1 font-medium">Plan</th>
                  <th className="text-right py-1 font-medium">Consumo (total)</th>
                  <th className="text-right py-1 font-medium">Ciclo</th>
                  <th className="text-left py-1 pl-4 font-medium">Servicio</th>
                  <th className="text-left py-1 pl-4 font-medium">Conexión</th>
                </tr>
              </thead>
              <tbody>
                {a.antennas.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="py-2 text-gray-600">
                      Sin antenas
                    </td>
                  </tr>
                ) : (
                  a.antennas.map((t) => <AntennaRow key={t.kit_number} antenna={t} />)
                )}
              </tbody>
            </table>
          </div>
        ))}
      </div>
    </section>
  );
}

function AntennaRow({ antenna }: { antenna: AntennaOut }) {
  const [cyclesOpen, setCyclesOpen] = useState(false);
  const hasCycles = antenna.cycles.length > 0;
  const forecast = forecast100(
    antenna.plan,
    antenna.cycles,
    antenna.data_cycle_gb,
    antenna.data_limit_gb
  );

  return (
    <>
      <tr className="border-t border-dark-600">
        <td className="py-1.5 font-mono text-gray-300">
          {antenna.kit_number}
          {antenna.service_line_number && (
            <div className="text-xs text-gray-500">{antenna.service_line_number}</div>
          )}
          {antenna.nickname && <div className="text-xs text-gray-500">✦ {antenna.nickname}</div>}
          <NameEditor antenna={antenna} />
        </td>
        <td className="py-1.5">{antenna.model}</td>
        <td className="py-1.5">
          {antenna.plan ?? '—'}
          {antenna.activation_date && (
            <div className="text-xs text-gray-500">
              Activa: {fmtDate(antenna.activation_date)} ({daysSince(antenna.activation_date)}d)
            </div>
          )}
          {antenna.transferable && (
            <div className="text-xs text-amber-400">&gt;90 días · transferible</div>
          )}
        </td>
        <td className="py-1.5 text-right">{gb(antenna.data_total_gb)}</td>
        <td className="py-1.5">
          <div className="flex items-center justify-end gap-2">
            <div className="text-right">
              <div className="text-gray-300">{gb(antenna.data_cycle_gb)}</div>
              <div className="text-xs text-gray-500">
                {isUnlimited(antenna.data_limit_gb) ? 'ilimitado' : `de ${gb(antenna.data_limit_gb)}`}
              </div>
              {forecast && (
                <div
                  className={`text-[11px] ${
                    !forecast.comparable
                      ? 'text-gray-500'
                      : forecast.over > 0
                        ? 'text-amber-400'
                        : 'text-gray-500'
                  }`}
                >
                  {forecast.comparable
                    ? `proyecta ~${Math.round(forecast.projected)} GB${
                        forecast.over > 0 ? ` (+${Math.round(forecast.over)})` : ''
                      }`
                    : 'historial no comparable'}
                </div>
              )}
              {hasCycles && (
                <button
                  onClick={() => setCyclesOpen((v) => !v)}
                  className="text-xs text-accent-blue hover:underline"
                >
                  ciclos ({antenna.cycles.length})
                </button>
              )}
            </div>
            <Donut consumed={antenna.data_cycle_gb} limit={antenna.data_limit_gb} size={42} />
          </div>
        </td>
        <td className="py-1.5 pl-4">
          <span
            className={
              serviceState(antenna) === 'suspended'
                ? 'badge-offline'
                : serviceState(antenna) === 'paused'
                  ? 'badge-degraded'
                  : 'badge-online'
            }
          >
            {serviceState(antenna) === 'suspended'
              ? 'Suspendida'
              : serviceState(antenna) === 'paused'
                ? 'Pausada'
                : 'Activa'}
          </span>
        </td>
        <td className="py-1.5 pl-4">
          <span
            className={
              connectionState(antenna) === 'offline'
                ? 'badge-offline'
                : connectionState(antenna) === 'online'
                  ? 'badge-online'
                  : 'badge-degraded'
            }
          >
            {connectionState(antenna) === 'offline'
              ? 'Apagada'
              : connectionState(antenna) === 'online'
                ? 'En línea'
                : 'Sin dato'}
          </span>
        </td>
      </tr>
      {cyclesOpen && hasCycles && (
        <tr className="bg-dark-800/40">
          <td colSpan={7} className="py-2">
            <table className="w-full text-xs">
              <thead>
                <tr className="text-gray-500 uppercase tracking-wider">
                  <th className="text-left py-0.5 font-medium">Desde</th>
                  <th className="text-left py-0.5 font-medium">Hasta</th>
                  <th className="text-right py-0.5 font-medium">Consumo</th>
                  <th className="text-right py-0.5 font-medium">Límite</th>
                </tr>
              </thead>
              <tbody>
                {antenna.cycles.map((c, i) => (
                  <tr key={i} className="text-gray-300">
                    <td className="py-0.5">{c.start ? fmtDate(c.start) : '—'}</td>
                    <td className="py-0.5">{c.end ? fmtDate(c.end) : 'abierto'}</td>
                    <td className="py-0.5 text-right">{gb(c.gb)}</td>
                    <td className="py-0.5 text-right">{c.limit_gb == null ? '—' : gb(c.limit_gb)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </td>
        </tr>
      )}
    </>
  );
}

function NameEditor({ antenna }: { antenna: AntennaOut }) {
  const [value, setValue] = useState(antenna.custom_name ?? '');
  const [status, setStatus] = useState<'idle' | 'saving' | 'saved' | 'error'>('idle');

  const save = async () => {
    if ((antenna.custom_name ?? '') === value.trim()) return;
    setStatus('saving');
    try {
      await api.renameAntenna(antenna.kit_number, value.trim());
      setStatus('saved');
    } catch {
      setStatus('error');
    }
  };

  return (
    <div className="mt-0.5 flex items-center gap-1 max-w-[14rem]">
      <input
        className="w-32 bg-dark-700 border border-dark-600 rounded px-1.5 py-0.5 text-xs text-gray-200 focus:border-accent-blue outline-none"
        placeholder="nombre propio…"
        value={value}
        onChange={(e) => {
          setValue(e.target.value);
          setStatus('idle');
        }}
        onBlur={save}
        onKeyDown={(e) => {
          if (e.key === 'Enter') (e.target as HTMLInputElement).blur();
        }}
      />
      {status === 'saving' && <span className="text-xs text-gray-500">…</span>}
      {status === 'saved' && <span className="text-xs text-green-400">✓</span>}
      {status === 'error' && <span className="text-xs text-red-400">!</span>}
    </div>
  );
}

function VerifyButton({ accountNumber }: { accountNumber: string }) {
  const router = useRouter();
  const [state, setState] = useState<'idle' | 'checking' | 'error'>('idle');

  const verify = async () => {
    setState('checking');
    try {
      await api.refreshBalance(accountNumber);
      router.refresh();
      setState('idle');
    } catch {
      setState('error');
    }
  };

  return (
    <button
      onClick={verify}
      disabled={state === 'checking'}
      className="text-xs text-accent-blue hover:underline disabled:text-gray-600"
      title="Consultar el saldo de esta cuenta en Starlink"
    >
      {state === 'checking' ? 'Verificando…' : state === 'error' ? 'Falló · reintentar' : 'Verificar'}
    </button>
  );
}
