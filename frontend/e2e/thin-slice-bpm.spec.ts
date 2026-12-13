import { test, expect } from 'playwright/test';
import { VidyourApi, type MediaAsset } from './support/api';
import { fixtureMedia } from './support/fixtures';
import { startStack, type Stack } from './support/stack';
import {
  addPartToTimeline,
  bpmInput,
  bpmRefusal,
  commitBpmInUi,
  createFreshProject,
  importCatalogTrackInUi,
  mediaPanel,
  openStudio,
  studioToolbar,
  timelineClips,
  TIMEOUT_ANALYSIS,
} from './support/studio';

// Thin-slice R1 (project BPM from audio) and R2 (manual BPM).
// One backend per file; every test starts from an empty project list.

let stack: Stack;
let api: VidyourApi;

test.describe.configure({ mode: 'serial' });

test.beforeAll(async () => {
  stack = await startStack({ label: 'bpm' });
  api = new VidyourApi(stack.backendUrl);
});

test.afterAll(async () => {
  await stack?.stop();
});

/** The asset imported from catalog track `trackId`; the server names it "<track id>.mp3". */
function importedTrack(assets: MediaAsset[], trackId: string): MediaAsset {
  const asset = assets.find((item) => item.filename === `${trackId}.mp3`);
  if (!asset) throw new Error(`No imported asset for ${trackId}`);
  return asset;
}

test('cost guard: the default backend requests and runs the local AI provider with local storage', async ({ page }) => {
  // requested_ai_provider catches a backend that reads AI_PROVIDER=auto from the repo .env.
  const capabilities = await api.ok<Record<string, unknown>>('GET', '/api/config/capabilities');
  expect(capabilities).toMatchObject({ requested_ai_provider: 'local', active_ai_provider: 'local', storage_backend: 'local' });

  await createFreshProject(api);
  await openStudio(page, stack);
  await expect(page.locator('ul[aria-label="Capabilities"]').getByText('Local Storage', { exact: true })).toBeVisible();
});

test('R1: a new project has no BPM and an empty BPM input', async ({ page }) => {
  const project = await createFreshProject(api);
  expect(project).toMatchObject({ bpm: null, bpm_manual: false });

  await openStudio(page, stack);
  await expect(bpmInput(page)).toHaveValue('');
});

test('R1: importing builtin-110 sets the project BPM to about 110 and the studio shows it', async ({ page }) => {
  const project = await createFreshProject(api);
  await openStudio(page, stack);

  await importCatalogTrackInUi(page, 'Sunset Pulse');

  await expect.poll(async () => (await api.getProject(project.id)).bpm, { timeout: 30_000 }).not.toBeNull();
  const stored = await api.getProject(project.id);
  expect(Math.abs((stored.bpm ?? 0) - 110)).toBeLessThanOrEqual(1.5);
  expect(stored.bpm_manual).toBe(false);
  await expect(bpmInput(page)).toHaveValue(String(stored.bpm));
});

test('R1: importing builtin-140 after builtin-110 leaves the project BPM unchanged', async () => {
  const project = await createFreshProject(api);
  expect((await api.importCatalogTrack(project.id, 'builtin-110')).status).toBe(200);
  const afterFirst = (await api.getProject(project.id)).bpm;
  expect(afterFirst).not.toBeNull();

  expect((await api.importCatalogTrack(project.id, 'builtin-140')).status).toBe(200);
  expect((await api.getProject(project.id)).bpm).toBe(afterFirst);
});

test('R1: deleting the builtin-110 asset resets the BPM to null, empties the input and removes the beat grid', async ({ page }) => {
  const project = await createFreshProject(api);
  await api.importCatalogTrack(project.id, 'builtin-110');
  await api.importCatalogTrack(project.id, 'builtin-140');
  const sunset = importedTrack(await api.listMedia(project.id), 'builtin-110');
  expect((await api.getProject(project.id)).bpm).not.toBeNull();

  await openStudio(page, stack);
  await expect(page.locator('.timeline-dock__tick').first()).toBeVisible({ timeout: 15_000 });

  await mediaPanel(page).getByRole('button', { name: `Delete ${sunset.filename}` }).click();

  await expect.poll(async () => (await api.getProject(project.id)).bpm).toBeNull();
  await expect(bpmInput(page)).toHaveValue('');
  await expect(page.locator('.timeline-dock__tick')).toHaveCount(0);
});

