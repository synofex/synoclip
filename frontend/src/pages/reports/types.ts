export interface ReportDay {
  day: string;
  views?: number;
  posts?: number;
  tokens?: number;
  calls?: number;
}

export interface AnalyticsRank {
  id: string;
  name: string;
  views: number;
  clips: number;
  posts: number;
  live: boolean;
  per_clip: number;
  studio?: string;
}

export interface AnalyticsResponse {
  days: number;
  engagement: Record<"views" | "likes" | "comments" | "followers", {
    value: number | null;
    reported: number;
    total: number;
    updated_at?: number | null;
  }>;
  totals: {
    views: number;
    posts: number;
    clips: number;
    per_clip: number;
    live_views: number;
    upload_views: number;
  };
  studios: AnalyticsRank[];
  streams: AnalyticsRank[];
  videos: AnalyticsRank[];
  top_clips: Array<{
    job: string;
    clip: string;
    title: string;
    cover?: string;
    studio?: string;
    live: boolean;
    views: number;
    posts: Array<{ platform: string; account: string; views: number | null; url?: string }>;
  }>;
  platforms: Array<{ platform: string; views: number; posts: number; counted: boolean }>;
  daily: ReportDay[];
  updated: string;
}

export interface UsageResponse {
  ready: boolean;
  provider: string;
  model: string;
  today_calls: number;
  today_tokens: number;
  calls_total: number;
  tokens_total: number;
  tokens_in_total?: number;
  tokens_out_total?: number;
  daily: ReportDay[];
  by_purpose: Array<[string, number, number]>;
  by_creator: Array<[string, number, number]>;
  recent: Array<{
    t: number;
    tokens: number;
    purpose: string;
    where?: string;
    creator_name?: string;
  }>;
}
