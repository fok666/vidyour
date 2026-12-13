import { test, expect } from 'playwright/test';
import { startStack, type Stack } from './support/stack';

// Smoke test: real Chromium reaches the real FastAPI capabilities endpoint through the Vite /api proxy.
// Runs under the same cost rules as the thin-slice suite (see support/env.ts).

let stack: Stack;

test.beforeAll(async () => {
  stack = await startStack({ label: 'live-backend' });
});

test.afterAll(async () => {
  await stack?.stop();
});

test('real Chromium reaches the real FastAPI capabilities endpoint through Vite /api proxy', async ({ page }) => {
  const capabilitiesResponsePromise = page.waitForResponse((response) =>
    response.url().endsWith('/api/config/capabilities'),
  );
  await page.goto(stack.studioUrl);
  const capabilitiesResponse = await capabilitiesResponsePromise;
  expect(capabilitiesResponse.status()).toBe(200);
  expect(await capabilitiesResponse.json()).toMatchObject({
    active_ai_provider: 'local',
    storage_backend: 'local',
  });
  await expect(page).toHaveTitle(/VidYour/);
  await expect(page.getByText('VidYour', { exact: true })).toBeVisible();
  await expect(page.getByText('Local Storage', { exact: true })).toBeVisible();
});
