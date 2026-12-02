export interface EditorWord {
  w: string;
  s: number;
  e: number;
}

export interface DubRecord {
  status: "queued" | "dubbing" | "ready" | "error" | "stale";
  name?: string;
  kind?: "premium" | "fast";
  voice?: string;
  stale?: boolean;
  error?: string | null;
  fix?: string;
  credits?: number;
  minutes?: number;
  audio?: string | null;
  live?: { p?: number; step?: string; left?: number };
}

export interface EditorSummary {
  id: string;
  title: string;
  status: "fetching" | "transcribing" | "ready" | "error";
  progress: number;
  error?: string | null;
  created?: number;
  duration: number;
  kept: number;
  length: number;
  lang: string;
  thumb?: string | null;
  dubs: Record<string, DubRecord>;
  export: { status: string; progress: number };
}

export interface EditorSettings {
  enabled: boolean;
  dubbing: boolean;
  premium: boolean;
  fast: boolean;
  can_edit: boolean;
  can_project: boolean;
  can_dub: boolean;
  can_premium: boolean;
  can_fast: boolean;
  why_edit?: string;
  why_dub?: string;
  max_minutes?: number;
  languages: Array<{ code: string; name: string }>;
  voices: Array<{ id: string; name: string; gender: string }>;
}

export interface EditorIndex {
  projects: EditorSummary[];
  settings: EditorSettings;
}

export interface TextOverlay {
  id: string;
  text: string;
  s: number;
  e: number;
  x: number;
  y: number;
  size: number;
  color: string;
  font: string;
  style: "outline" | "box" | "plain";
}

export interface EditorProject extends EditorSummary {
  width: number;
  height: number;
  video: string | null;
  words: EditorWord[];
  base_words?: EditorWord[];
  looks_default?: string;
  english_ready?: boolean;
  out?: { w: number; h: number };
  assets?: { logo?: string | null; music?: string | null };
  export: {
    status: string;
    progress: number;
    error?: string | null;
    url?: string;
    t?: number;
    stale?: boolean;
    publish_ready?: boolean;
  };
  edit: {
    segments: Array<[number, number]>;
    crop: { aspect: string; x: number; y: number; follow?: boolean; pos?: string };
    speed: number;
    captions: {
      on: boolean;
      script: string;
      look: string;
      pos: number;
      x: number;
      size: number;
      edits: Record<string, string>;
      timing?: Record<string, [number, number]>;
      breaks?: Record<string, string>;
      highlight?: Record<string, boolean>;
      emoji?: Record<string, string>;
      offset?: number;
      bleep?: boolean;
    };
    audio: string;
    picture: {
      brightness: number;
      contrast: number;
      saturation: number;
      flip: boolean;
      rotate: number;
    };
    fade: { in: number; out: number };
    sound: { volume: number; clean: boolean; fade_in: number; fade_out: number };
    texts: TextOverlay[];
    logo: { on: boolean; corner: string; size: number; opacity: number };
    music: { on: boolean; volume: number; duck: boolean; name: string };
  };
}

export interface DubQuotePart {
  kind: string;
  minutes: number;
  credits: number;
  cost_usd: number;
  enough: boolean;
  free?: boolean;
}

export interface DubQuote extends DubQuotePart {
  premium: DubQuotePart | null;
  fast: DubQuotePart | null;
}
