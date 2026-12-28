/**
 * Auth context — e-mail/password, owner only.
 *
 * HESM can control the heating, so an anonymous session is no longer enough.
 * The server and the Firestore rules enforce the ``owner`` claim; the check
 * here only gives a clear message instead of an app full of errors.
 */

import {
  type User,
  browserLocalPersistence,
  onAuthStateChanged,
  setPersistence,
  signOut as fbSignOut,
  signInWithEmailAndPassword,
} from 'firebase/auth';
import { createContext, useContext, useEffect, useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import { auth } from '../lib/firebase';

interface AuthContextValue {
  user: User | null;
  loading: boolean;
  signInError: string | null;
  signIn: (email: string, password: string) => Promise<void>;
  signOut: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

function describeAuthError(err: unknown): string {
  const code = (err as { code?: string } | null)?.code;
  switch (code) {
    case 'auth/invalid-credential':
    case 'auth/wrong-password':
    case 'auth/user-not-found':
      return 'E-mailadres of wachtwoord klopt niet.';
    case 'auth/too-many-requests':
      return 'Te veel pogingen. Wacht even en probeer het opnieuw.';
    case 'auth/network-request-failed':
      return 'Geen verbinding. Controleer je internet.';
    case 'auth/operation-not-allowed':
      return 'Inloggen met wachtwoord staat nog uit in Firebase.';
    default:
      return `Inloggen mislukt (${code ?? String(err)}).`;
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  const [signInError, setSignInError] = useState<string | null>(null);

  useEffect(
    () =>
      onAuthStateChanged(auth, async (candidate) => {
        if (!candidate) {
          setUser(null);
          setLoading(false);
          return;
        }
        try {
          // Offline this uses the cached token, so the installed app still opens.
          const { claims } = await candidate.getIdTokenResult();
          if (claims.owner === true) {
            setUser(candidate);
            setSignInError(null);
          } else {
            // Also ends anonymous sessions left over from earlier versions.
            if (!candidate.isAnonymous) setSignInError('Dit account heeft geen toegang tot dit huis.');
            await fbSignOut(auth);
          }
        } catch (err) {
          setSignInError(describeAuthError(err));
        } finally {
          setLoading(false);
        }
      }),
    [],
  );

  const value = useMemo<AuthContextValue>(
    () => ({
      user,
      loading,
      signInError,
      signIn: async (email, password) => {
        setSignInError(null);
        try {
          await setPersistence(auth, browserLocalPersistence);
          await signInWithEmailAndPassword(auth, email, password);
        } catch (err) {
          setSignInError(describeAuthError(err));
        }
      },
      signOut: () => fbSignOut(auth),
    }),
    [user, loading, signInError],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error('useAuth must be used inside <AuthProvider>');
  }
  return ctx;
}
