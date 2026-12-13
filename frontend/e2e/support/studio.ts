import { expect, type Locator, type Page } from 'playwright/test';
import type { Stack } from './stack';
import type { Project, VidyourApi } from './api';

// Locators come from the studio's own ARIA labels and visible text (see
// frontend/src/components/*.tsx). Nothing here reads React state.

export const TIMEOUT_ANALYSIS = 120_000;
export const TIMEOUT_RENDER = 180_000;

/** Empties the backend and creates one project, optionally with a manual BPM. */
export async function createFreshProject(api: VidyourApi, options: { bpm?: number; name?: string } = {}): Promise<Project> {
  await api.resetProjects();
  const project = await api.createProject(options.name ?? 'Thin slice');
  if (options.bpm !== undefined) {
    const patched = await api.patchProject(project.id, { bpm: options.bpm });
    expect(patched.status).toBe(200);
  }
  return project;
}

/** Opens the studio on the backend's only project. */
export async function openStudio(page: Page, stack: Stack): Promise<void> {
  await page.goto(stack.studioUrl);
  await expect(studioToolbar(page)).toBeVisible();
  await expect(bpmInput(page)).toBeEnabled();
}

export function studioToolbar(page: Page): Locator {
  return page.getByRole('toolbar', { name: 'Studio toolbar' });
}

export function bpmInput(page: Page): Locator {
  return page.locator('label.top-toolbar__field').filter({ hasText: 'BPM' }).locator('input');
}

export function bpmRefusal(page: Page): Locator {
  return studioToolbar(page).getByRole('alert');
}

export function mediaPanel(page: Page): Locator {
  return page.getByRole('region', { name: 'Media & Audio Sources' });
}

export function partsBin(page: Page): Locator {
  return page.getByRole('region', { name: 'Detected parts' });
}

/** Rows of the "Detected Visual Clips" group only; audio sections are a separate group. */
export function partRows(page: Page): Locator {
  return partsBin(page)
    .locator('xpath=.//h3[normalize-space()="Detected Visual Clips"]/following-sibling::*[preceding-sibling::h3[1][normalize-space()="Detected Visual Clips"]]')
    .locator('li.parts-bin__item');
}


export function timelineClips(page: Page): Locator {
  return page.locator('[data-testid^="clip-"]');
}

export function clipInspector(page: Page): Locator {
  return page.getByRole('complementary', { name: 'Clip Inspector' });
}

export function analyzeButton(page: Page): Locator {
  return page.getByRole('button', { name: 'Analyze Resources' });
}

/** Uploads files through the media panel's file input, the way a person picks them. */
export async function uploadThroughPanel(page: Page, files: string[]): Promise<void> {
  await mediaPanel(page).locator('input[type="file"]').setInputFiles(files);
}

export async function commitBpmInUi(page: Page, value: string): Promise<void> {
  const input = bpmInput(page);
  await input.fill(value);
  await input.press('Enter');
}

/** Clicks Analyze and waits until the parts bin has been refreshed from the server. */
export async function analyzeInUi(page: Page, api: VidyourApi, projectId: string, expectedRows?: number): Promise<void> {
  const before = await api.parts(projectId);
  await analyzeButton(page).click();
  await expect
    .poll(async () => (await api.parts(projectId)).map((part) => part.id).join(',') !== before.map((part) => part.id).join(','), {
      timeout: TIMEOUT_ANALYSIS,
    })
    .toBe(true);
  if (expectedRows !== undefined) await expect(partRows(page)).toHaveCount(expectedRows);
}

/** Adds the candidate at `index` in the parts bin to the timeline with its "+ Add" button. */
export async function addPartToTimeline(page: Page, index: number): Promise<void> {
  await partRows(page).nth(index).getByRole('button', { name: /^Add / }).click();
}


/** Imports a built-in catalog track through the Audio Catalog dialog. */
export async function importCatalogTrackInUi(page: Page, title: string): Promise<void> {
  await page.getByRole('button', { name: 'Audio Catalog' }).click();
  const dialog = page.getByRole('dialog', { name: 'Audio Catalog' });
  // Search only the built-in CC0 provider: "All providers" would also query Jamendo and Freesound.
  await dialog.getByLabel('Provider').selectOption('builtin');
  await dialog.getByRole('button', { name: 'Search', exact: true }).click();
  const row = dialog.getByRole('list', { name: 'Audio catalog results' }).locator('li').filter({ hasText: title });
  await expect(row).toHaveCount(1);
  await row.getByRole('button', { name: 'Add', exact: true }).click();
  await expect(row.getByRole('button', { name: 'Added' })).toBeVisible({ timeout: 30_000 });
  await dialog.getByRole('button', { name: 'Close audio catalog' }).click();
  await expect(dialog).toBeHidden();
}
