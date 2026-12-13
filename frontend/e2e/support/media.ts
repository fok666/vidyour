import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
const run = promisify(execFile);

/** One MD5 per decoded video frame (ffmpeg's framemd5 muxer), for comparing renders frame by frame. */
export async function frameHashes(filePath: string): Promise<string[]> {
  const { stdout } = await run('ffmpeg', ['-v', 'error', '-i', filePath, '-map', '0:v:0', '-f', 'framemd5', '-'], {
    maxBuffer: 64 * 1024 * 1024,
  });
  return stdout.split('\n').filter((line) => line !== '' && !line.startsWith('#'));
}

export interface ProbeResult {
  containerDuration: number;
  streams: { codec_type: string; codec_name: string; duration?: number }[];
}

/** Reads container and stream durations and codecs with ffprobe. */
export async function probe(filePath: string): Promise<ProbeResult> {
  const { stdout } = await run('ffprobe', [
    '-v', 'error',
    '-show_entries', 'format=duration:stream=codec_type,codec_name,duration',
    '-of', 'json',
    filePath,
  ]);
  const parsed = JSON.parse(stdout) as {
    format: { duration: string };
    streams: { codec_type: string; codec_name: string; duration?: string }[];
  };
  return {
    containerDuration: Number(parsed.format.duration),
    streams: parsed.streams.map((stream) => ({
      codec_type: stream.codec_type,
      codec_name: stream.codec_name,
      duration: stream.duration === undefined ? undefined : Number(stream.duration),
    })),
  };
}

/** A visual timeline clip with every field the composition API requires. */
export function visualClip(id: string, assetId: string, startSec: number, durationSec: number, trimStartSec = 0, transition: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id,
    asset_id: assetId,
    part_id: null,
    kind: 'video',
    start_sec: startSec,
    duration_sec: durationSec,
    trim_start_sec: trimStartSec,
    speed: 1.0,
    transition_in: 'none',
    transition_duration_sec: 0,
    ken_burns: 'none',
    color_preset: 'original',
    volume: 0,
    muted: false,
    fade_in_sec: 0,
    fade_out_sec: 0,
    ...transition,
  };
}

export function audioClip(id: string, assetId: string, startSec: number, durationSec: number): Record<string, unknown> {
  return {
    id,
    asset_id: assetId,
    part_id: null,
    track_index: 0,
    start_sec: startSec,
    duration_sec: durationSec,
    trim_start_sec: 0,
    volume: 1,
    muted: false,
    fade_in_sec: 0,
    fade_out_sec: 0,
  };
}

/** A composition body for PUT /api/projects/{id}/composition. */
export function composition(video: Record<string, unknown>[], audio: Record<string, unknown>[] = [], projectId = ''): Record<string, unknown> {
  return { project_id: projectId, snap_subdivision: 'beat', video_clips: video, audio_clips: audio };
}
