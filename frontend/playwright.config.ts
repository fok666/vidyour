import { mkdirSync } from 'node:fs';
import { resolve } from 'node:path';

const cacheDirectory = resolve(process.cwd(), 'node_modules/.cache/vidyour-playwright');
mkdirSync(cacheDirectory, { recursive: true });
process.env.TMPDIR = cacheDirectory;
process.env.TMP = cacheDirectory;
process.env.TEMP = cacheDirectory;

// E2E_FRONTEND_PORT and E2E_BACKEND_PORT let two copies of the suite run at once.
const frontendPort = Number(process.env.E2E_FRONTEND_PORT ?? 5173);

const config = {
  testDir: './e2e',
  testMatch: /.*\.spec\.ts$/,
  outputDir: './node_modules/.cache/vidyour-playwright-results',
  reporter: 'list',
  workers: 1,
  fullyParallel: false,
  timeout: 240_000,
  expect: { timeout: 15_000 },
  use: {
    baseURL: `http://127.0.0.1:${frontendPort}`,
    trace: 'off',
    screenshot: 'off',
    video: 'off',
  },
};

export default config;
