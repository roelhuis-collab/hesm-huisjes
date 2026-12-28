/**
 * Default landing page, designed for iPad: what HESM does now, whether the
 * thermostat really follows it, and one override button.
 */

import { ChevronRight, Settings as SettingsIcon } from 'lucide-react';
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { OverrideSheet } from '../components/OverrideSheet';
import { CONTROL_LABELS, type LiveView, useLiveState } from '../hooks/useLiveState';
import { nl } from '../lib/format';

export default function Simple() {
  const { view, loading, isLive } = useLiveState();
  const [overrideOpen, setOverrideOpen] = useState(false);
  const [now, setNow] = useState(new Date());

  useEffect(() => {
    const id = setInterval(() => setNow(new Date()), 30_000);
    return () => clearInterval(id);
  }, []);

  return (
    <div className="flex min-h-screen flex-col bg-slate-950 text-slate-100">
      <header className="flex items-center justify-between px-8 py-6">
        <div className="flex items-center gap-3 text-xs text-slate-500">
          <div className={`h-1.5 w-1.5 rounded-full ${isLive ? 'bg-emerald-400' : 'bg-slate-600'}`} />
          {isLive ? 'actueel' : 'geen actuele data'}
        </div>
        <div className="flex items-center gap-6">
          <Link to="/advanced" className="text-sm text-slate-400 transition-colors hover:text-amber-400">
            Details
          </Link>
          <Link
            to="/settings"
            aria-label="Instellingen"
            className="text-slate-500 transition-colors hover:text-slate-200"
          >
            <SettingsIcon size={18} />
          </Link>
        </div>
      </header>

      <main className="flex flex-1 flex-col items-center justify-center px-8 py-12">
        <div className="w-full max-w-2xl text-center">
          {view && isLive ? (
            <Now view={view} />
          ) : (
            <p className="mb-12 text-3xl font-extralight text-slate-400 md:text-4xl">
              {loading
                ? 'Laden…'
                : view
                  ? `Laatste bericht van HESM: ${new Date(view.captured_at).toLocaleString('nl-NL')}.`
                  : 'HESM heeft nog niets gemeld.'}
            </p>
          )}

          <button
            onClick={() => setOverrideOpen(true)}
            className="mx-auto flex w-full max-w-md items-center justify-between rounded-2xl border border-slate-800 bg-slate-900 px-8 py-6 transition-all hover:border-amber-400/40 hover:bg-slate-800 active:scale-[0.98]"
          >
            <span className="text-base font-light">Tijdelijk overrulen</span>
            <ChevronRight className="text-slate-500" size={20} />
          </button>
        </div>
      </main>

      <footer className="px-8 py-6 text-center font-mono text-xs text-slate-600">
        {now.toLocaleTimeString('nl-NL', { hour: '2-digit', minute: '2-digit' })}
      </footer>

      <OverrideSheet open={overrideOpen} onClose={() => setOverrideOpen(false)} />
    </div>
  );
}

function Now({ view }: { view: LiveView }) {
  const { state, decision } = view;
  const applied = decision.status === 'applied';
  const saving = decision.estimated_savings_eur;

  return (
    <>
      <p className={`mb-6 text-sm ${applied ? 'text-emerald-400' : 'text-amber-300'}`}>
        {decision.status && CONTROL_LABELS[decision.status]}
      </p>
      <p className="mb-12 text-2xl font-extralight leading-snug tracking-tight md:text-4xl">
        {decision.reason}
      </p>
      <dl className="mx-auto mb-14 grid max-w-xl grid-cols-3 gap-6">
        <Figure
          label="Woonkamer"
          value={state.indoor_temp === null ? null : `${nl(state.indoor_temp, 1)}°`}
        />
        <Figure
          label="Stroom nu, per kWh"
          value={state.price_eur_kwh === null ? null : `€${nl(state.price_eur_kwh, 2)}`}
        />
        <Figure
          label={applied ? 'Geschatte besparing plan' : 'Zou besparen, geschat'}
          value={saving === null ? null : `€${nl(saving, 2)}`}
        />
      </dl>
    </>
  );
}

function Figure({ label, value }: { label: string; value: string | null }) {
  return (
    <div>
      <dt className="mb-2 text-xs text-slate-500">{label}</dt>
      <dd className={value ? 'font-mono text-3xl font-light tabular-nums' : 'text-sm text-slate-600'}>
        {value ?? 'geen meting'}
      </dd>
    </div>
  );
}
