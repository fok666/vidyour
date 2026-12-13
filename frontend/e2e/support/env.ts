import { mkdirSync } from 'node:fs';
import { resolve } from 'node:path';

// Shared paths and cost rules for the end-to-end suite. Every backend the suite
// starts gets the environment built here, so no run can reach a paid service:
// env vars beat the repo-root .env (which holds real keys), so every key the
// backend reads is blanked explicitly and the outbound proxy is a blackhole.

export const FRONTEND_ROOT = process.cwd();
export const SUPPORT_DIRECTORY = resolve(FRONTEND_ROOT, 'e2e/support');
export const REPOSITORY_ROOT = resolve(FRONTEND_ROOT, '..');
export const BACKEND_ROOT = resolve(REPOSITORY_ROOT, 'backend');
export const CACHE_DIRECTORY = resolve(FRONTEND_ROOT, 'node_modules/.cache/vidyour-playwright');
export const LOGS_DIRECTORY = resolve(CACHE_DIRECTORY, 'logs');
export const RUNS_DIRECTORY = resolve(CACHE_DIRECTORY, 'runs');

export const BACKEND_PORT = Number(process.env.E2E_BACKEND_PORT ?? 8000);
export const FRONTEND_PORT = Number(process.env.E2E_FRONTEND_PORT ?? 5173);
export const BACKEND_URL = `http://127.0.0.1:${BACKEND_PORT}`;
export const STUDIO_URL = `http://127.0.0.1:${FRONTEND_PORT}`;

// The guard: the default backend must never use a paid provider or a cloud store.
export const LOCAL_CAPABILITIES = { active_ai_provider: 'local', storage_backend: 'local' } as const;

// Removed from the process env so boto3 cannot pick up a profile or session.
const SCRUBBED_VARIABLES = ['AWS_PROFILE', 'AWS_SESSION_TOKEN'] as const;

const BLACKHOLE_PROXY = 'http://127.0.0.1:9';

// Keys that must be present but empty, so pydantic does not fall back to the repo .env.
const BLANKED_KEYS = [
  'GEMINI_API_KEY',
  'BEDROCK_MODEL_ID',
  'AWS_ACCESS_KEY_ID',
  'AWS_SECRET_ACCESS_KEY',
  'S3_BUCKET',
  'S3_ENDPOINT_URL',
  'JAMENDO_CLIENT_ID',
  'JAMENDO_CLIENT_SECRET',
  'FREESOUND_CLIENT_ID',
  'FREESOUND_API_KEY',
  'GOOGLE_CLIENT_ID',
  'GOOGLE_CLIENT_SECRET',
  'GOOGLE_REDIRECT_URI',
] as const;

/** Environment for a backend or Vite process started by the suite. */
export function costSafeEnvironment(overrides: Record<string, string> = {}, dataDir?: string): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = { ...process.env };
  for (const name of SCRUBBED_VARIABLES) delete env[name];
  for (const name of BLANKED_KEYS) env[name] = '';
  Object.assign(env, {
    AI_PROVIDER: 'local',
    HTTP_PROXY: BLACKHOLE_PROXY,
    HTTPS_PROXY: BLACKHOLE_PROXY,
    http_proxy: BLACKHOLE_PROXY,
    https_proxy: BLACKHOLE_PROXY,
    ALL_PROXY: BLACKHOLE_PROXY,
    NO_PROXY: 'localhost,127.0.0.1',
    no_proxy: 'localhost,127.0.0.1',
    TMPDIR: CACHE_DIRECTORY,
    TMP: CACHE_DIRECTORY,
    TEMP: CACHE_DIRECTORY,
  });
  if (dataDir) env.DATA_DIR = dataDir;
  Object.assign(env, overrides);
  assertNoPaidAccess(env);
  return env;
}

// Last line of defence: refuse to start any process that could reach a paid service.
// AWS and S3 must always be empty; a Gemini key is only tolerated with AI_PROVIDER=auto,
// which the suite uses solely to read capabilities and never to analyse.
function assertNoPaidAccess(env: NodeJS.ProcessEnv): void {
  const alwaysEmpty = ['AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY', 'S3_BUCKET', 'S3_ENDPOINT_URL', 'BEDROCK_MODEL_ID'];
  const set = alwaysEmpty.filter((name) => env[name] !== '');
  if (env.GEMINI_API_KEY !== '' && env.AI_PROVIDER !== 'auto') set.push('GEMINI_API_KEY');
  if (set.length) throw new Error(`Cost guard: refusing to start with ${set.join(', ')} set.`);
}

export function ensureDirectory(path: string): string {
  mkdirSync(path, { recursive: true });
  return path;
}
