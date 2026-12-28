/**
 * Settings/Heating — comfort temperature and the master switch that lets
 * HESM write to the thermostat.
 */

import { useEffect, useState } from 'react';
import { useAuth } from '../../contexts/AuthContext';
import { CONTROL_LABELS, useLiveState } from '../../hooks/useLiveState';
import { type Policy, type PolicyUpdate, errorText, getPolicy, updatePolicy } from '../../lib/api';
import { nl } from '../../lib/format';
import { SettingsLayout } from './Layout';

export default function Heating() {
  const { user } = useAuth();
  const { view } = useLiveState();
  const [policy, setPolicy] = useState<Policy | null>(null);
  const [comfort, setComfort] = useState(20.5);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!user) return;
    getPolicy(user)
      .then((p) => {
        setPolicy(p);
        setComfort(p.comfort_setpoint_c);
      })
      .catch((e: unknown) => setError(errorText(e)));
  }, [user]);

  async function save(update: PolicyUpdate) {
    if (!user) return;
    setBusy(true);
    setError(null);
    try {
      setPolicy((await updatePolicy(user, update)).policy);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  const connected = view?.sources.resideo?.status === 'ok';
  const enabled = policy?.heating_control_enabled ?? false;
  const band = policy?.limits.living_room;
  const status = view?.decision.status;

  return (
    <SettingsLayout title="Verwarming">
      {error && (
        <p role="alert" className="mb-6 rounded-md bg-rose-950/40 px-3 py-2 text-sm text-rose-300">
          {error}
        </p>
      )}
      {!policy ? (
        !error && <p className="text-sm text-slate-500">Laden…</p>
      ) : (
        <div className="space-y-6">
          <section className="rounded-xl border border-slate-800 bg-slate-900/50 p-5">
            <div className="flex items-center justify-between gap-6">
              <div>
                <h2 className="text-base">HESM stuurt de thermostaat</h2>
                <p className="mt-1 text-sm text-slate-400">
                  {connected
                    ? 'Uit betekent: alleen advies. Stopt HESM, dan volgt de thermostaat na uiterlijk 75 minuten weer zijn eigen schema.'
                    : 'De thermostaat is nog niet gekoppeld, dus HESM geeft alleen advies.'}
                </p>
              </div>
              <button
                type="button"
                role="switch"
                aria-checked={enabled}
                aria-label="HESM stuurt de thermostaat"
                disabled={busy || (!connected && !enabled)}
                onClick={() => save({ heating_control_enabled: !enabled })}
                className={`relative h-8 w-14 shrink-0 rounded-full transition-colors disabled:opacity-40 ${
                  enabled ? 'bg-amber-400' : 'bg-slate-700'
                }`}
              >
                <span
                  className={`absolute top-1 h-6 w-6 rounded-full bg-slate-950 transition-all ${
                    enabled ? 'left-7' : 'left-1'
                  }`}
                />
              </button>
            </div>
            {status && <p className="mt-4 text-sm text-amber-300">{CONTROL_LABELS[status]}</p>}
          </section>

          <section className="rounded-xl border border-slate-800 bg-slate-900/50 p-5">
            <h2 className="text-base">Normale temperatuur</h2>
            <p className="mt-1 text-sm text-slate-400">
              HESM verschuift hieromheen, hooguit 1,5 °C, en altijd tussen {nl(policy.limits.living_room.min_c, 1)} en{' '}
              {nl(policy.limits.living_room.max_c, 1)} °C. Die grenzen stel je in bij Limieten.
            </p>
            <div className="mt-4 flex items-center gap-4">
              <input
                type="range"
                aria-label="Normale temperatuur"
                min={band?.min_c}
                max={band?.max_c}
                step={0.5}
                value={comfort}
                onChange={(e) => setComfort(Number.parseFloat(e.target.value))}
                className="flex-1 accent-amber-400"
              />
              <span className="w-20 text-right font-mono tabular-nums text-amber-400">
                {nl(comfort, 1)} °C
              </span>
              <button
                type="button"
                disabled={busy || comfort === policy.comfort_setpoint_c}
                onClick={() => save({ comfort_setpoint_c: comfort })}
                className="rounded-lg bg-amber-400 px-4 py-2 text-sm font-medium text-slate-950 disabled:bg-slate-800 disabled:text-slate-500"
              >
                Opslaan
              </button>
            </div>
          </section>
        </div>
      )}
    </SettingsLayout>
  );
}
