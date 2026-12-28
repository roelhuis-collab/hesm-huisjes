/**
 * Settings/Connectors — what the last optimizer cycle really got per source.
 */

import { AlertCircle, CheckCircle2, Circle } from 'lucide-react';
import { type SourceStatus, useLiveState } from '../../hooks/useLiveState';
import { SettingsLayout } from './Layout';

const ROWS: { key: string; label: string; desc: string }[] = [
  { key: 'energyzero', label: 'EnergyZero', desc: 'Stroomprijzen per kwartier.' },
  { key: 'openmeteo', label: 'Open-Meteo', desc: 'Weersvoorspelling.' },
  { key: 'resideo', label: 'Resideo thermostaat', desc: 'Binnentemperatuur lezen en verwarming sturen.' },
  { key: 'zonneplan', label: 'Zonneplan', desc: 'Netverbruik, zonnepanelen en je actuele tarief.' },
  { key: 'weheat', label: 'WeHeat', desc: 'Warmtepomp en boiler. Alleen uitlezen, niet sturen.' },
  { key: 'growatt', label: 'Growatt', desc: 'Zonnepanelen, als reserve voor Zonneplan.' },
  { key: 'homewizard', label: 'HomeWizard P1', desc: 'Slimme meter, als reserve voor Zonneplan.' },
  { key: 'shelly', label: 'Shelly dompelaar', desc: 'Nog niet ondersteund.' },
];

const LOOK: Record<SourceStatus['status'], { label: string; color: string; Icon: typeof Circle }> = {
  ok: { label: 'levert data', color: 'text-emerald-400', Icon: CheckCircle2 },
  error: { label: 'fout', color: 'text-rose-400', Icon: AlertCircle },
  not_connected: { label: 'niet gekoppeld', color: 'text-slate-500', Icon: Circle },
};

export default function Connectors() {
  const { view, loading, isLive } = useLiveState();

  return (
    <SettingsLayout title="Verbindingen">
      <p className="mb-8 max-w-prose text-sm text-slate-400">
        {loading
          ? 'Laden…'
          : !view
            ? 'De optimizer heeft nog niets gemeld.'
            : `Resultaat van de laatste ronde, ${new Date(view.captured_at).toLocaleString('nl-NL')}.${
                isLive ? '' : ' Dat is te lang geleden: de optimizer lijkt stil te staan.'
              }`}
      </p>
      {view && (
        <ul className="divide-y divide-slate-800 rounded-xl border border-slate-800 bg-slate-900/50">
          {ROWS.map(({ key, label, desc }) => {
            const source = view.sources[key] ?? { status: 'not_connected', detail: null };
            const { label: text, color, Icon } = LOOK[source.status];
            return (
              <li key={key} className="flex items-start gap-4 px-5 py-4">
                <Icon size={18} className={`mt-1 shrink-0 ${color}`} />
                <div className="flex-1">
                  <div className="flex items-center justify-between gap-3">
                    <span className="text-sm">{label}</span>
                    <span className={`text-xs ${color}`}>{text}</span>
                  </div>
                  <div className="mt-1 text-xs text-slate-500">
                    {desc}
                    {source.detail && ` (${source.detail})`}
                  </div>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </SettingsLayout>
  );
}
