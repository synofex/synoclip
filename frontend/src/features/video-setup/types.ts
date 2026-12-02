import type { Box } from "@/features/webcam/box";

export interface VideoPreview {
  title: string;
  uploader?: string;
  thumb?: string;
  duration?: number;
  is_live?: boolean;
}

export interface ClipOptions {
  clip_mode: "ai" | "custom";
  ai_max_len: number;
  max_clips: number;
  min_len: number;
  max_len: number;
  style: string;
  layout: string;
  quality: number;
  reel: number;
  bleep: boolean;
  enhance: boolean;
  zoom: boolean;
  sfx: boolean;
  transitions: boolean;
  music: string;
  color: "natural" | "vivid";
  facecam_pos: "top" | "bottom";
  facecam_sync: number;
  edit: { tight: boolean; speed: number };
  post?: Record<string, unknown>;
  range_start?: number;
  range_end?: number;
}

export interface RecipeResponse {
  options: Omit<ClipOptions, "edit">;
  edit: ClipOptions["edit"];
  speeds: number[];
  remembered: boolean;
  music: Array<{ id: string; name: string; ready: boolean }>;
  studio?: { id: string; name: string } | null;
  limits: {
    max_clips: [number, number];
    min_len: [number, number];
    max_len: [number, number];
    ai_max_len: [number, number];
  };
}

export interface QuoteResponse {
  videos: number;
  known: number;
  seconds: number;
  warning?: string | null;
}

export type DraftItem =
  | {
      id: string;
      kind: "link";
      url: string;
      preview: VideoPreview;
      state: "ready" | "sending" | "error";
      error?: string;
    }
  | {
      id: string;
      kind: "file";
      file: File;
      duration: number;
      state: "ready" | "sending" | "error";
      progress: number;
      error?: string;
    };

/** The webcam box marked for each video before it starts, by the id of its row in the setup list. */
export type WebcamDrafts = Record<string, { cam: Box; game: Box | null }>;
