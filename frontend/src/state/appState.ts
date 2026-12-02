import type {
  AiSummary,
  CreatorSummary,
  JobSummary,
  PublishingAccountSummary,
  StatusResponse,
  SyncResponse,
} from "@/shared/api/types";

export type AppPhase = "loading" | "ready" | "error";

export interface AppSnapshot {
  phase: AppPhase;
  error: string | null;
  status: StatusResponse | null;
  syncVersion: string;
  jobs: JobSummary[];
  jobsMore: number;
  creators: CreatorSummary[];
  publishingAccounts: PublishingAccountSummary[];
  ai: AiSummary | null;
  unread: number;
  lastSyncAt: number | null;
}

export const emptyAppSnapshot: AppSnapshot = {
  phase: "loading",
  error: null,
  status: null,
  syncVersion: "",
  jobs: [],
  jobsMore: 0,
  creators: [],
  publishingAccounts: [],
  ai: null,
  unread: 0,
  lastSyncAt: null,
};

export function applyStatus(snapshot: AppSnapshot, status: StatusResponse): AppSnapshot {
  return {
    ...snapshot,
    phase: "ready",
    error: null,
    status,
    ai: status.ai,
    unread: status.unread,
  };
}

/**
 * A refresh failed. Before anything has loaded that is a real error screen. Once the app is on screen it is not:
 * the page stays exactly as it is (an editor with unsaved changes must not disappear on a dropped connection), the
 * message is kept so a banner can say so, and the next successful refresh clears it.
 */
export function applyFailure(snapshot: AppSnapshot, message: string): AppSnapshot {
  return snapshot.status
    ? { ...snapshot, error: message }
    : { ...snapshot, phase: "error", error: message };
}

export function mergeSyncSnapshot(
  snapshot: AppSnapshot,
  sync: SyncResponse,
  now = Date.now(),
): AppSnapshot {
  const status = snapshot.status
    ? {
        ...snapshot.status,
        ai: sync.ai ?? snapshot.status.ai,
        unread: sync.unread ?? snapshot.status.unread,
        plan:
          sync.feats && snapshot.status.plan
            ? { ...snapshot.status.plan, feats: sync.feats }
            : snapshot.status.plan,
      }
    : null;

  return {
    ...snapshot,
    phase: status ? "ready" : snapshot.phase,
    error: null,
    status,
    syncVersion: sync.v,
    jobs: sync.jobs ?? snapshot.jobs,
    jobsMore: sync.jobs_more ?? snapshot.jobsMore,
    creators: sync.creators ?? snapshot.creators,
    publishingAccounts: sync.accounts ?? snapshot.publishingAccounts,
    ai: sync.ai ?? snapshot.ai,
    unread: sync.unread ?? snapshot.unread,
    lastSyncAt: now,
  };
}

const ACTIVE_JOB_STATUSES = new Set(["queued", "starting", "running", "processing", "cancelling"]);
const ACTIVE_CLIP_STATUSES = new Set(["queued", "rendering", "processing"]);

export function pollDelay(snapshot: AppSnapshot, hidden: boolean): number {
  if (hidden) return 20_000;
  if (snapshot.creators.some((creator) => creator.live_job || creator.live_rec)) return 1_000;

  const busy = snapshot.jobs.some(
    (job) =>
      ACTIVE_JOB_STATUSES.has(job.status ?? "") ||
      job.clips?.some((clip) => ACTIVE_CLIP_STATUSES.has(clip.status ?? "")),
  );
  return busy ? 2_000 : 4_000;
}
