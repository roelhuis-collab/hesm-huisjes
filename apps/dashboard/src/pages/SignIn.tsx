/**
 * SignIn — e-mail + password. Works inside an installed iOS PWA because
 * nothing redirects or pops up. The account is made with
 * ``apps/optimizer/scripts/create_owner.py``; there is no sign-up here.
 */

import { type FormEvent, useState } from 'react';
import { Navigate } from 'react-router-dom';
import { useAuth } from '../contexts/AuthContext';

const INPUT =
  'w-full rounded-lg border border-slate-800 bg-slate-900 px-4 py-3 text-base text-slate-100 outline-none focus:border-amber-400/60';

export default function SignIn() {
  const { user, loading, signInError, signIn } = useAuth();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);

  if (user) return <Navigate to="/" replace />;

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    await signIn(email.trim(), password);
    setBusy(false);
  }

  return (
    <div className="flex min-h-screen flex-col items-center justify-center px-8">
      <form onSubmit={submit} className="w-full max-w-sm space-y-4">
        <h1 className="mb-8 text-center text-3xl font-extralight tracking-tight">HESM</h1>
        <label className="block text-sm text-slate-400">
          E-mailadres
          <input
            type="email"
            autoComplete="username"
            required
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            className={`mt-1 ${INPUT}`}
          />
        </label>
        <label className="block text-sm text-slate-400">
          Wachtwoord
          <input
            type="password"
            autoComplete="current-password"
            required
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            className={`mt-1 ${INPUT}`}
          />
        </label>
        {signInError && (
          <p role="alert" className="text-sm text-rose-300">
            {signInError}
          </p>
        )}
        <button
          type="submit"
          disabled={busy || loading}
          className="w-full rounded-lg bg-amber-400 px-5 py-3 text-base font-medium text-slate-950 disabled:opacity-50"
        >
          {busy ? 'Inloggen…' : 'Inloggen'}
        </button>
      </form>
    </div>
  );
}
