import { execFile } from 'node:child_process';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { promisify } from 'node:util';
import { RUNS_DIRECTORY, ensureDirectory } from './env';

const run = promisify(execFile);

export interface FixtureMedia {
  /** 20.0 s, hard cuts at 3, 6, 9, 12, 15, 18 s; a box moves only after each cut. */
  walk: string;
  /** 10.0 s static grey, no cut, no motion. */
  wall: string;
  /** 10.0 s test pattern, no audio. */
  testsrc: string;
  /** 10.0 s, one hard cut at 9.0 s and no motion: the window placed at 9.0 s is clamped to 8.0-10.0 s. */
  endCut: string;
  /** 5.0 s sine tone as MP3, for the audio upload path (not license-checked). */
  tone: string;
  /**
   * 20.0 s continuous shot with no cut. The camera pans only in four 2.0 s bursts that start at
   * 9.0, 1.0, 13.0 and 5.0 s (strongest first), and holds still elsewhere. Without the overlap rule,
   * the windows that sit one 0.5 s grid step either side of a burst would fill the top four.
   */
  pan: string;
}

let cached: Promise<FixtureMedia> | undefined;

const ENCODE = ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '23', '-pix_fmt', 'yuv420p', '-r', '30', '-an'];
const FFMPEG = ['-hide_banner', '-loglevel', 'error', '-y'];

// Same construction as the scout's make_fixtures.sh: segment i > 0 has a 60 px box
// that moves only during the first 2 s after its cut, then freezes.
const SEGMENT_VELOCITY = [0, 30, 90, 180, 60, 240, 120];
const SEGMENT_BACKGROUND = ['0x202020', '0xe0e0e0', '0x303070', '0xd0c8a0', '0x284028', '0xf0f0f0', '0x101010'];
const SEGMENT_BOX = ['0x000000', '0x000000', '0xffffff', '0x000000', '0xffffff', '0x000000', '0xffffff'];

async function ffmpeg(args: string[]): Promise<void> {
  await run('ffmpeg', [...FFMPEG, ...args], { maxBuffer: 16 * 1024 * 1024 });
}

// Pan bursts: [start second, pan speed in px/s]. Displacement per burst is 2 s * speed, so the
// four bursts move the 1800 px texture by 1440 px in total and the 320 px frame stays inside it.
const PAN_BURSTS: [number, number][] = [
  [9, 240],
  [1, 200],
  [13, 160],
  [5, 120],
];

async function generatePan(directory: string): Promise<string> {
  const texture = resolve(directory, 'pan-texture.png');
  await ffmpeg([
    '-f', 'lavfi', '-i', "color=c=0x808080:s=1800x240:d=1,geq=lum='128+50*sin(X*0.05)+40*sin(Y*0.09)+30*sin((X+Y)*0.031)':cb=128:cr=128",
    '-frames:v', '1', texture,
  ]);
  // Displacement d(t) = sum of speed * clamp(t - start, 0, 2); the texture moves left by d(t).
  const displacement = PAN_BURSTS.map(([start, speed]) => `${speed}*min(max(t-${start}\\,0)\\,2)`).join('+');
  const output = resolve(directory, 'pan.mp4');
  await ffmpeg([
    '-f', 'lavfi', '-i', 'color=c=0x000000:s=320x240:r=30:d=20',
    '-loop', '1', '-r', '30', '-t', '20', '-i', texture,
    '-filter_complex', `[0:v][1:v]overlay=x='-(${displacement})':y=0:shortest=1[v]`,
    '-map', '[v]', ...ENCODE, output,
  ]);
  return output;
}

async function generate(directory: string): Promise<FixtureMedia> {
  const segments: string[] = [];
  for (let index = 0; index < SEGMENT_VELOCITY.length; index += 1) {
    const duration = index === SEGMENT_VELOCITY.length - 1 ? 2 : 3;
    const velocity = SEGMENT_VELOCITY[index];
    const output = resolve(directory, `seg_${index}.mp4`);
    await ffmpeg([
      '-f', 'lavfi', '-i', `color=c=${SEGMENT_BACKGROUND[index]}:s=320x240:r=30:d=${duration}`,
      '-f', 'lavfi', '-i', `color=c=${SEGMENT_BOX[index]}:s=60x60:r=30:d=${duration}`,
      '-filter_complex', `[0][1]overlay=x='mod(${velocity}*min(max(t\\,0)\\,2)\\,260)':y=90[v]`,
      '-map', '[v]', ...ENCODE, output,
    ]);
    segments.push(output);
  }
  const list = resolve(directory, 'segments.txt');
  writeFileSync(list, segments.map((path) => `file '${path}'`).join('\n') + '\n');
  const walk = resolve(directory, 'walk.mp4');
  await ffmpeg(['-f', 'concat', '-safe', '0', '-i', list, ...ENCODE, walk]);

  const wall = resolve(directory, 'wall.mp4');
  await ffmpeg(['-f', 'lavfi', '-i', 'color=c=0x808080:s=320x240:r=30:d=10', ...ENCODE, wall]);
  const testsrc = resolve(directory, 'testsrc.mp4');
  await ffmpeg(['-f', 'lavfi', '-i', 'testsrc=s=320x240:r=30:d=10', ...ENCODE, testsrc]);
  const endCut = resolve(directory, 'end-cut.mp4');
  await ffmpeg([
    '-f', 'lavfi', '-i', 'color=c=0x404040:s=320x240:r=30:d=9',
    '-f', 'lavfi', '-i', 'color=c=0xc0c0c0:s=320x240:r=30:d=1',
    '-filter_complex', '[0][1]concat=n=2:v=1:a=0[v]',
    '-map', '[v]', ...ENCODE, endCut,
  ]);
  const tone = resolve(directory, 'tone.mp3');
  await ffmpeg(['-f', 'lavfi', '-i', 'sine=frequency=440:duration=5', '-c:a', 'libmp3lame', '-b:a', '128k', tone]);
  const pan = await generatePan(directory);
  return { walk, wall, testsrc, endCut, tone, pan };
}

/** Generates the fixture media once per test process into a throwaway directory. */
export function fixtureMedia(): Promise<FixtureMedia> {
  cached ??= (async () => {
    const directory = mkdtempSync(resolve(ensureDirectory(RUNS_DIRECTORY), 'fixtures-'));
    return generate(directory);
  })();
  return cached;
}
