/**
 * OverrideSheet — temporary instructions that outrank the plan. The server
 * carries them out immediately and refuses the ones that would do nothing.
 * Hot water is not offered: HESM has no way to control it yet.
 */

import type { User } from 'firebase/auth';
import { CalendarOff, Flame, Play, Power, Users } from 'lucide-react';
import { useState } from 'react';
import { useAuth } from '../contexts/AuthContext';
import { type OverrideKind, clearOverrides, errorText, setOverride } from '../lib/api';

interface Props {
  open: boolean;
  onClose: () => void;
}

interface Option {
  kind: OverrideKind;
  label: string;
  hint: string;
  icon: typeof Power;
  hours: number;
}

const OPTIONS: Option[] = [
  {
    kind: 'boost_heating',
    label: 'Comfort-boost',
    hint: '1 °C warmer, 2 uur lang',
    icon: Flame,
    hours: 2,
  },
  {
    kind: 'guest_mode',
    label: 'Gasten-modus',
    hint: 'Nauwelijks verschuiven, 24 uur lang',
    icon: Users,
    hours: 24,
  },
  {
    kind: 'holiday',
    label: 'Vakantie',
    hint: 'Laagste temperatuur binnen je limieten, 7 dagen',
    icon: CalendarOff,
    hours: 24 * 7,
  },
  {
    kind: 'manual_off',
    label: 'HESM uit',
    hint: 'Thermostaat volgt eigen schema tot je hervat',
    icon: Power,
    hours: 0,
  },
];

export function OverrideSheet({ open, onClose }: Props) {
  const { user } = useAuth();
  const [busy, setBusy] = useState<OverrideKind | 'resume' | null>(null);
  const [error, setError] = useState<string | null>(null);

  if (!open) return null;

  async function send(kind: OverrideKind | 'resume', action: (u: User) => Promise<void>) {
    if (!user) return;
    setBusy(kind);
    setError(null);
    try {
      await action(user);
      onClose();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(null);
    }
  }

  return (
    <div
      className="fixed inset-0 z-40 flex items-end justify-center bg-black/50 backdrop-blur-sm"
      onClick={onClose}
    >
      <div
        className="w-full max-w-xl rounded-t-3xl border-t border-slate-800 bg-slate-950 p-6 pb-10 shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mb-4 flex items-center justify-between">
          <h2 className="text-lg font-light tracking-tight">Tijdelijk overrulen</h2>
          <button
            onClick={onClose}
            className="text-xs uppercase tracking-widest text-slate-500 hover:text-amber-400"
          >
            sluit
          </button>
        </div>

        <ul className="divide-y divide-slate-800">
          {OPTIONS.map((opt) => {
            const Icon = opt.icon;
            const isBusy = busy === opt.kind;
            return (
              <li key={opt.kind}>
                <button
                  disabled={busy !== null}
                  onClick={() => send(opt.kind, (u) => setOverride(u, opt.kind, opt.hours))}
                  className="
                    flex w-full items-center gap-4 px-2 py-4 text-left
                    transition-colors hover:bg-slate-900
                    disabled:opacity-50
                  "
                >
                  <Icon size={20} className="text-amber-400" />
                  <div className="flex-1">
                    <div className="text-sm">{opt.label}</div>
                    <div className="text-xs text-slate-500">{opt.hint}</div>
                  </div>
                  {isBusy && (
                    <span className="text-[10px] uppercase tracking-widest text-slate-400">
                      versturen…
                    </span>
                  )}
                </button>
              </li>
            );
          })}
          <li>
            <button
              disabled={busy !== null}
              onClick={() => send('resume', clearOverrides)}
              className="flex w-full items-center gap-4 px-2 py-4 text-left transition-colors hover:bg-slate-900 disabled:opacity-50"
            >
              <Play size={20} className="text-emerald-400" />
              <div className="flex-1">
                <div className="text-sm">Hervat het plan</div>
                <div className="text-xs text-slate-500">Beëindigt overrides en een handmatige pauze</div>
              </div>
            </button>
          </li>
        </ul>

        {error && (
          <p className="mt-4 rounded-md bg-rose-950/50 px-3 py-2 text-xs text-rose-300">
            {error}
          </p>
        )}
      </div>
    </div>
  );
}
