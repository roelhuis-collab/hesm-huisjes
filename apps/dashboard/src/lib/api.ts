/**
 * Typed Cloud Run API client.
 *
 * Every call automatically attaches the current user's Firebase ID token
 * as ``Authorization: Bearer <token>``. The server rejects every call
 * without the ``owner`` claim.
 */

import { type User } from 'firebase/auth';
import { API_BASE_URL } from './firebase';

// ---------------------------------------------------------------------------
// Types — mirror the FastAPI server's JSON shapes
// ---------------------------------------------------------------------------

export type Strategy =
  | 'max_saving'
  | 'comfort_first'
  | 'max_self_consumption'
  | 'eco_green_hours'
  | 'custom';

export interface StrategyWeights {
  cost: number;
  comfort: number;
  self_consumption: number;
  renewable_share: number;
}

export interface TempBand {
  min_c: number;
  max_c: number;
}

export interface SystemLimits {
  floor_max_flow_c: number;
  bathroom_max_flow_c: number;
  radiator_max_flow_c: number;
  boiler_legionella_floor_c: number;
  boiler_max_c: number;
  living_room: TempBand;
  bedroom: TempBand;
  bathroom: TempBand;
  dompelaar_max_price_eur_kwh: number;
  dompelaar_only_with_pv_above_w: number;
  hp_min_run_minutes: number;
}

export interface Policy {
  limits: SystemLimits;
  strategy: Strategy;
  custom_weights: StrategyWeights | null;
  learning_enabled: boolean;
  overrides: Record<string, unknown>;
  comfort_setpoint_c: number;
  heating_control_enabled: boolean;
  updated_at: string;
}

export interface PolicyUpdate {
  strategy?: Strategy;
  custom_weights?: StrategyWeights;
  limits?: Partial<SystemLimits>;
  comfort_setpoint_c?: number;
  heating_control_enabled?: boolean;
}

export interface LearningRespondResponse {
  status: 'activated' | 'dismissed';
  count?: number;
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------


export class ApiError extends Error {
  status: number;
  body: unknown;
  constructor(status: number, body: unknown, msg: string) {
    super(msg);
    this.status = status;
    this.body = body;
  }
}

/** Readable message for the UI, preferring the server's own explanation. */
export function errorText(e: unknown): string {
  if (e instanceof ApiError) {
    const detail = (e.body as { detail?: unknown } | null)?.detail;
    if (typeof detail === 'string') return detail;
    const errors = (detail as { validation_errors?: string[] } | undefined)?.validation_errors;
    if (errors?.length) return errors.join('; ');
  }
  return e instanceof Error ? e.message : String(e);
}

async function request<T>(
  path: string,
  user: User | null,
  init: RequestInit = {},
): Promise<T> {
  const headers: Record<string, string> = {
    'content-type': 'application/json',
    ...(init.headers as Record<string, string> | undefined),
  };
  if (user) {
    headers.authorization = `Bearer ${await user.getIdToken()}`;
  }
  const res = await fetch(`${API_BASE_URL}${path}`, { ...init, headers });
  if (!res.ok) {
    const body = await res.text();
    let parsed: unknown = body;
    try {
      parsed = JSON.parse(body);
    } catch {
      // not JSON, keep raw text
    }
    throw new ApiError(res.status, parsed, `${res.status} on ${path}`);
  }
  // Some 204s have no body; only call .json() if we expect one.
  return (await res.json()) as T;
}

// ---------------------------------------------------------------------------
// Public surface
// ---------------------------------------------------------------------------

export async function getPolicy(user: User): Promise<Policy> {
  return request<Policy>('/policy', user);
}

export async function updatePolicy(
  user: User,
  update: PolicyUpdate,
): Promise<{ status: string; policy: Policy }> {
  return request('/policy', user, {
    method: 'PUT',
    body: JSON.stringify(update),
  });
}

export type OverrideKind = 'holiday' | 'guest_mode' | 'manual_off' | 'boost_heating';

export async function setOverride(user: User, kind: OverrideKind, hours: number): Promise<void> {
  await request('/override', user, {
    method: 'POST',
    body: JSON.stringify({ kind, duration_hours: hours }),
  });
}

export async function clearOverrides(user: User): Promise<void> {
  await request('/override', user, { method: 'DELETE' });
}

export async function respondToLearning(
  user: User,
  accepted: boolean,
): Promise<LearningRespondResponse> {
  return request<LearningRespondResponse>('/learning/respond', user, {
    method: 'POST',
    body: JSON.stringify({ accepted }),
  });
}
