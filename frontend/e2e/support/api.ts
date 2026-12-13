import { readFileSync, writeFileSync } from 'node:fs';
import { basename } from 'node:path';
import { expect } from 'playwright/test';

/** Thin JSON client for the backend, used for setup and for checking the stored state. */
export interface ApiResponse<T = any> {
  status: number;
  body: T;
}

export interface Project {
  id: string;
  name: string;
  bpm: number | null;
  bpm_manual: boolean;
  beat_offset_sec: number;
  fps: number;
}

export interface MediaAsset {
  id: string;
  kind: string;
  source: string;
  filename: string;
  duration_sec: number;
}

export interface Part {
  id: string;
  asset_id: string;
  label: string;
  start_sec: number;
  end_sec: number;
  beat_length: number | null;
  score: number;
  ai_reason: string;
  part_type: string;
}

export interface Clip {
  id: string;
  asset_id: string;
  part_id: string | null;
  start_sec: number;
  duration_sec: number;
  trim_start_sec: number;
  speed: number;
  transition_in: string;
  transition_duration_sec: number;
  kind?: string;
}

export interface Composition {
  project_id: string;
  snap_subdivision: string;
  video_clips: Clip[];
  audio_clips: Clip[];
}

export interface Job {
  id: string;
  status: 'queued' | 'running' | 'completed' | 'failed';
  progress: number;
  message: string;
  result: Record<string, any>;
  error?: string | null;
}

export class VidyourApi {
  constructor(readonly baseUrl: string) {}

  async request<T = any>(method: string, path: string, body?: unknown): Promise<ApiResponse<T>> {
    const response = await fetch(`${this.baseUrl}${path}`, {
      method,
      headers: body === undefined ? undefined : { 'content-type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const text = await response.text();
    let parsed: any = text;
    try {
      parsed = text ? JSON.parse(text) : null;
    } catch {
      // Non-JSON bodies (for example a download) are returned as text.
    }
    return { status: response.status, body: parsed as T };
  }

  async ok<T = any>(method: string, path: string, body?: unknown): Promise<T> {
    const response = await this.request<T>(method, path, body);
    if (response.status >= 300) {
      throw new Error(`${method} ${path} returned ${response.status}: ${JSON.stringify(response.body)}`);
    }
    return response.body;
  }

  listProjects(): Promise<Project[]> {
    return this.ok('GET', '/api/projects');
  }

  createProject(name: string): Promise<Project> {
    return this.ok('POST', '/api/projects', { name });
  }

  getProject(projectId: string): Promise<Project> {
    return this.ok('GET', `/api/projects/${projectId}`);
  }

  patchProject(projectId: string, changes: Record<string, unknown>): Promise<ApiResponse<Project>> {
    return this.request('PATCH', `/api/projects/${projectId}`, changes);
  }

  /** Deletes every project so a test starts from an empty studio. */
  async resetProjects(): Promise<void> {
    for (const project of await this.listProjects()) {
      await this.ok('DELETE', `/api/projects/${project.id}`);
    }
  }

  listMedia(projectId: string): Promise<MediaAsset[]> {
    return this.ok('GET', `/api/projects/${projectId}/media`);
  }

  async uploadFile(projectId: string, filePath: string): Promise<MediaAsset[]> {
    const form = new FormData();
    form.append('files', new Blob([readFileSync(filePath)]), basename(filePath));
    const response = await fetch(`${this.baseUrl}/api/projects/${projectId}/media/upload`, { method: 'POST', body: form });
    expect(response.status, `upload ${basename(filePath)}`).toBe(200);
    return (await response.json()) as MediaAsset[];
  }

  deleteMedia(assetId: string): Promise<ApiResponse<{ removed_clips: number }>> {
    return this.request('DELETE', `/api/media/${assetId}`);
  }

  searchCatalog(q: string, provider = 'all'): Promise<any[]> {
    return this.ok('GET', `/api/audio-catalog/search?provider=${encodeURIComponent(provider)}&q=${encodeURIComponent(q)}`);
  }

  importCatalogTrack(projectId: string, trackId: string, provider = 'builtin'): Promise<ApiResponse<any>> {
    return this.request('POST', `/api/projects/${projectId}/audio-catalog/import`, { provider, track_id: trackId });
  }

  parts(projectId: string): Promise<Part[]> {
    return this.ok('GET', `/api/projects/${projectId}/parts`);
  }

  composition(projectId: string): Promise<Composition> {
    return this.ok('GET', `/api/projects/${projectId}/composition`);
  }

  putComposition(projectId: string, composition: Record<string, unknown>): Promise<ApiResponse<any>> {
    return this.request('PUT', `/api/projects/${projectId}/composition`, composition);
  }

  job(jobId: string): Promise<Job> {
    return this.ok('GET', `/api/jobs/${jobId}`);
  }

  async startAnalysis(projectId: string): Promise<Job> {
    return this.ok('POST', `/api/projects/${projectId}/analyze`);
  }

  async startRender(projectId: string): Promise<Job> {
    return this.ok('POST', `/api/projects/${projectId}/render`);
  }

  /** Renders the stored composition and returns the render's job id; the job result holds its download URL. */
  async renderAndWait(projectId: string): Promise<Job> {
    const started = await this.startRender(projectId);
    return this.waitForJob(started.id, 180_000);
  }

  /** Downloads a finished local render to `path` and returns the path. */
  async downloadRender(renderId: string, path: string): Promise<string> {
    const response = await fetch(`${this.baseUrl}/api/renders/${renderId}/download`);
    if (response.status !== 200) throw new Error(`download ${renderId} returned ${response.status}`);
    writeFileSync(path, Buffer.from(await response.arrayBuffer()));
    return path;
  }

  /** Waits on the job's status, never on a fixed delay. */
  async waitForJob(jobId: string, timeoutMs: number): Promise<Job> {
    let latest: Job | undefined;
    await expect
      .poll(
        async () => {
          latest = await this.job(jobId);
          if (latest.status === 'failed') throw new Error(`Job ${jobId} failed: ${latest.error ?? latest.message}`);
          return latest.status;
        },
        { timeout: timeoutMs, intervals: [250, 500, 1000] },
      )
      .toBe('completed');
    return latest!;
  }

  async analyzeAndWait(projectId: string, timeoutMs = 120_000): Promise<Job> {
    const started = await this.startAnalysis(projectId);
    return this.waitForJob(started.id, timeoutMs);
  }
}
