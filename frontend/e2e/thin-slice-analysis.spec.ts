import { test, expect, type Page } from 'playwright/test';
import { VidyourApi, type Part } from './support/api';
import { fixtureMedia } from './support/fixtures';
import { startStack, type Stack } from './support/stack';
import {
  addPartToTimeline,
  analyzeInUi,
  clipInspector,
  createFreshProject,
  mediaPanel,
  openStudio,
  partRows,
  timelineClips,
  TIMEOUT_ANALYSIS,
  uploadThroughPanel,
} from './support/studio';

// Thin-slice R3 (local provider line), R4 and R23 (candidates), R5 (re-analysis), R7 (hard cuts).
// Fixtures: walk.mp4 has hard cuts at 3, 6, 9, 12, 15 and 18 s; wall.mp4 is static; pan.mp4 is one
// continuous shot with four motion bursts and no cut, used by the overlap test.

let stack: Stack;
let api: VidyourApi;

test.describe.configure({ mode: 'serial' });

test.beforeAll(async () => {
  stack = await startStack({ label: 'analysis' });
  api = new VidyourApi(stack.backendUrl);
});

test.afterAll(async () => {
  await stack?.stop();
});

function visualParts(parts: Part[]): Part[] {
  return parts.filter((part) => part.part_type === 'visual_clip');
}

async function uploadWalkInStudio(page: Page, filename: string, filePath: string): Promise<void> {
  await uploadThroughPanel(page, [filePath]);
  await expect(mediaPanel(page).getByRole('button', { name: `Delete ${filename}` })).toBeVisible({ timeout: 60_000 });
}

test('R3: on the local backend the AI panel names the built-in heuristic', async ({ page }) => {
  await createFreshProject(api, { bpm: 120 });
  await openStudio(page, stack);
  await expect(page.getByRole('region', { name: 'AI Analysis' }).locator('.ai-analysis-panel__provider')).toHaveText(
    'AI provider: heuristic',
  );
});

test('R4/R23: analysis of walk.mp4 offers four scene-change candidates, highest score first, with reasons and percentages', async ({ page }) => {
  const media = await fixtureMedia();
  const project = await createFreshProject(api, { bpm: 120 });
  await openStudio(page, stack);
  await uploadWalkInStudio(page, 'walk.mp4', media.walk);

  await analyzeInUi(page, api, project.id, 4);

  const parts = visualParts(await api.parts(project.id));
  expect(parts.map((part) => part.start_sec)).toEqual([15, 9, 18, 6]);
  expect(parts.map((part) => part.ai_reason)).toEqual([
    'Scene change at 15.0 s',
    'Scene change at 9.0 s',
    'Scene change at 18.0 s',
    'Scene change at 6.0 s',
  ]);
  expect(parts[0].score).toBeCloseTo(1, 2);
  // Scores vary with the ffmpeg build; the scout measured 0.644, 0.448 and 0.280 for the rest.
  expect(parts[1].score).toBeCloseTo(0.644, 1);
  expect(parts[2].score).toBeCloseTo(0.448, 1);
  expect(parts[3].score).toBeCloseTo(0.28, 1);
  for (const part of parts) {
    expect(part.beat_length).toBe(4);
    expect(part.end_sec - part.start_sec).toBeCloseTo(2.0, 2);
    expect(part.label).toBe('scene_change');
  }
  // Windows must not overlap.
  const starts = parts.map((part) => part.start_sec).sort((a, b) => a - b);
  for (let index = 1; index < starts.length; index += 1) {
    expect(starts[index] - starts[index - 1]).toBeGreaterThanOrEqual(2);
  }

  const rows = partRows(page);
  await expect(rows).toHaveCount(4);
  for (const [index, part] of parts.entries()) {
    await expect(rows.nth(index)).toContainText(part.ai_reason);
    await expect(rows.nth(index)).toContainText(`${Math.round(part.score * 100)}%`);
  }
});

test('R23: a continuous pan with four motion bursts offers four non-overlapping motion candidates, strongest first', async () => {
  const media = await fixtureMedia();
  const project = await createFreshProject(api, { bpm: 120 });
  await api.uploadFile(project.id, media.pan);

  await api.analyzeAndWait(project.id, TIMEOUT_ANALYSIS);

  const parts = visualParts(await api.parts(project.id));
  expect(parts).toHaveLength(4);
  expect(parts.map((part) => part.start_sec)).toEqual([9, 1, 13, 5]);
  expect(parts.map((part) => part.ai_reason)).toEqual(['Motion at 9.0 s', 'Motion at 1.0 s', 'Motion at 13.0 s', 'Motion at 5.0 s']);
  expect(parts[0].score).toBeCloseTo(1, 2);
  for (let index = 1; index < parts.length; index += 1) {
    expect(parts[index].score).toBeLessThan(1);
    expect(parts[index].score).toBeLessThanOrEqual(parts[index - 1].score);
  }
  for (const part of parts) {
    expect(part.label).toBe('motion');
    expect(part.beat_length).toBe(4);
    expect(part.end_sec - part.start_sec).toBeCloseTo(2.0, 2);
  }
  // No two kept windows may share a frame.
  for (let first = 0; first < parts.length; first += 1) {
    for (let second = first + 1; second < parts.length; second += 1) {
      const a = parts[first];
      const b = parts[second];
      expect(a.end_sec <= b.start_sec || b.end_sec <= a.start_sec, `${a.start_sec} and ${b.start_sec} overlap`).toBe(true);
    }
  }
});

