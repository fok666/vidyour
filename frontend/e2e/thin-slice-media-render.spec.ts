import { test, expect, type Page } from 'playwright/test';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { VidyourApi, type MediaAsset } from './support/api';
import { fixtureMedia } from './support/fixtures';
import { audioClip, composition, frameHashes, probe, visualClip } from './support/media';
import { RUNS_DIRECTORY, ensureDirectory } from './support/env';
import { startStack, type Stack } from './support/stack';
import {
  createFreshProject,
  importCatalogTrackInUi,
  mediaPanel,
  openStudio,
  partRows,
  studioToolbar,
  timelineClips,
  TIMEOUT_ANALYSIS,
  TIMEOUT_RENDER,
  uploadThroughPanel,
  analyzeInUi,
} from './support/studio';

// Thin-slice R7 (stored transitions and speed are ignored by the render), R8 (asset delete),
// R9 (render length and frames), R10 (upload responsibility text, catalog license rule).

let stack: Stack;
let api: VidyourApi;

test.describe.configure({ mode: 'serial' });

test.beforeAll(async () => {
  stack = await startStack({ label: 'media' });
  api = new VidyourApi(stack.backendUrl);
});

test.afterAll(async () => {
  await stack?.stop();
});

/** Renders the project's stored composition and saves the local download to `path`. */
async function renderToFile(api: VidyourApi, projectId: string, path: string): Promise<string> {
  const job = await api.renderAndWait(projectId);
  expect(job.result).toMatchObject({ storage_backend: 'local' });
  return api.downloadRender(job.id, path);
}

function assetNamed(assets: MediaAsset[], filename: string): MediaAsset {
  const asset = assets.find((item) => item.filename === filename);
  if (!asset) throw new Error(`No asset ${filename}`);
  return asset;
}

