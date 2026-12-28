/**
 * useLiveState — subscribes to ``live/current``, the one document the
 * optimizer overwrites every 15 minutes.
 *
 * ``null`` in ``state`` means "not measured" and must be shown as such.
 * ``isLive`` looks at when the optimizer captured the data, not at when the
 * browser received it, and turns false by itself when updates stop.
 */

import { doc, onSnapshot } from 'firebase/firestore';
import { useEffect, useState } from 'react';
import { db } from '../lib/firebase';

export interface SystemState {
  timestamp: string;
  pv_power: number | null;
  house_load: number | null;
  hp_power: number | null;
  boiler_temp: number | null;
  buffer_temp: number | null;
  indoor_temp: number | null;
  outdoor_temp: number | null;
  cop: number | null;
  grid_import: number | null;
  price_eur_kwh: number | null;
  indoor_setpoint: number | null;
  indoor_humidity: number | null;
}

export type ControlStatus =
  | 'applied'
  | 'advice_no_thermostat'
  | 'advice_disabled'
  | 'paused_manual'
  | 'off_by_user'
  | 'thermostat_not_heating'
  | 'write_failed';

export interface LiveDecision {
  tag: string;
  reason: string;
  setpoint_c: number | null;
  status: ControlStatus | null;
  estimated_savings_eur: number | null;
}

export interface HeatingSlot {
  start: string;
  price_eur_kwh: number;
  outdoor_c: number;
  setpoint_c: number;
  expected_indoor_c: number;
}

export interface SourceStatus {
  status: 'ok' | 'error' | 'not_connected';
  detail: string | null;
}

export interface LiveView {
  captured_at: string;
  state: SystemState;
  sources: Record<string, SourceStatus>;
  decision: LiveDecision;
  comfort_setpoint_c: number;
  indoor_assumed: boolean;
  slots: HeatingSlot[];
}

/** What the control status means for the house, in one line. */
export const CONTROL_LABELS: Record<ControlStatus, string> = {
  applied: 'HESM stuurt de thermostaat',
  advice_no_thermostat: 'Alleen advies: geen thermostaatdata',
  advice_disabled: 'Alleen advies: sturing staat uit',
  paused_manual: 'Gepauzeerd: thermostaat is met de hand verzet',
  off_by_user: 'Uitgezet: thermostaat volgt eigen schema',
  thermostat_not_heating: 'Thermostaat staat niet op verwarmen',
  write_failed: 'Sturen mislukt: thermostaat nam de opdracht niet aan',
};

const FRESHNESS_WINDOW_MS = 30 * 60 * 1000;

export function useLiveState(): { view: LiveView | null; loading: boolean; isLive: boolean } {
  const [view, setView] = useState<LiveView | null>(null);
  const [loading, setLoading] = useState(true);
  const [now, setNow] = useState(() => Date.now());

  useEffect(
    () =>
      onSnapshot(
        doc(db, 'live', 'current'),
        (snap) => {
          setView((snap.data() as LiveView | undefined) ?? null);
          setNow(Date.now());
          setLoading(false);
        },
        () => setLoading(false),
      ),
    [],
  );

  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 30_000);
    return () => clearInterval(id);
  }, []);

  const isLive = view !== null && now - Date.parse(view.captured_at) < FRESHNESS_WINDOW_MS;
  return { view, loading, isLive };
}
