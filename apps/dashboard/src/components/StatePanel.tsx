/**
 * StatePanel — measured values only. Anything without a source reads
 * "geen meting" instead of a number.
 */

import { type SystemState, useLiveState } from '../hooks/useLiveState';
import { nl } from '../lib/format';

const METRICS: { key: keyof SystemState; label: string; unit: string; decimals: number }[] = [
  { key: 'indoor_temp', label: 'binnen', unit: '°C', decimals: 1 },
  { key: 'indoor_setpoint', label: 'thermostaat', unit: '°C', decimals: 1 },
  { key: 'outdoor_temp', label: 'buiten (verwacht)', unit: '°C', decimals: 1 },
  { key: 'price_eur_kwh', label: 'stroomprijs all-in', unit: '€/kWh', decimals: 3 },
  { key: 'grid_import', label: 'net', unit: 'W', decimals: 0 },
  { key: 'pv_power', label: 'zonnepanelen', unit: 'W', decimals: 0 },
  { key: 'hp_power', label: 'warmtepomp', unit: 'W', decimals: 0 },
  { key: 'boiler_temp', label: 'boiler', unit: '°C', decimals: 0 },
  { key: 'buffer_temp', label: 'buffer', unit: '°C', decimals: 0 },
];

export function StatePanel() {
  const { view, loading, isLive } = useLiveState();

  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900/50 p-5">
      <header className="mb-4 flex items-center justify-between">
        <h2 className="text-[10px] uppercase tracking-[0.25em] text-slate-500">Waardes nu</h2>
        {view && (
          <span className="flex items-center gap-2 text-xs text-slate-500">
            <span className={`h-1.5 w-1.5 rounded-full ${isLive ? 'bg-emerald-400' : 'bg-rose-400'}`} />
            {isLive ? 'actueel' : `verouderd, ${new Date(view.captured_at).toLocaleString('nl-NL')}`}
          </span>
        )}
      </header>
      {!view ? (
        <p className="text-sm text-slate-500">{loading ? 'Laden…' : 'De optimizer heeft nog niets gemeld.'}</p>
      ) : (
        <div className="grid grid-cols-2 gap-x-6 gap-y-4 sm:grid-cols-3">
          {METRICS.map(({ key, label, unit, decimals }) => {
            const value = view.state[key];
            return (
              <div key={key}>
                <div className="text-xs text-slate-500">{label}</div>
                {typeof value === 'number' ? (
                  <div className="mt-1 font-mono text-2xl tabular-nums text-amber-400">
                    {nl(value, decimals)}
                    <span className="ml-1 text-xs text-slate-500">{unit}</span>
                  </div>
                ) : (
                  <div className="mt-2 text-sm text-slate-600">geen meting</div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