async function renderFromStudio(page: Page): Promise<string> {
  await studioToolbar(page).getByRole('button', { name: 'Export', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Render & Export' });
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button', { name: 'Render & Export', exact: true }).click();
  await expect(page.locator('video.export-modal__video')).toBeVisible({ timeout: TIMEOUT_RENDER });
  const link = page.locator('a.export-modal__download');
  await expect(link).toHaveText('Download MP4');
  await expect(link).toHaveAttribute('href', /download=1/);
  const [download] = await Promise.all([page.waitForEvent('download', { timeout: 60_000 }), link.click()]);
  const directory = ensureDirectory(resolve(RUNS_DIRECTORY, 'downloads'));
  const path = resolve(mkdtempSync(resolve(directory, 'render-')), 'timeline.mp4');
  await download.saveAs(path);
  return path;
}

test('R10: the media panel upload area states the rights responsibility text', async ({ page }) => {
  await createFreshProject(api);
  await openStudio(page, stack);
  await expect(
    mediaPanel(page).getByText(
      'You are responsible for the rights to audio you upload. Only audio catalog tracks are checked for a CC0, public-domain or CC BY license.',
      { exact: true },
    ),
  ).toBeVisible();
});

test('R10: a built-in CC0 track is accepted from the audio catalog', async ({ page }) => {
  // The CC-BY refusal is tested in thin-slice-license.spec.ts, which serves a local CC-BY track.
  const project = await createFreshProject(api);
  await openStudio(page, stack);
  await importCatalogTrackInUi(page, 'Sunset Pulse');
  await expect(mediaPanel(page).getByRole('button', { name: 'Delete builtin-110.mp3' })).toBeVisible();
  const assets = await api.listMedia(project.id);
  expect(assetNamed(assets, 'builtin-110.mp3').source).toBe('audio_catalog');
});

test('R10: audio uploaded from disk is accepted without a license check', async ({ page }) => {
  const media = await fixtureMedia();
  const project = await createFreshProject(api);
  await openStudio(page, stack);
  await uploadThroughPanel(page, [media.tone]);
  await expect(mediaPanel(page).getByRole('button', { name: 'Delete tone.mp3' })).toBeVisible({ timeout: 60_000 });
  const asset = assetNamed(await api.listMedia(project.id), 'tone.mp3');
  expect(asset).toMatchObject({ kind: 'audio', source: 'upload' });
});

test('R8: deleting a used video returns the removed clip count and a stale composition save is refused', async () => {
  const media = await fixtureMedia();
  const project = await createFreshProject(api, { bpm: 120 });
  const walk = (await api.uploadFile(project.id, media.walk))[0];
  const wall = (await api.uploadFile(project.id, media.wall))[0];
  const stored = await api.putComposition(project.id, composition([
    visualClip('V-1', walk.id, 0, 2),
    visualClip('V-2', walk.id, 2, 2, 2),
    visualClip('V-3', wall.id, 4, 2),
  ], [], project.id));
  expect(stored.status).toBe(200);

  const deleted = await api.deleteMedia(walk.id);
  expect(deleted.status).toBe(200);
  expect(deleted.body).toEqual({ removed_clips: 2 });
  expect((await api.composition(project.id)).video_clips.map((clip) => clip.id)).toEqual(['V-3']);

  const stale = await api.putComposition(project.id, composition([
    visualClip('V-1', walk.id, 0, 2),
    visualClip('V-2', walk.id, 2, 2, 2),
    visualClip('V-3', wall.id, 4, 2),
  ], [], project.id));
  expect(stale.status).toBe(422);
  expect(stale.body).toEqual({ detail: 'Invalid composition' });
  expect((await api.composition(project.id)).video_clips.map((clip) => clip.id)).toEqual(['V-3']);
});

test('R8: deleting walk.mp4 in the studio removes its two clips and parts and says how many were removed', async ({ page }) => {
  const media = await fixtureMedia();
  const project = await createFreshProject(api, { bpm: 120 });
  const walk = (await api.uploadFile(project.id, media.walk))[0];
  const wall = (await api.uploadFile(project.id, media.wall))[0];
  await api.analyzeAndWait(project.id, TIMEOUT_ANALYSIS);
  await api.putComposition(project.id, composition([
    visualClip('V-1', walk.id, 0, 2),
    visualClip('V-2', walk.id, 2, 2, 2),
    visualClip('V-3', wall.id, 4, 2),
  ], [], project.id));

  await openStudio(page, stack);
  await expect(timelineClips(page)).toHaveCount(3);
  await expect(partRows(page)).toHaveCount(5);

  await mediaPanel(page).getByRole('button', { name: 'Delete walk.mp4' }).click();

  await expect(page.getByText('Removed "walk.mp4" and 2 timeline clips that used it.', { exact: true })).toBeVisible();
  await expect(timelineClips(page)).toHaveCount(1);
  await expect(partRows(page)).toHaveCount(1);
  await expect(partRows(page).first()).toContainText('No scene change or motion found');
  await expect.poll(async () => (await api.composition(project.id)).video_clips.map((clip) => clip.id)).toEqual(['V-3']);
});

test('R9: a 40-clip timeline with a longer song renders to an MP4 that ends at the last V1 clip', async ({ page }) => {
  const media = await fixtureMedia();
  const project = await createFreshProject(api);
  const walk = (await api.uploadFile(project.id, media.walk))[0];
  await api.importCatalogTrack(project.id, 'builtin-110');
  const song = assetNamed(await api.listMedia(project.id), 'builtin-110.mp3');

  const videoClips = Array.from({ length: 40 }, (_, index) => visualClip(`C-${index}`, walk.id, index * 0.37, 0.37, 0));
  const put = await api.putComposition(project.id, composition(videoClips, [audioClip('A-1', song.id, 0, 20)], project.id));
  expect(put.status).toBe(200);

  await openStudio(page, stack);
  const outputPath = await renderFromStudio(page);

  const jobs = await api.ok<{ kind: string; id: string; result: Record<string, any> }[]>('GET', `/api/projects/${project.id}/jobs`);
  const render = jobs.filter((job) => job.kind === 'render').at(-1);
  expect(render?.result).toMatchObject({ storage_backend: 'local', download_url: `/api/renders/${render?.id}/download` });

  const result = await probe(outputPath);
  const kinds = result.streams.map((stream) => `${stream.codec_type}:${stream.codec_name}`).sort();
  expect(kinds).toEqual(['audio:aac', 'video:h264']);
  const videoStream = result.streams.find((stream) => stream.codec_type === 'video')!;
  const audioStream = result.streams.find((stream) => stream.codec_type === 'audio')!;
  const end = 40 * 0.37;
  expect(Math.abs(result.containerDuration - end)).toBeLessThanOrEqual(0.1);
  expect(Math.abs((videoStream.duration ?? result.containerDuration) - end)).toBeLessThanOrEqual(0.1);
  expect(Math.abs((audioStream.duration ?? result.containerDuration) - end)).toBeLessThanOrEqual(0.1);
});

test('R7/R9: a stored crossfade and speed 2.0 render exactly like hard cuts at speed 1.0, so the render lasts 4.0 s', async () => {
  // The render's FFmpeg command is not exposed by the API, so the check is on its output: the decoded
  // frames of the stored crossfade + speed 2.0 composition must match, frame for frame, the same
  // composition stored with transition none and speed 1.0. Any xfade or speed change in the filter
  // graph would change the frames or the length.
  const media = await fixtureMedia();
  const project = await createFreshProject(api);
  const walk = (await api.uploadFile(project.id, media.walk))[0];
  const runDirectory = ensureDirectory(resolve(RUNS_DIRECTORY, `downloads/r7-${Date.now()}`));

  const put = await api.putComposition(project.id, composition([
    visualClip('V-1', walk.id, 0, 2, 0),
    visualClip('V-2', walk.id, 2, 2, 2, { transition_in: 'crossfade', transition_duration_sec: 0.5, speed: 2.0 }),
  ], [], project.id));
  expect(put.status).toBe(200);
  const stored = await renderToFile(api, project.id, resolve(runDirectory, 'stored.mp4'));

  const plain = await api.putComposition(project.id, composition([
    visualClip('V-1', walk.id, 0, 2, 0),
    visualClip('V-2', walk.id, 2, 2, 2, { transition_in: 'none', transition_duration_sec: 0, speed: 1.0 }),
  ], [], project.id));
  expect(plain.status).toBe(200);
  const hardCuts = await renderToFile(api, project.id, resolve(runDirectory, 'hard-cuts.mp4'));

  const result = await probe(stored);
  expect(Math.abs(result.containerDuration - 4.0)).toBeLessThanOrEqual(0.1);
  const frames = await frameHashes(stored);
  expect(frames.length).toBeGreaterThan(0);
  expect(frames).toEqual(await frameHashes(hardCuts));
});
