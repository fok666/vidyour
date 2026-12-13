import '@testing-library/jest-dom/vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import App from '../App';
import { useStudioStore } from '../store/useStudioStore';
import type {
  Capabilities,
  Composition,
  DetectedPart,
  MediaAsset,
  Project,
  TimelineVisualClip,
} from '../types/studio';

// Slice 2 in the whole studio: the real App, store and every component, with only fetch faked
// (a route table that records every request) and the 500 ms autosave driven by fake timers.

const timestamp = '2026-12-01T00:00:00Z';
const PROJECT_ID = 'project-demo';
const BASE = `/api/projects/${PROJECT_ID}`;

function makeCapabilities(overrides: Partial<Capabilities>): Capabilities {
  return {
    google_photos: false,
    gemini: false,
    bedrock: false,
    jamendo: false,
    freesound: false,
    s3: false,
    active_ai_provider: 'local',
    storage_backend: 'local',
    ...overrides,
  };
}

function makeProject(bpm: number | null): Project {
  return {
    id: PROJECT_ID,
    name: 'Demo',
    bpm,
    beat_offset_sec: 0,
    resolution_w: 1280,
    resolution_h: 720,
    fps: 30,
    ai_context: '',
    result_target: 'perfect_loop',
    suggested_sequence: [],
    created_at: timestamp,
    updated_at: timestamp,
  };
}

function makeAsset(id: string, filename: string): MediaAsset {
  return {
    id,
    project_id: PROJECT_ID,
    kind: 'video',
    source: 'upload',
    filename,
    local_path: `assets/${filename}`,
    duration_sec: 10,
    has_audio: true,
    metadata: {},
    created_at: timestamp,
  };
}

function makePart(id: string, assetId: string, label: string): DetectedPart {
  return {
    id,
    project_id: PROJECT_ID,
    asset_id: assetId,
    part_type: 'visual_clip',
    start_sec: 1,
    end_sec: 3,
    beat_length: 4,
    label,
    score: 0.8,
    ai_reason: 'A steady shot',
    suggested_effect: 'none',
    created_at: timestamp,
  };
}

function makeClip(id: string, assetId: string, startSec: number): TimelineVisualClip {
  return {
    id,
    asset_id: assetId,
    part_id: null,
    kind: 'video',
    start_sec: startSec,
    duration_sec: 2,
    trim_start_sec: 0,
    speed: 1,
    transition_in: 'none',
    transition_duration_sec: 0,
    ken_burns: 'none',
    color_preset: 'original',
    volume: 1,
    muted: false,
    fade_in_sec: 0,
    fade_out_sec: 0,
  };
}

const walk = makeAsset('asset-walk', 'walk.mp4');
const beach = makeAsset('asset-beach', 'beach.mp4');
const city = makeAsset('asset-city', 'city.mp4');

interface Request {
  url: string;
  method: string;
  body?: string;
}

let capabilities: Capabilities;
let project: Project;
let assets: MediaAsset[];
let parts: DetectedPart[];
let composition: Composition;
let removedClips = 0;
const requests: Request[] = [];

function jsonResponse(data: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: 'OK',
    text: async () => JSON.stringify(data),
  } as Response;
}

function seed(options: {
  capabilities?: Partial<Capabilities>;
  bpm?: number | null;
  assets: MediaAsset[];
  parts?: DetectedPart[];
  clips?: TimelineVisualClip[];
}) {
  capabilities = makeCapabilities(options.capabilities ?? {});
  project = makeProject(options.bpm ?? null);
  assets = options.assets;
  parts = options.parts ?? [];
  composition = {
    project_id: PROJECT_ID,
    snap_subdivision: 'beat',
    video_clips: options.clips ?? [],
    audio_clips: [],
    updated_at: timestamp,
  };
}

function installFakeFetch() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
      const url = String(input);
      const method = init.method ?? 'GET';
      requests.push({ url, method, body: typeof init.body === 'string' ? init.body : undefined });

      if (url === '/api/config/capabilities') return jsonResponse(capabilities);
      if (url === '/api/projects' && method === 'GET') return jsonResponse([project]);
      if (url === BASE && method === 'GET') return jsonResponse(project);
      if (url === `${BASE}/media` && method === 'GET') return jsonResponse(assets);
      if (url === `${BASE}/parts` && method === 'GET') return jsonResponse(parts);
      if (url === `${BASE}/composition` && method === 'GET') return jsonResponse(composition);
      if (url === `${BASE}/composition` && method === 'PUT') {
        composition = JSON.parse(String(init.body)) as Composition;
        return jsonResponse(composition);
      }
      if (/^\/api\/media\/[^/]+$/.test(url) && method === 'DELETE') {
        return jsonResponse({ removed_clips: removedClips });
      }
      return jsonResponse({ detail: `Unexpected fake API request: ${method} ${url}` }, 404);
    }),
  );
}

