import { test, expect } from 'playwright/test';
import { VidyourApi } from './support/api';
import { fixtureMedia } from './support/fixtures';
import { startStack, type Stack } from './support/stack';
import { createFreshProject, mediaPanel, openStudio, TIMEOUT_ANALYSIS, uploadThroughPanel } from './support/studio';

// Thin-slice R3: provider notice when the requested provider is not configured, and the
// provider name when AI_PROVIDER=auto. Each provider setting gets its own backend.
// The auto backend gets a placeholder key that is never used for a call: this file never
// starts analysis on it, so no Gemini request can be made.

test.describe.configure({ mode: 'serial' });

test.describe('requested provider is not configured (AI_PROVIDER=gemini, empty key)', () => {
  let stack: Stack;
  let api: VidyourApi;

  test.beforeAll(async () => {
    stack = await startStack({
      label: 'fallback',
      backendEnv: { AI_PROVIDER: 'gemini', GEMINI_API_KEY: '' },
      expectCapabilities: {
        requested_ai_provider: 'gemini',
        active_ai_provider: 'local',
        ai_fallback: true,
        storage_backend: 'local',
      },
    });
    api = new VidyourApi(stack.backendUrl);
  });

  test.afterAll(async () => {
    await stack?.stop();
  });

  test('R3: the capabilities report the fallback to the local heuristic', async () => {
    const capabilities = await api.ok('GET', '/api/config/capabilities');
    expect(capabilities).toMatchObject({
      requested_ai_provider: 'gemini',
      active_ai_provider: 'local',
      ai_fallback: true,
    });
  });

  test('R3: the AI panel shows the fallback notice instead of a provider line', async ({ page }) => {
    await api.resetProjects();
    await api.createProject('Fallback');
    await openStudio(page, stack);

    const panel = page.getByRole('region', { name: 'AI Analysis' });
    await expect(panel.locator('.ai-analysis-panel__provider')).toHaveText(
      'AI provider "gemini" is not configured. Using the built-in heuristic.',
    );
    await expect(panel.getByText('AI provider: heuristic')).toHaveCount(0);
  });

  test('R3: analysis with the unconfigured provider completes on the heuristic', async () => {
    const media = await fixtureMedia();
    const project = await createFreshProject(api, { bpm: 120 });
    await api.uploadFile(project.id, media.walk);

    const job = await api.analyzeAndWait(project.id, TIMEOUT_ANALYSIS);
    expect(job.status).toBe('completed');
    expect(job.result).toMatchObject({ ai_provider: 'local' });
  });
});

test.describe('auto provider with a key (AI_PROVIDER=auto)', () => {
  let stack: Stack;
  let api: VidyourApi;

  test.beforeAll(async () => {
    stack = await startStack({
      label: 'auto',
      backendEnv: { AI_PROVIDER: 'auto', GEMINI_API_KEY: 'e2e-placeholder-not-a-real-key' },
      expectCapabilities: {
        requested_ai_provider: 'auto',
        active_ai_provider: 'gemini',
        ai_fallback: false,
        storage_backend: 'local',
      },
    });
    api = new VidyourApi(stack.backendUrl);
  });

  test.afterAll(async () => {
    await stack?.stop();
  });

  test('R3: the AI panel names the provider it picked and shows no fallback notice', async ({ page }) => {
    // No analysis is started on this backend, so the placeholder key is never sent anywhere.
    await api.resetProjects();
    await api.createProject('Auto');
    await openStudio(page, stack);

    const panel = page.getByRole('region', { name: 'AI Analysis' });
    await expect(panel.locator('.ai-analysis-panel__provider')).toHaveText('AI provider: gemini (auto)');
    await expect(panel.getByText('is not configured', { exact: false })).toHaveCount(0);
    await expect(mediaPanel(page)).toBeVisible();
  });
});
