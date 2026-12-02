import type { ClipSummary, JobSummary } from "@/shared/api/types";

/**
 * What is ticked in the Library. A whole video is "j:<video id>" and one clip is "c:<video id>:<clip id>", the same
 * keys the current app uses. Ticking a video means all of its clips, so its clips are not listed on their own.
 */
export const jobKey = (jobId: string) => `j:${jobId}`;
export const clipKey = (jobId: string, clipId: string) => `c:${jobId}:${clipId}`;

/** The two lists the bulk routes (/api/bulk/delete, /api/bulk/bleep) take. */
export function splitSelection(keys: Iterable<string>) {
  const videos: string[] = [];
  const clips: [string, string][] = [];
  for (const key of keys) {
    const part = key.split(":");
    if (part[0] === "j" && part[1]) videos.push(part[1]);
    else if (part[0] === "c" && part[1] && part[2]) clips.push([part[1], part[2]]);
  }
  return { videos, clips };
}

/** Every clip the selection covers once: all clips of ticked videos, plus the clips ticked on their own. */
export function selectedClips(keys: Iterable<string>, jobs: JobSummary[]) {
  const { videos, clips } = splitSelection(keys);
  const byId = new Map(jobs.map((job) => [job.id, job]));
  const seen = new Set<string>();
  const out: Array<{ job: JobSummary; clip: ClipSummary }> = [];
  const add = (job: JobSummary | undefined, clip: ClipSummary | undefined) => {
    if (!job || !clip || seen.has(`${job.id}:${clip.id}`)) return;
    seen.add(`${job.id}:${clip.id}`);
    out.push({ job, clip });
  };
  for (const id of videos) for (const clip of byId.get(id)?.clips ?? []) add(byId.get(id), clip);
  for (const [jobId, clipId] of clips) add(byId.get(jobId), byId.get(jobId)?.clips?.find((clip) => clip.id === clipId));
  return out;
}

/** Ids for /api/clips.zip: only finished clips that have a file. */
export function zipIds(keys: Iterable<string>, jobs: JobSummary[]) {
  return selectedClips(keys, jobs)
    .filter(({ clip }) => clip.status === "done" && clip.file)
    .map(({ job, clip }) => `${job.id}.${clip.id}`);
}

/** How many ticked clips have bad words, and how many of those are beeped now (reels follow their clips). */
export function badWordCounts(keys: Iterable<string>, jobs: JobSummary[]) {
  const real = selectedClips(keys, jobs).filter(({ clip }) => clip.kind !== "reel");
  return {
    clips: real.length,
    swearing: real.filter(({ clip }) => Boolean(clip.swear) || Boolean(clip.bleeps)).length,
    beeped: real.filter(({ clip }) => Boolean(clip.bleeps)).length,
  };
}
