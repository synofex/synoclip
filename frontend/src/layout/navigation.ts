import type { CreatorSummary, StatusResponse } from "@/shared/api/types";
import type { IconName } from "@/layout/Icon";

export interface NavigationItem {
  label: string;
  to: string;
  icon: IconName;
  feature?: string;
  badge?: string;
  end?: boolean;
  /** A picture shown instead of the icon (a streamer's channel picture). */
  pic?: string;
}

export interface RouteMeta {
  title: string;
  subtitle: string;
  feature?: string;
}

export const primaryNavigation: NavigationItem[] = [
  { label: "Dashboard", to: "/app", icon: "dashboard", end: true },
  { label: "Library", to: "/app/videos", icon: "library" },
];

export function toolNavigation(status: StatusResponse | null): NavigationItem[] {
  const tools: NavigationItem[] = [];
  tools.push(
    {
      label: "Video editor",
      to: "/app/editor",
      icon: "editor",
      feature: "editor",
    },
    {
      label: "Dubbing",
      to: "/app/dubbing",
      icon: "dubbing",
      feature: "dubbing",
    },
    {
      label: "Schedule",
      to: "/app/schedule",
      icon: "schedule",
      feature: "schedule",
    },
    {
      label: "Analytics",
      to: "/app/analytics",
      icon: "analytics",
      feature: "analytics",
    },
    { label: "AI activity", to: "/app/usage", icon: "activity" },
  );
  return tools.filter((item) => !item.feature || status?.plan?.feats[item.feature] !== false);
}

/** The Account group at the bottom of the sidebar. */
export function sidebarAccountNavigation(): NavigationItem[] {
  return [{ label: "Integrations", to: "/app/settings/integrations", icon: "integrations" }];
}

/** Settings lights up for its own pages, not for Integrations, which has its own item. */
export const settingsActive = (path: string) =>
  path.startsWith("/app/settings") && !/^\/app\/settings\/(integrations|apps)/.test(path);

export const accountNavigation: NavigationItem[] = [
  {
    label: "Integrations",
    to: "/app/settings/integrations",
    icon: "integrations",
  },
  { label: "Settings", to: "/app/settings", icon: "settings" },
];

const routeTable: Array<[RegExp, RouteMeta]> = [
  [
    /^\/app$/,
    {
      title: "Dashboard",
      subtitle: "Your latest videos, clips and live activity.",
    },
  ],
  [
    /^\/app\/videos/,
    { title: "Library", subtitle: "Everything you have made, from every streamer." },
  ],
  [
    /^\/app\/editor/,
    {
      title: "Video editor",
      subtitle: "Cut, caption, reframe and dub a long video.",
      feature: "editor",
    },
  ],
  [
    /^\/app\/dubbing/,
    {
      title: "Dubbing",
      subtitle: "Translate and dub a video for another audience.",
      feature: "dubbing",
    },
  ],
  [
    /^\/app\/schedule/,
    {
      title: "Schedule",
      subtitle:
        "Post a finished video to every platform at the times you pick, with the text written for each.",
      feature: "schedule",
    },
  ],
  [
    /^\/app\/analytics/,
    {
      title: "Analytics",
      subtitle: "Views of your posted clips: which streamers, streams, videos and clips do best.",
      feature: "analytics",
    },
  ],
  [
    /^\/app\/usage/,
    {
      title: "AI activity",
      subtitle: "Review AI requests and usage for this account.",
    },
  ],
  [/^\/app\/settings\/ai/, { title: "AI settings", subtitle: "Choose how Syno Clips uses AI." }],
  [/^\/app\/settings\/profile/, { title: "Profile", subtitle: "Update your account details." }],
  [
    /^\/app\/settings\/security/,
    { title: "Security", subtitle: "Manage sign-in and account security." },
  ],
  [
    /^\/app\/settings\/(apps|integrations)/,
    {
      title: "Integrations",
      subtitle: "Connect publishing accounts and other tools.",
    },
  ],
  [
    /^\/app\/settings\/(usage|myusage)/,
    {
      title: "Usage",
      subtitle: "Your storage, streams and videos.",
    },
  ],
  [
    /^\/app\/settings/,
    {
      title: "Settings",
      subtitle: "Account, sign-in and integrations.",
    },
  ],
];

export function routeMeta(pathname: string, creators: CreatorSummary[]): RouteMeta {
  const creatorMatch = pathname.match(/^\/app\/creators\/([^/]+)/);
  if (creatorMatch) {
    const creator = creators.find((item) => item.id === decodeURIComponent(creatorMatch[1]));
    const section = pathname.endsWith("/setup")
      ? " settings"
      : pathname.endsWith("/activity")
        ? " activity"
        : "";
    return {
      title: `${creator?.name || "Streamer"}${section}`,
      subtitle: section
        ? "Manage this streamer's clipping setup and history."
        : "Live status, clips and recent activity.",
    };
  }
  return (
    routeTable.find(([pattern]) => pattern.test(pathname))?.[1] ?? {
      title: "Syno Clips",
      subtitle: "Your video clipping workspace.",
    }
  );
}
