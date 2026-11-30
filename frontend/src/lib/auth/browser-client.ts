const authRoot = "/api/v1/auth";

export class AuthError extends Error {
  constructor(public readonly status: number, public readonly code?: string, public readonly retryAfter?: number,
    public readonly detail?: string, public readonly requestId?: string, public readonly fieldErrors?: unknown) {
    super("Auth request failed");
  }
}

type CsrfContext = "pre_login" | "session";
let sessionCsrfToken: string | undefined;

export type EmailChallenge = { challengeId: string; expiresAt: string; resendAvailableAt: string };
export type AuthenticatorEnrollment = { secret: string; otpauthUri: string; expiresAt: string };
export const recoveryCodePattern = /^[A-Z2-7]{5}-[A-Z2-7]{5}$/;
export const testerInviteCodePattern = /^[A-Za-z0-9_-]{22}$/;

function isTimestamp(value: unknown): value is string {
  return typeof value === "string" && Number.isFinite(Date.parse(value));
}

export async function requestAccount(path: string, init?: RequestInit) {
  const response = await fetch(path, { ...init, cache: "no-store", mode: "same-origin", redirect: "error" });
  if (!response.ok) {
    const error = await response.json().catch(() => null);
    const retryAfter = Number(response.headers.get("Retry-After"));
    throw new AuthError(response.status, error?.code, Number.isSafeInteger(retryAfter) && retryAfter > 0 ? retryAfter : undefined,
      typeof error?.message === "string" ? error.message : undefined, response.headers.get("X-Request-ID") ?? undefined, error?.fieldErrors);
  }
  return response;
}

async function readCsrf(context?: CsrfContext) {
  const data = await (await requestAccount(`${authRoot}/csrf`)).json();
  if (typeof data?.csrfToken !== "string" || !data.csrfToken || !["pre_login", "session"].includes(data.context)) throw new AuthError(502);
  if (context && context !== data.context) throw new AuthError(context === "session" ? 401 : 409, "AUTH_CONTEXT_CHANGED");
  if (data.context === "session") sessionCsrfToken = data.csrfToken;
  else sessionCsrfToken = undefined;
  return data.csrfToken as string;
}

type AuthWrite = "otp/request" | "otp/verify" | "login/totp" | "login/recovery" | "login/tester" | "totp/enroll" | "totp/confirm" | "totp/recovery-codes" | "step-up" | "logout";

async function writeWithCsrf(path: string, method: "POST" | "PUT" | "DELETE", context?: CsrfContext, body?: object, signal?: AbortSignal, idempotencyKey?: string) {
  function send(token: string) {
    const headers = new Headers({ "X-CSRF-Token": token });
    if (body) headers.set("Content-Type", "application/json");
    if (idempotencyKey) headers.set("Idempotency-Key", idempotencyKey);
    return requestAccount(path, { method, headers, body: body ? JSON.stringify(body) : undefined, signal });
  }

  const cached = context === "session" ? sessionCsrfToken : undefined;
  const token = cached ?? await readCsrf(context);

  try {
    return await send(token);
  } catch (error) {
    if (!(error instanceof AuthError) || error.code !== "CSRF_FAILED") throw error;
    return send(await readCsrf(context));
  }
}

function postAuth(path: AuthWrite, context?: CsrfContext, body?: Record<string, string>) {
  return writeWithCsrf(`${authRoot}/${path}`, "POST", context, body);
}

export function writeAccount(path: string, method: "POST" | "PUT" | "DELETE", body?: object, signal?: AbortSignal, idempotencyKey?: string) {
  return writeWithCsrf(path, method, "session", body, signal, idempotencyKey);
}

export async function requestEmailCode(phone: string): Promise<EmailChallenge> {
  const response = await postAuth("otp/request", "pre_login", { phone: `+91${phone}`, channel: "email" });
  const data = await response.json();
  if (response.status !== 202 || typeof data?.challengeId !== "string" || !data.challengeId || data.channel !== "email" ||
      !isTimestamp(data.expiresAt) || !isTimestamp(data.resendAvailableAt)) throw new AuthError(502);
  return { challengeId: data.challengeId, expiresAt: data.expiresAt, resendAvailableAt: data.resendAvailableAt };
}

