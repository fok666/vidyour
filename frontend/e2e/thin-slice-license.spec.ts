import { test, expect } from 'playwright/test';
import { VidyourApi, type MediaAsset } from './support/api';
import { fixtureMedia } from './support/fixtures';
import { startStack, type Stack } from './support/stack';
import { createFreshProject } from './support/studio';

// Thin-slice R10 and D38 (catalog licence rule). The built-in catalog is CC0 only, so this file serves
// support/fixture_catalog_backend.py: the real app plus one local provider with CC BY, CC0 and BY-NC-SA tracks.
// No network call is made. One backend for this file; every test starts from an empty project list.

let stack: Stack;
let api: VidyourApi;

const REFUSAL = { detail: 'Only CC0, public-domain or CC BY audio can be used' };

test.describe.configure({ mode: 'serial' });

test.beforeAll(async () => {
  const media = await fixtureMedia();
  stack = await startStack({
    label: 'license',
    backendFactory: 'fixture_catalog_backend:create_app',
    backendEnv: { E2E_FIXTURE_AUDIO: media.tone },
  });
  api = new VidyourApi(stack.backendUrl);
});

test.afterAll(async () => {
  await stack?.stop();
});

test('R10: a catalog track under BY-NC-SA is refused with 422 and the project gets no asset', async () => {
  const project = await createFreshProject(api);
  const before: MediaAsset[] = await api.listMedia(project.id);

  const response = await api.importCatalogTrack(project.id, 'nc-track', 'fixture');

  expect(response.status).toBe(422);
  expect(response.body).toEqual(REFUSAL);
  const after = await api.listMedia(project.id);
  expect(after).toHaveLength(before.length);
  expect(after.some((asset) => asset.filename.startsWith('nc-track'))).toBe(false);
});

test('D38: a catalog track under CC BY is accepted and keeps its licence and attribution', async () => {
  const project = await createFreshProject(api);

  const response = await api.importCatalogTrack(project.id, 'cc-by-track', 'fixture');

  expect(response.status).toBe(200);
  const asset = (await api.listMedia(project.id)).find((item) => item.filename === 'cc-by-track.mp3');
  expect(asset).toMatchObject({
    kind: 'audio',
    source: 'audio_catalog',
    metadata: {
      license: 'https://creativecommons.org/licenses/by/4.0/',
      attribution: 'Fixture Artist',
    },
  });
});

test('D38: catalog search lists only CC0 and CC BY tracks', async () => {
  const tracks = await api.searchCatalog('', 'fixture');

  expect(tracks.map((track) => track.id).sort()).toEqual(['cc-by-track', 'cc0-track']);
});

test('R10: a catalog track under CC0 from the same provider is accepted and stored as an audio catalog asset', async () => {
  const project = await createFreshProject(api);

  const response = await api.importCatalogTrack(project.id, 'cc0-track', 'fixture');

  expect(response.status).toBe(200);
  const asset = (await api.listMedia(project.id)).find((item) => item.filename === 'cc0-track.mp3');
  expect(asset).toMatchObject({ kind: 'audio', source: 'audio_catalog' });
});