test('R1: after the BPM is reset, a part made at 110 BPM adds a clip of end minus start, trimmed at its start', async ({ page }) => {
  const media = await fixtureMedia();
  const project = await createFreshProject(api);
  await api.importCatalogTrack(project.id, 'builtin-110');
  await api.uploadFile(project.id, media.walk);
  await api.analyzeAndWait(project.id, TIMEOUT_ANALYSIS);
  // Importing the audio also stores "Audio energy section" parts; this test uses a visual candidate.
  const part = (await api.parts(project.id)).find((item) => item.part_type === 'visual_clip');
  expect(part).toBeDefined();
  const partLength = part!.end_sec - part!.start_sec;
  expect(partLength).toBeCloseTo((4 * 60) / 110, 1);

  const sunset = importedTrack(await api.listMedia(project.id), 'builtin-110');
  expect((await api.deleteMedia(sunset.id)).status).toBe(200);
  expect(await api.getProject(project.id)).toMatchObject({ bpm: null });

  await openStudio(page, stack);
  await addPartToTimeline(page, 0);
  await expect(timelineClips(page)).toHaveCount(1);
  await expect.poll(async () => (await api.composition(project.id)).video_clips.length).toBe(1);
  const [clip] = (await api.composition(project.id)).video_clips;
  expect(clip.part_id).toBe(part!.id);
  expect(clip.duration_sec).toBeCloseTo(partLength, 2);
  expect(clip.trim_start_sec).toBeCloseTo(part!.start_sec, 2);
});

test('R2: a manual BPM of 300 is accepted and stored with bpm_manual true', async () => {
  const project = await createFreshProject(api, { bpm: 110.2 });
  const response = await api.patchProject(project.id, { bpm: 300 });
  expect(response.status).toBe(200);
  expect(response.body).toMatchObject({ bpm: 300, bpm_manual: true });
});

test('R2: a BPM of 29.9, 300.1, 301, 310 or null is refused with 422 and the stored BPM stays', async () => {
  const project = await createFreshProject(api, { bpm: 110.2 });

  for (const value of [29.9, 300.1, 301, 310, null]) {
    const response = await api.patchProject(project.id, { bpm: value });
    expect(response.status).toBe(422);
    expect(response.body).toEqual({ detail: 'BPM must be between 30 and 300' });
  }
  expect((await api.getProject(project.id)).bpm).toBe(110.2);
});

test('R2: committing 29.9 in the studio returns the input to 110.2 and shows the server message', async ({ page }) => {
  await createFreshProject(api, { bpm: 110.2 });
  await openStudio(page, stack);
  await expect(bpmInput(page)).toHaveValue('110.2');

  await commitBpmInUi(page, '29.9');

  await expect(bpmInput(page)).toHaveValue('110.2');
  await expect(bpmRefusal(page)).toHaveText('BPM must be between 30 and 300');
  await expect(studioToolbar(page).getByText('BPM must be between 30 and 300', { exact: true })).toBeVisible();
});

test('R2: a manual BPM of 90 is kept when builtin-110 is imported later', async ({ page }) => {
  const project = await createFreshProject(api);
  await openStudio(page, stack);

  await commitBpmInUi(page, '90');
  await expect.poll(async () => (await api.getProject(project.id)).bpm).toBe(90);

  expect((await api.importCatalogTrack(project.id, 'builtin-110')).status).toBe(200);
  expect(await api.getProject(project.id)).toMatchObject({ bpm: 90, bpm_manual: true });
  await expect(bpmInput(page)).toHaveValue('90');
});

test('R2: a manual BPM survives a later analysis and deleting the audio asset that set the BPM', async () => {
  const media = await fixtureMedia();
  const project = await createFreshProject(api);
  await api.importCatalogTrack(project.id, 'builtin-110');
  const sunset = importedTrack(await api.listMedia(project.id), 'builtin-110');
  expect((await api.getProject(project.id)).bpm).not.toBeNull();
  expect((await api.patchProject(project.id, { bpm: 90 })).status).toBe(200);
  await api.uploadFile(project.id, media.walk);

  await api.analyzeAndWait(project.id, TIMEOUT_ANALYSIS);
  expect(await api.getProject(project.id)).toMatchObject({ bpm: 90, bpm_manual: true });

  expect((await api.deleteMedia(sunset.id)).status).toBe(200);
  expect(await api.getProject(project.id)).toMatchObject({ bpm: 90, bpm_manual: true });
});
