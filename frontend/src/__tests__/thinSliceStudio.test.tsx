import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import App from '../App';
import { useStudioStore } from '../store/useStudioStore';
import type {
  AudioCatalogTrack,
  Capabilities,
  Composition,
  DetectedPart,
  MediaAsset,
  Project,
  TimelineVisualClip,
} from '../types/studio';

// Integration of the real App, store and panels against an in-memory fake of the backend API.
// The fake keeps project, assets, parts and composition state across requests, so the studio's
// refresh flows (delete, catalog import) read back what the "server" decided about the BPM.

const timestamp = '2026-12-01T00:00:00Z';
const PROJECT_ID = 'project-demo';

const capabilities: Capabilities = {
  google_photos: false,
  gemini: false,
  bedrock: false,
  jamendo: false,
  freesound: false,
  s3: false,
  active_ai_provider: 'local',
  storage_backend: 'local',
};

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

function makeAsset(id: string, kind: MediaAsset['kind'], filename: string): MediaAsset {
  return {
    id,
    project_id: PROJECT_ID,
    kind,
    source: kind === 'audio' ? 'audio_catalog' : 'upload',
    filename,
    local_path: `assets/${filename}`,
    duration_sec: 8,
    has_audio: kind !== 'photo',
    metadata: {},
    created_at: timestamp,
  };
}

const walkAsset = makeAsset('asset-walk', 'video', 'walk.mp4');
const builtin110 = makeAsset('builtin-110', 'audio', 'builtin-110.wav');
const builtin140 = makeAsset('builtin-140', 'audio', 'builtin-140.wav');

const walkPart: DetectedPart = {
  id: 'part-walk',
  project_id: PROJECT_ID,
  asset_id: walkAsset.id,
  part_type: 'visual_clip',
  start_sec: 1.0,
  end_sec: 3.0,
  beat_length: 4,
  label: 'Walk cut',
  score: 0.8,
  ai_reason: 'A steady walking shot',
  suggested_effect: 'none',
  created_at: timestamp,
};