async function readSignedIn(response: Response) {
  const data = await response.json();
  if (typeof data?.csrfToken !== "string" || !data.csrfToken || typeof data?.user?.totpEnabled !== "boolean") throw new AuthError(502);
  sessionCsrfToken = data.csrfToken;
  return data.user.totpEnabled as boolean;
}

export async function verifyEmailCode(challengeId: string, code: string) {
  return readSignedIn(await postAuth("otp/verify", "pre_login", { challengeId, code }));
}

export async function signInWithAuthenticator(phone: string, code: string) {
  return readSignedIn(await postAuth("login/totp", "pre_login", { phone: `+91${phone}`, code }));
}

export async function signInWithRecoveryCode(phone: string, recoveryCode: string) {
  return readSignedIn(await postAuth("login/recovery", "pre_login", { phone: `+91${phone}`, recoveryCode }));
}

export async function signInWithTesterInvite(phone: string, inviteCode: string) {
  const data = await (await postAuth("login/tester", "pre_login", { phone: `+91${phone}`, inviteCode })).json();
  if (typeof data?.csrfToken !== "string" || !data.csrfToken || data?.user?.totpEnabled !== false ||
      data?.session?.access !== "tester" || data.session.stepUpUntil !== null || !isTimestamp(data.session.expiresAt)) {
    throw new AuthError(502);
  }
  sessionCsrfToken = data.csrfToken;
}

export async function enrollAuthenticator(): Promise<AuthenticatorEnrollment> {
  const data = await (await postAuth("totp/enroll", "session")).json();
  if (typeof data?.secret !== "string" || !/^[A-Z2-7]{16,128}$/.test(data.secret) || typeof data.otpauthUri !== "string" ||
      data.otpauthUri.length > 1024 || !isTimestamp(data.expiresAt)) throw new AuthError(502);
  try {
    const uri = new URL(data.otpauthUri);
    if (uri.protocol !== "otpauth:" || uri.hostname !== "totp" || uri.searchParams.get("secret") !== data.secret) throw new AuthError(502);
  } catch {
    throw new AuthError(502);
  }
  return { secret: data.secret, otpauthUri: data.otpauthUri, expiresAt: data.expiresAt };
}

export async function confirmAuthenticator(code: string) {
  const data = await (await postAuth("totp/confirm", "session", { code })).json();
  if (data?.totpEnabled !== true || !isTimestamp(data.stepUpUntil)) throw new AuthError(502);
}

export async function verifyAccountStepUp(code: string) {
  const data = await (await postAuth("step-up", "session", { code })).json();
  if (data?.totpEnabled !== true || !isTimestamp(data.stepUpUntil)) throw new AuthError(502);
  return data.stepUpUntil;
}

export async function generateRecoveryCodes(): Promise<string[]> {
  const data = await (await postAuth("totp/recovery-codes", "session")).json();
  const codes: unknown = data?.codes;
  if (!isTimestamp(data?.createdAt) || !Array.isArray(codes) || codes.length !== 10 ||
      !codes.every((value) => typeof value === "string" && recoveryCodePattern.test(value)) ||
      new Set(codes).size !== codes.length) throw new AuthError(502);
  return codes;
}

export function authRetryMessage(error: AuthError) {
  return error.retryAfter ? `Too many attempts. Try again in ${error.retryAfter} seconds.` : "Too many attempts. Try again later.";
}

export async function stagingSignOut() {
  try {
    const response = await postAuth("logout");
    if (response.status !== 204) throw new AuthError(502);
    sessionCsrfToken = undefined;
    window.location.replace("/login");
    return null;
  } catch {
    return "We couldn’t confirm sign-out. Try again.";
  }
}