test('R4/R23: re-running analysis on the same video gives the same candidates', async () => {
  const media = await fixtureMedia();
  const project = await createFreshProject(api, { bpm: 120 });
  await api.uploadFile(project.id, media.walk);

  const summary = (parts: Part[]) =>
    visualParts(parts).map((part) => ({
      start: part.start_sec,
      end: part.end_sec,
      beat: part.beat_length,
      reason: part.ai_reason,
      score: Math.round(part.score * 1000) / 1000,
    }));

  await api.analyzeAndWait(project.id, TIMEOUT_ANALYSIS);
  const first = summary(await api.parts(project.id));
  await api.analyzeAndWait(project.id, TIMEOUT_ANALYSIS);
  const second = summary(await api.parts(project.id));

  expect(first).toHaveLength(4);
  expect(second).toEqual(first);
});

test('R4: a static video gives one candidate with the reason "No scene change or motion found"', async ({ page }) => {
  const media = await fixtureMedia();
  const project = await createFreshProject(api, { bpm: 120 });
  await openStudio(page, stack);
  await uploadWalkInStudio(page, 'wall.mp4', media.wall);

  await analyzeInUi(page, api, project.id, 1);

  const [part] = visualParts(await api.parts(project.id));
  expect(part).toMatchObject({ start_sec: 0, ai_reason: 'No scene change or motion found' });
  expect(part.end_sec).toBeCloseTo(2, 2);
  expect(part.score).toBe(0);
  await expect(partRows(page).first()).toContainText('No scene change or motion found');
  await expect(partRows(page).first()).toContainText('0%');
});

test('R4: with no project BPM, analysis still runs and each part lasts 2.0 s with no beat count', async ({ page }) => {
  const media = await fixtureMedia();
  const project = await createFreshProject(api);
  expect(project.bpm).toBeNull();
  await openStudio(page, stack);
  await uploadWalkInStudio(page, 'walk.mp4', media.walk);

  await analyzeInUi(page, api, project.id);

  const parts = visualParts(await api.parts(project.id));
  expect(parts.length).toBeGreaterThan(0);
  for (const part of parts) {
    expect(part.beat_length).toBeNull();
    expect(part.end_sec - part.start_sec).toBeCloseTo(2.0, 2);
  }
  await expect(partRows(page).first()).toBeVisible();
  await expect(partRows(page).first().locator('.parts-bin__beats')).toHaveCount(0);
});

test('R4: a scene change 1 s before the end is clamped to 8.0-10.0 s and keeps the reason "Scene change at 8.0 s"', async () => {
  const media = await fixtureMedia();
  const project = await createFreshProject(api, { bpm: 120 });
  await api.uploadFile(project.id, media.endCut);

  await api.analyzeAndWait(project.id, TIMEOUT_ANALYSIS);

  const parts = visualParts(await api.parts(project.id));
  expect(parts).toHaveLength(1);
  expect(parts[0]).toMatchObject({ start_sec: 8, beat_length: 4, ai_reason: 'Scene change at 8.0 s' });
  expect(parts[0].end_sec).toBeCloseTo(10, 2);
});

test('R5: re-running analysis replaces the parts and leaves timeline clips unchanged', async ({ page }) => {
  const media = await fixtureMedia();
  const project = await createFreshProject(api, { bpm: 120 });
  await api.uploadFile(project.id, media.walk);
  await api.analyzeAndWait(project.id, TIMEOUT_ANALYSIS);
  const oldParts = visualParts(await api.parts(project.id));

  await openStudio(page, stack);
  await addPartToTimeline(page, 0);
  await expect(timelineClips(page)).toHaveCount(1);
  await expect.poll(async () => (await api.composition(project.id)).video_clips.length).toBe(1);
  const [before] = (await api.composition(project.id)).video_clips;
  expect(before.part_id).toBe(oldParts[0].id);

  await analyzeInUi(page, api, project.id, 4);

  const newParts = visualParts(await api.parts(project.id));
  const newIds = new Set(newParts.map((part) => part.id));
  for (const part of oldParts) expect(newIds.has(part.id)).toBe(false);

  const [after] = (await api.composition(project.id)).video_clips;
  expect(after).toMatchObject({
    start_sec: before.start_sec,
    duration_sec: before.duration_sec,
    trim_start_sec: before.trim_start_sec,
    part_id: before.part_id,
  });
});

test('R7: a new clip joins with a hard cut at speed 1.0, and the inspector offers no transition or speed control', async ({ page }) => {
  const media = await fixtureMedia();
  const project = await createFreshProject(api, { bpm: 120 });
  await api.uploadFile(project.id, media.walk);
  await api.analyzeAndWait(project.id, TIMEOUT_ANALYSIS);

  await openStudio(page, stack);
  await addPartToTimeline(page, 0);
  await expect.poll(async () => (await api.composition(project.id)).video_clips.length).toBe(1);
  const [clip] = (await api.composition(project.id)).video_clips;
  expect(clip).toMatchObject({ transition_in: 'none', transition_duration_sec: 0, speed: 1 });

  await page.getByTestId(`clip-${clip.id}`).click();
  const inspector = clipInspector(page);
  // The inspector has loaded when its Timing group is showing; the checks below then cover the whole panel.
  await expect(inspector.getByRole('group', { name: 'Timing' })).toBeVisible();
  await expect(inspector.getByText('Transition', { exact: true })).toHaveCount(0);
  await expect(inspector.getByText('Transition Duration (sec)', { exact: true })).toHaveCount(0);
  await expect(inspector.getByText('Speed (×)', { exact: true })).toHaveCount(0);
});
