export interface UserSummary {
  id: string;
  email: string;
  name: string;
  is_admin: boolean;
  role: "admin" | "user";
  has_password: boolean;
  google: boolean;
  created_at: number;
  verified: boolean;
  photo: number;
}

export interface AiSummary {
  ready: boolean;
  provider: string;
  model: string;
  today_calls: number;
  today_tokens: number;
}

export interface PlanSummary {
  id: string;
  name: string;
  own_ai_key: boolean;
  unlimited: boolean;
  free: boolean;
  storage_gb: number;
  keep_days: number;
  feats: Record<string, boolean>;
}

export interface CreatorSummary {
  id: string;
  name?: string;
  channel?: string;
  channels?: string[] | Record<string, string>;
  /** The recording channel's public profile; `pic` is set once its picture has been saved. */
  profile?: { pic?: string; channel?: string; at?: number };
  profiles?: Record<
    string,
    {
      name?: string;
      handle?: string;
      pic?: string;
      channel?: string;
      live?: boolean;
      upcoming?: boolean;
      starts?: number;
      title?: string;
      embed?: string;
      viewers?: number;
      followers?: string;
      started?: number;
      at?: number;
    }
  >;
  live_job?: string | null;
  live_rec?: {
    platform?: string;
    title?: string;
    channel?: string;
    embed?: string;
  } | null;
  auto_watch?: boolean;
  show_screen?: boolean;
  clip_mode?: "ai" | "custom";
  style?: string;
  layout?: string;
  min_len?: number;
  max_len?: number;
  ai_max_len?: number;
  max_clips?: number;
  min_score?: number;
  buffer_min?: number;
  live_per_hour?: number;
  ai_every_min?: number;
  must_clip_min?: number;
  min_gap_min?: number;
  live_speech?: string;
  live_lang?: string;
  reaction_clips?: boolean;
  reaction_min?: number;
  trigger_words?: string;
  autopost?: boolean;
  accounts?: string[];
  post_min_score?: number;
  post_gap_min?: number;
  daily_cap?: number;
  post_order?: "best" | "made";
  privacy?: string;
  post_footer?: string;
  niche?: string;
  always_tags?: string[];
  never_tags?: string[];
  bleep?: boolean;
  bleep_sound?: "beep" | "silence";
  bleep_caps?: "mask" | "hide" | "show";
  bleep_skip?: number;
  bleep_extra?: string[];
  sfx?: boolean;
  music?: string;
  transitions?: boolean;
  color?: string;
  facecam_pos?: string;
  facecam_sync?: number;
  log?: Array<{ t: number; msg: string }>;
  rate_per_1k?: number;
  [key: string]: unknown;
}

export interface ClipSummary {
  id: string;
  status?: string;
  kind?: string;
  title?: string;
  hook?: string;
  cover?: string;
  version?: number;
  score?: number;
  length?: number;
  start?: number;
  end?: number;
  file?: string;
  error?: string;
  bleep_job?: boolean;
  description?: string;
  style?: string;
  layout?: string;
  reason?: string;
  category?: string;
  virality?: Record<string, number>;
  hashtags?: string[];
  bleep?: boolean;
  bleeps?: number;
  adult?: { why?: string; flag?: boolean; score?: number; [key: string]: unknown };
  /** Where this clip is posted or waiting to be, by post id. */
  posts?: Record<
    string,
    { status?: string; platform?: string; account_name?: string; url?: string; due_at?: number }
  >;
  [key: string]: unknown;
}

export interface JobSummary {
  id: string;
  title?: string;
  name?: string;
  status?: string;
  stage?: string;
  progress?: number;
  thumb?: boolean;
  kind?: string;
  created?: number;
  creator?: string;
  uploader?: string;
  duration?: number;
  took?: number;
  error?: string | null;
  ai?: { note?: string; tokens?: number; used?: boolean };
  clips?: ClipSummary[];
  source?: {
    name?: string;
    url?: string;
    type?: string;
    [key: string]: unknown;
  };
  [key: string]: unknown;
}

export interface PublishingAccountSummary {
  id: string;
  name?: string;
  /** "@name", as the platform shows it; empty when it has none. */
  username?: string;
  label?: string;
  platform?: string;
  [key: string]: unknown;
}

export interface UpdateSummary {
  version?: string;
  label?: string;
  url?: string;
  [key: string]: unknown;
}

export interface StatusResponse {
  user: UserSummary;
  update: UpdateSummary | null;
  accounts: boolean;
  links: { repo: string; follow: string };
  ai: AiSummary;
  unread: number;
  plan: PlanSummary | null;
  tour: boolean;
  youtube: boolean;
  connect: Record<string, boolean>;
  max_upload_mb: number;
  upload_part_mb: number;
  max_batch: number;
  styles: Record<string, string>;
  layouts: unknown[] | Record<string, unknown>;
}

export interface SyncResponse {
  v: string;
  feats?: Record<string, boolean>;
  jobs?: JobSummary[];
  jobs_more?: number;
  creators?: CreatorSummary[];
  accounts?: PublishingAccountSummary[];
  ai?: AiSummary;
  unread?: number;
}

export interface NotificationItem {
  id: number;
  t: number;
  kind: string;
  title: string;
  body: string;
  link: string;
  read: boolean;
}

export interface NotificationsResponse {
  unread: number;
  items: NotificationItem[];
}

export interface OverviewCreator {
  id: string;
  name: string;
  state: "recording" | "waiting" | "idle";
  autopost: boolean;
  clips_today: number;
  clips_total: number;
  posted_today: number;
  posted_total: number;
  queued: number;
  failed: number;
  views: number;
  earnings: number;
}

export interface OverviewDay {
  day: string;
  clips: number;
  posted: number;
  views: number;
}

export interface PostProblem {
  title: string;
  why: string;
  [key: string]: unknown;
}

export interface OverviewPost {
  id: string;
  status: "scheduled" | "posting" | "posted" | "failed" | "held" | "cancelled" | string;
  title: string;
  account_name: string;
  creator_name?: string;
  platform?: string;
  url?: string;
  due_at: number;
  posted_at?: number;
  views?: number | null;
  error?: string | null;
  problem?: PostProblem | null;
  waiting?: boolean;
  needs_action?: boolean;
}

export interface OverviewResponse {
  paused: boolean;
  creators: OverviewCreator[];
  posts: OverviewPost[];
  daily: OverviewDay[];
  alerts: boolean;
  recording: number;
}
