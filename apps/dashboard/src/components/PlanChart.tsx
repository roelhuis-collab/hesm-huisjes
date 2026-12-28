/**
 * PlanChart — the heating plan: all-in price per hour against the setpoint
 * and the temperature the model expects.
 */

import {
  Bar,
  CartesianGrid,
  ComposedChart,
  Legend,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { CONTROL_LABELS, useLiveState } from '../hooks/useLiveState';
import { nl } from '../lib/format';

export function PlanChart() {
  const { view, isLive } = useLiveState();
  const slots = view?.slots ?? [];
  const startTemp = view?.state.indoor_temp ?? view?.comfort_setpoint_c;
  const rows = slots.map((s, i) => ({
    label: new Date(s.start).toLocaleTimeString('nl-NL', { hour: '2-digit', minute: '2-digit' }),
    prijs: s.price_eur_kwh,
    setpoint: s.setpoint_c,
    // The model reports the end of each slot; the axis marks the start.
    verwacht: i === 0 ? startTemp : slots[i - 1].expected_indoor_c,
  }));
  const status = view?.decision.status;

  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900/50 p-5">
      <header className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-[10px] uppercase tracking-[0.25em] text-slate-500">Verwarmingsplan</h2>
        <span className="text-xs text-slate-500">
          {view && !isLive ? 'Verouderd plan' : status ? CONTROL_LABELS[status] : ''}
        </span>
      </header>

      {rows.length === 0 ? (
        <p className="py-6 text-center text-sm text-slate-500">
          {view ? view.decision.reason : 'Nog geen plan ontvangen.'}
        </p>
      ) : (
        <>
          <div className="h-64">
            <ResponsiveContainer width="100%" height="100%">
              <ComposedChart data={rows} margin={{ top: 8, right: 0, left: -8, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" vertical={false} />
                <XAxis dataKey="label" stroke="#64748b" fontSize={10} tickLine={false} />
                <YAxis
                  yAxisId="price"
                  stroke="#64748b"
                  fontSize={10}
                  tickLine={false}
                  tickFormatter={(v: number) => `€${nl(v, 2)}`}
                />
                <YAxis
                  yAxisId="temp"
                  orientation="right"
                  domain={['dataMin - 0.5', 'dataMax + 0.5']}
                  stroke="#64748b"
                  fontSize={10}
                  tickLine={false}
                  tickFormatter={(v: number) => `${nl(v, 1)}°`}
                />
                <Tooltip
                  contentStyle={{ background: '#0f172a', border: '1px solid #1e293b', fontSize: 12 }}
                  formatter={(value: number, name: string) =>
                    name === 'prijs' ? [`€${nl(value, 3)}/kWh`, name] : [`${nl(value, 1)} °C`, name]
                  }
                />
                <Legend wrapperStyle={{ fontSize: 11 }} />
                <Bar yAxisId="price" dataKey="prijs" fill="#475569" isAnimationActive={false} />
                <Line
                  yAxisId="temp"
                  type="stepAfter"
                  dataKey="setpoint"
                  stroke="#fbbf24"
                  strokeWidth={2}
                  dot={false}
                  isAnimationActive={false}
                />
                <Line
                  yAxisId="temp"
                  dataKey="verwacht"
                  stroke="#94a3b8"
                  strokeDasharray="4 3"
                  dot={false}
                  isAnimationActive={false}
                />
              </ComposedChart>
            </ResponsiveContainer>
          </div>
          <p className="mt-3 text-xs text-slate-500">
            Prijs is inclusief btw, energiebelasting en opslag. De verwachte temperatuur komt uit een
            geschat huismodel
            {view?.indoor_assumed && `, dat nu uitgaat van ${nl(view.comfort_setpoint_c, 1)} °C binnen`}.
          </p>
        </>
      )}
    </section>
  );
}