function resetStore() {
  useStudioStore.setState({
    capabilities: null,
    googlePhotosStatus: null,
    googlePhotosAuthUrl: null,
    googlePhotosSession: null,
    project: null,
    assets: [],
    parts: [],
    composition: null,
    jobs: {},
    selectedClipId: null,
    playheadSec: 0,
    isPlaying: false,
    loopPlayback: false,
    history: [],
  });
}

/** Hydrates on real timers, then fakes the clock so the 500 ms autosave is driven by hand. */
async function renderHydratedApp() {
  render(<App />);
  await screen.findByRole('toolbar', { name: /studio toolbar/i });
  await waitFor(() => expect(useStudioStore.getState().composition).not.toBeNull());
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
}

/** Advances the fake clock and lets pending promises (fetch fake) settle inside act. */
async function advance(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

function compositionPuts(): Request[] {
  return requests.filter((r) => r.method === 'PUT' && r.url === `${BASE}/composition`);
}

describe('studio slice 2 integration (real App and store, fake fetch, fake timers)', () => {
  beforeEach(() => {
    resetStore();
    requests.length = 0;
    removedClips = 0;
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('names the fallback when the requested AI provider is not configured', async () => {
    // GIVEN capabilities requested 'gemini', active 'local', ai_fallback true
    seed({
      assets: [walk],
      capabilities: {
        requested_ai_provider: 'gemini',
        active_ai_provider: 'local',
        ai_fallback: true,
      },
    });
    installFakeFetch();

    // WHEN the studio loads
    await renderHydratedApp();

    // THEN the AI panel shows the fallback notice
    expect(
      screen.getByText('AI provider "gemini" is not configured. Using the built-in heuristic.'),
    ).toBeInTheDocument();
  });

  it('names the provider that auto picked, with no fallback notice', async () => {
    // GIVEN capabilities requested 'auto', active 'gemini', ai_fallback false
    seed({
      assets: [walk],
      capabilities: {
        requested_ai_provider: 'auto',
        active_ai_provider: 'gemini',
        ai_fallback: false,
      },
    });
    installFakeFetch();

    // WHEN the studio loads
    await renderHydratedApp();

    // THEN the AI panel names gemini (auto) and shows no fallback notice
    expect(screen.getByText('AI provider: gemini (auto)')).toBeInTheDocument();
    expect(screen.queryByText(/is not configured/)).not.toBeInTheDocument();
  });

  it('adds a part with a hard cut at speed 1.0 in the store and the saved composition', async () => {
    // GIVEN a detected visual part of walk.mp4 in the bin and project BPM 120
    seed({ bpm: 120, assets: [walk], parts: [makePart('part-walk', walk.id, 'Walk cut')] });
    installFakeFetch();
    await renderHydratedApp();
    const bin = screen.getByRole('region', { name: /detected parts/i });

    // WHEN the user adds the part to V1
    fireEvent.click(within(bin).getByRole('button', { name: 'Add Walk cut' }));

    // THEN the store clip is a hard cut at speed 1.0 ...
    const clips = useStudioStore.getState().composition?.video_clips ?? [];
    expect(clips).toHaveLength(1);
    expect(clips[0]).toMatchObject({ transition_in: 'none', transition_duration_sec: 0, speed: 1 });
    expect(within(screen.getByTestId('lane-V1')).getByTestId(`clip-${clips[0].id}`)).toBeInTheDocument();

    // ... and so is the next PUT body
    await advance(500);
    expect(compositionPuts()).toHaveLength(1);
    const saved = JSON.parse(compositionPuts()[0].body ?? '{}') as Composition;
    expect(saved.video_clips).toHaveLength(1);
    expect(saved.video_clips[0]).toMatchObject({
      transition_in: 'none',
      transition_duration_sec: 0,
      speed: 1,
    });
  });

  it('offers no transition or speed control for a selected video clip', async () => {
    // GIVEN a V1 video clip
    seed({ assets: [walk], clips: [makeClip('v1', walk.id, 0)] });
    installFakeFetch();
    await renderHydratedApp();

    // WHEN the clip is selected and the inspector shows it
    act(() => useStudioStore.getState().setSelectedClipId(null));
    fireEvent.pointerDown(screen.getByTestId('clip-v1'));
    expect(useStudioStore.getState().selectedClipId).toBe('v1');
    const inspector = screen.getByRole('complementary', { name: /clip inspector/i });

    // THEN the inspector has its timing controls but none for transition or speed
    expect(within(inspector).getByLabelText('Duration (sec)')).toBeInTheDocument();
    expect(within(inspector).queryByLabelText('Transition')).not.toBeInTheDocument();
    expect(within(inspector).queryByLabelText('Transition Duration (sec)')).not.toBeInTheDocument();
    expect(within(inspector).queryByLabelText('Speed (×)')).not.toBeInTheDocument();
  });

  it('removes the deleted asset everywhere and never saves its clips back', async () => {
    // GIVEN V-1, V-2 from beach.mp4, V-3 from city.mp4 and a beach part in the bin
    seed({
      assets: [beach, city],
      parts: [makePart('part-beach', beach.id, 'Beach cut'), makePart('part-city', city.id, 'City cut')],
      clips: [makeClip('V-1', beach.id, 0), makeClip('V-2', beach.id, 2), makeClip('V-3', city.id, 4)],
    });
    removedClips = 2;
    installFakeFetch();
    await renderHydratedApp();
    const bin = screen.getByRole('region', { name: /detected parts/i });
    expect(within(bin).getByText('Beach cut')).toBeInTheDocument();

    // AND V-1 was edited less than 500 ms ago (its autosave is still pending)
    act(() => useStudioStore.getState().updateClip('V-1', { duration_sec: 3 }));
    expect(compositionPuts()).toHaveLength(0);
    await advance(200);
    expect(compositionPuts()).toHaveLength(0);

    // WHEN the user deletes beach.mp4 in the media panel and the timers run past 500 ms
    fireEvent.click(screen.getByRole('button', { name: 'Delete beach.mp4' }));
    await advance(0);
    expect(
      screen.getByText('Removed "beach.mp4" and 2 timeline clips that used it.'),
    ).toBeInTheDocument();
    const deleteIndex = requests.findIndex((r) => r.method === 'DELETE');
    expect(deleteIndex).toBeGreaterThanOrEqual(0);
    await advance(1000);

    // THEN the timeline shows only V-3 and the bin has no beach part
    const lane = screen.getByTestId('lane-V1');
    expect(within(lane).getByTestId('clip-V-3')).toBeInTheDocument();
    expect(within(lane).queryByTestId('clip-V-1')).not.toBeInTheDocument();
    expect(within(lane).queryByTestId('clip-V-2')).not.toBeInTheDocument();
    expect(within(bin).queryByText('Beach cut')).not.toBeInTheDocument();
    expect(within(bin).getByText('City cut')).toBeInTheDocument();

    // AND no PUT sent after the delete lists V-1 or V-2
    const putsAfterDelete = requests
      .slice(deleteIndex + 1)
      .filter((r) => r.method === 'PUT' && r.url === `${BASE}/composition`);
    expect(putsAfterDelete.length).toBeGreaterThanOrEqual(1);
    for (const put of putsAfterDelete) {
      const ids = (JSON.parse(put.body ?? '{}') as Composition).video_clips.map((c) => c.id);
      expect(ids).toEqual(['V-3']);
    }
    // the superseded V-1 edit was never sent at all
    expect(compositionPuts().every((r) => !(r.body ?? '').includes('"V-1"'))).toBe(true);
  });

  it('tells the person they are responsible for the rights to uploaded audio', async () => {
    // GIVEN project Demo open in the studio
    seed({ assets: [walk] });
    installFakeFetch();

    // WHEN the media panel shows its upload area
    await renderHydratedApp();

    // THEN the area carries the rights notice
    const panel = screen.getByRole('region', { name: 'Media & Audio Sources' });
    expect(
      within(panel).getByText(
        'You are responsible for the rights to audio you upload. Only audio catalog tracks are checked for a CC0, public-domain or CC BY license.',
      ),
    ).toBeInTheDocument();
  });
});