function makeClip(): TimelineVisualClip {
  return {
    id: 'v1',
    asset_id: walkAsset.id,
    part_id: walkPart.id,
    kind: 'video',
    start_sec: 0,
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

const catalogTrack: AudioCatalogTrack = {
  id: 'builtin-110',
  provider: 'builtin',
  title: 'Builtin 110',
  artist: 'VidYour',
  bpm: 110,
  duration_sec: 8,
};

interface FakeServerState {
  project: Project;
  assets: MediaAsset[];
  parts: DetectedPart[];
  composition: Composition;
  /** The asset whose analysis set the project BPM; deleting it resets the BPM to null. */
  bpmSetBy: string | null;
}

let server: FakeServerState;
const requests: Array<{ url: string; method: string; body?: string }> = [];

function jsonResponse(data: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 200 ? 'OK' : 'Created',
    text: async () => JSON.stringify(data),
  } as Response;
}

function seedServer(options: {
  bpm: number | null;
  assets: MediaAsset[];
  parts?: DetectedPart[];
  clips?: TimelineVisualClip[];
  bpmSetBy?: string | null;
}) {
  server = {
    project: makeProject(options.bpm),
    assets: options.assets,
    parts: options.parts ?? [],
    composition: {
      project_id: PROJECT_ID,
      snap_subdivision: 'beat',
      video_clips: options.clips ?? [],
      audio_clips: [],
      updated_at: timestamp,
    },
    bpmSetBy: options.bpmSetBy ?? null,
  };
}

function installFakeBackend() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
      const url = String(input);
      const method = init.method ?? 'GET';
      requests.push({ url, method, body: typeof init.body === 'string' ? init.body : undefined });
      const base = `/api/projects/${PROJECT_ID}`;

      if (url === '/api/config/capabilities') return jsonResponse(capabilities);
      if (url === '/api/projects' && method === 'GET') return jsonResponse([server.project]);
      if (url === base && method === 'GET') return jsonResponse(server.project);
      if (url === base && method === 'PATCH') {
        server.project = { ...server.project, ...JSON.parse(String(init.body)) };
        return jsonResponse(server.project);
      }
      if (url === `${base}/media` && method === 'GET') return jsonResponse(server.assets);
      if (url === `${base}/parts` && method === 'GET') return jsonResponse(server.parts);
      if (url === `${base}/composition` && method === 'GET') return jsonResponse(server.composition);
      if (url === `${base}/composition` && method === 'PUT') {
        server.composition = JSON.parse(String(init.body)) as Composition;
        return jsonResponse(server.composition);
      }
      const deleted = url.match(/^\/api\/media\/([^/]+)$/)?.[1];
      if (deleted && method === 'DELETE') {
        server.assets = server.assets.filter((asset) => asset.id !== deleted);
        if (server.bpmSetBy === deleted) {
          server.project = { ...server.project, bpm: null };
          server.bpmSetBy = null;
        }
        return jsonResponse(undefined, 204);
      }
      if (url.startsWith('/api/audio-catalog/search') && method === 'GET') {
        return jsonResponse([catalogTrack]);
      }
      if (url === `${base}/audio-catalog/import` && method === 'POST') {
        const { track_id } = JSON.parse(String(init.body)) as { track_id: string };
        const imported = makeAsset(track_id, 'audio', `${track_id}.wav`);
        server.assets = [...server.assets, imported];
        if (server.project.bpm === null) {
          server.project = { ...server.project, bpm: 110 };
          server.bpmSetBy = track_id;
        }
        return jsonResponse(imported, 201);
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

async function renderHydratedApp() {
  render(<App />);
  await screen.findByRole('toolbar', { name: /studio toolbar/i });
  await waitFor(() => expect(useStudioStore.getState().composition).not.toBeNull());
}

function bpmInput(): HTMLInputElement {
  return screen.getByLabelText('BPM') as HTMLInputElement;
}

function rulerTicks(): number {
  return screen.getByTestId('timeline-ruler').querySelectorAll('.timeline-dock__tick').length;
}

describe('studio thin slice integration (real App, in-memory fake backend)', () => {
  beforeEach(() => {
    resetStore();
    requests.length = 0;
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('resets the BPM input and the beat grid when the audio that set the BPM is deleted', async () => {
    // GIVEN project Demo at 110 BPM set by builtin-110, with builtin-140 also imported
    seedServer({
      bpm: 110,
      assets: [walkAsset, builtin110, builtin140],
      clips: [makeClip()],
      bpmSetBy: 'builtin-110',
    });
    installFakeBackend();
    await renderHydratedApp();
    expect(bpmInput().value).toBe('110');
    expect(rulerTicks()).toBeGreaterThan(0);

    // WHEN the user deletes builtin-110 in the media panel
    fireEvent.click(screen.getByRole('button', { name: 'Delete builtin-110.wav' }));

    // THEN the server's reset BPM shows as an empty input and the ruler has no beat tick
    await waitFor(() => expect(bpmInput().value).toBe(''));
    expect(useStudioStore.getState().project?.bpm).toBeNull();
    expect(rulerTicks()).toBe(0);
    expect(screen.queryByRole('button', { name: 'Delete builtin-110.wav' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Delete builtin-140.wav' })).toBeInTheDocument();
  });

  it('sizes a clip from a part as end minus start while the project BPM is null', async () => {
    // GIVEN project bpm null and a detected part of walk.mp4, 1.0-3.0 s, beat_length 4
    seedServer({ bpm: null, assets: [walkAsset], parts: [walkPart] });
    installFakeBackend();
    await renderHydratedApp();
    const bin = screen.getByRole('region', { name: /detected parts/i });
    expect(within(bin).getByText('Walk cut')).toBeInTheDocument();
    expect(within(bin).getByText('2.0s')).toBeInTheDocument();

    // WHEN the user clicks the part's add button
    fireEvent.click(within(bin).getByRole('button', { name: 'Add Walk cut' }));

    // THEN the new V1 clip lasts 2.0 s and trims from 1.0 s
    const clips = useStudioStore.getState().composition?.video_clips ?? [];
    expect(clips).toHaveLength(1);
    expect(clips[0].duration_sec).toBe(2.0);
    expect(clips[0].trim_start_sec).toBe(1.0);
    const lane = screen.getByTestId('lane-V1');
    expect(within(lane).getByTestId(`clip-${clips[0].id}`)).toBeInTheDocument();
  });

  it('shows the BPM the server sets after a catalog import', async () => {
    // GIVEN project bpm null; the server sets 110 once builtin-110 is imported
    seedServer({ bpm: null, assets: [walkAsset] });
    installFakeBackend();
    await renderHydratedApp();
    expect(bpmInput().value).toBe('');

    // WHEN the user adds builtin-110 from the audio catalog modal
    fireEvent.click(screen.getByRole('button', { name: 'Audio Catalog' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Search' }));
    const result = await within(dialog).findByText('Builtin 110');
    const row = result.closest('li') as HTMLElement;
    fireEvent.click(within(row).getByRole('button', { name: 'Add' }));

    // THEN the BPM input shows 110
    await waitFor(() => expect(bpmInput().value).toBe('110'));
    expect(useStudioStore.getState().project?.bpm).toBe(110);
    expect(useStudioStore.getState().assets.map((asset) => asset.id)).toContain('builtin-110');
  });

  it('leaves the beat controls out of the Clip Inspector while the project BPM is null', async () => {
    // GIVEN project bpm null and one V1 clip from 0.0 to 2.0 s
    seedServer({ bpm: null, assets: [walkAsset], clips: [makeClip()] });
    installFakeBackend();
    await renderHydratedApp();

    // WHEN the user selects that clip on the timeline
    useStudioStore.getState().setSelectedClipId(null);
    fireEvent.pointerDown(await screen.findByTestId('clip-v1'));

    // THEN the inspector shows Duration (sec) 2 and no beat controls
    const inspector = await screen.findByRole('complementary', { name: /clip inspector/i });
    await waitFor(() => expect(useStudioStore.getState().selectedClipId).toBe('v1'));
    expect(within(inspector).getByLabelText('Duration (sec)')).toHaveValue(2);
    expect(within(inspector).queryByLabelText('Start Beat')).not.toBeInTheDocument();
    expect(within(inspector).queryByText(/ beats$/)).not.toBeInTheDocument();
    expect(
      within(inspector).queryByRole('group', { name: 'Quick duration in beats' }),
    ).not.toBeInTheDocument();
    expect(within(inspector).getByLabelText('Start (sec)')).toBeInTheDocument();
  });
});
