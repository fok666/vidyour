import { spawn, type ChildProcess } from 'node:child_process';
import { createWriteStream, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { once } from 'node:events';
import { createConnection } from 'node:net';
import { resolve } from 'node:path';
import {
  BACKEND_PORT,
  SUPPORT_DIRECTORY,
  BACKEND_ROOT,
  BACKEND_URL,
  FRONTEND_PORT,
  FRONTEND_ROOT,
  LOCAL_CAPABILITIES,
  LOGS_DIRECTORY,
  RUNS_DIRECTORY,
  STUDIO_URL,
  costSafeEnvironment,
  ensureDirectory,
} from './env';

export interface Stack {
  readonly dataDir: string;
  readonly backendUrl: string;
  readonly studioUrl: string;
  stop(): Promise<void>;
}

export interface StackOptions {
  /** Short name used for log files, e.g. "bpm". */
  label: string;
  /** Overrides for the backend environment, e.g. AI_PROVIDER=gemini for the fallback notice. */
  backendEnv?: Record<string, string>;
  /** Expected capabilities. The default stack must report local AI and local storage. */
  expectCapabilities?: Record<string, unknown>;
  /**
   * Uvicorn factory to serve, e.g. "fixture_catalog_backend:create_app" from support/. The default
   * is the real application factory. A test-only factory may only add fixtures; it must not change app code.
   */
  backendFactory?: string;
}

function portIsOpen(port: number): Promise<boolean> {
  return new Promise((resolveOpen) => {
    const socket = createConnection({ host: '127.0.0.1', port });
    socket.once('connect', () => {
      socket.destroy();
      resolveOpen(true);
    });
    socket.once('error', () => resolveOpen(false));
  });
}

function startProcess(
  executable: string,
  args: string[],
  options: { cwd: string; env: NodeJS.ProcessEnv; logFile: string },
): ChildProcess {
  const log = createWriteStream(options.logFile, { flags: 'w' });
  // A detached child leads its own process group, so stop() can take down uvicorn and its workers.
  const child = spawn(executable, args, {
    cwd: options.cwd,
    env: options.env,
    stdio: ['ignore', 'pipe', 'pipe'],
    detached: true,
  });
  child.stdout?.pipe(log);
  child.stderr?.pipe(log);
  child.once('close', () => log.end());
  return child;
}

async function waitForHttp(url: string, child: ChildProcess, logFile: string): Promise<Response> {
  const deadline = Date.now() + 60_000;
  let lastError: unknown;
  while (Date.now() < deadline) {
    if (child.exitCode !== null) {
      throw new Error(`Server exited with code ${child.exitCode} before becoming ready:\n${readFileSync(logFile, 'utf8')}`);
    }
    try {
      const response = await fetch(url, { signal: AbortSignal.timeout(1_000) });
      if (response.ok) return response;
      lastError = new Error(`HTTP ${response.status}`);
    } catch (error) {
      lastError = error;
    }
    await new Promise((resolveDelay) => setTimeout(resolveDelay, 250));
  }
  throw new Error(`Server did not become ready at ${url}: ${String(lastError)}`);
}

async function stopGroup(child: ChildProcess | undefined): Promise<void> {
  if (!child || child.exitCode !== null || child.signalCode !== null || child.pid === undefined) return;
  const signal = (name: NodeJS.Signals) => {
    try {
      process.kill(-child.pid!, name);
    } catch {
      child.kill(name);
    }
  };
  signal('SIGTERM');
  await Promise.race([once(child, 'exit'), new Promise((resolveDelay) => setTimeout(resolveDelay, 5_000))]);
  if (child.exitCode === null && child.signalCode === null) {
    signal('SIGKILL');
    await once(child, 'exit');
  }
}

/**
 * Starts the real FastAPI backend and the real Vite dev server on the configured
 * ports, each run with its own DATA_DIR. The backend's capabilities are checked
 * before any test uses it.
 */
export async function startStack(options: StackOptions): Promise<Stack> {
  for (const port of [BACKEND_PORT, FRONTEND_PORT]) {
    if (await portIsOpen(port)) {
      throw new Error(`Port ${port} is already in use; stop the other process or pick another E2E_*_PORT.`);
    }
  }
  ensureDirectory(RUNS_DIRECTORY);
  ensureDirectory(LOGS_DIRECTORY);
  const dataDir = mkdtempSync(resolve(RUNS_DIRECTORY, `data-${options.label}-`));
  const backendLog = resolve(LOGS_DIRECTORY, `${options.label}-backend.log`);
  const frontendLog = resolve(LOGS_DIRECTORY, `${options.label}-frontend.log`);

  let backend: ChildProcess | undefined;
  let frontend: ChildProcess | undefined;
  const stop = async () => {
    await stopGroup(frontend);
    await stopGroup(backend);
    rmSync(dataDir, { recursive: true, force: true });
  };

  try {
    backend = startProcess(
      resolve(BACKEND_ROOT, '.venv/bin/python'),
      ['-m', 'uvicorn', '--factory', options.backendFactory ?? 'app.main:create_app', '--host', '127.0.0.1', '--port', String(BACKEND_PORT), '--log-level', 'warning'],
      {
        cwd: BACKEND_ROOT,
        env: costSafeEnvironment(
          options.backendFactory ? { PYTHONPATH: SUPPORT_DIRECTORY, ...options.backendEnv } : options.backendEnv,
          dataDir,
        ),
        logFile: backendLog,
      },
    );
    const response = await waitForHttp(`${BACKEND_URL}/api/config/capabilities`, backend, backendLog);
    const capabilities = (await response.json()) as Record<string, unknown>;
    const expected = options.expectCapabilities ?? LOCAL_CAPABILITIES;
    for (const [key, value] of Object.entries(expected)) {
      if (capabilities[key] !== value) {
        throw new Error(
          `Cost guard: backend "${options.label}" reports ${key}=${JSON.stringify(capabilities[key])}, expected ${JSON.stringify(value)}. Refusing to run.`,
        );
      }
    }

    // --bypass-lock: a studio dev server for this project on another port must not block the test server.
    frontend = startProcess(
      process.execPath,
      [resolve(FRONTEND_ROOT, 'node_modules/vite/bin/vite.js'), '--host', '127.0.0.1', '--port', String(FRONTEND_PORT), '--strictPort', '--bypass-lock'],
      {
        cwd: FRONTEND_ROOT,
        env: costSafeEnvironment({ E2E_BACKEND_PORT: String(BACKEND_PORT), NODE_OPTIONS: '--dns-result-order=ipv4first' }, dataDir),
        logFile: frontendLog,
      },
    );
    await waitForHttp(`${STUDIO_URL}/`, frontend, frontendLog);
  } catch (error) {
    await stop();
    throw error;
  }

  return { dataDir, backendUrl: BACKEND_URL, studioUrl: STUDIO_URL, stop };
}
