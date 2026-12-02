import type { SVGProps } from "react";

import { legacyIconFor, legacyIcons } from "@/layout/legacyIcons";

export type IconName =
  | "activity"
  | "admin"
  | "analytics"
  | "bell"
  | "billing"
  | "chevron"
  | "close"
  | "commercial"
  | "dashboard"
  | "dubbing"
  | "editor"
  | "integrations"
  | "library"
  | "logout"
  | "menu"
  | "plus"
  | "schedule"
  | "settings"
  | "streamers";

const paths: Record<IconName, React.ReactNode> = {
  activity: (
    <>
      <path d="M4 19v-6M10 19V5M16 19v-9M22 19V8" />
    </>
  ),
  admin: (
    <>
      <path d="M12 3 4.5 6v5.4c0 4.7 3.2 8.8 7.5 9.8 4.3-1 7.5-5.1 7.5-9.8V6L12 3Z" />
      <path d="m9 12 2 2 4-4" />
    </>
  ),
  analytics: (
    <>
      <path d="M4 19V9M10 19V5M16 19v-7M22 19V3" />
      <path d="M2 21h22" />
    </>
  ),
  bell: (
    <>
      <path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9" />
      <path d="M10 21h4" />
    </>
  ),
  billing: (
    <>
      <rect x="3" y="5" width="18" height="14" rx="3" />
      <path d="M3 10h18M7 15h4" />
    </>
  ),
  chevron: <path d="m9 6 6 6-6 6" />,
  close: <path d="m6 6 12 12M18 6 6 18" />,
  commercial: (
    <>
      <rect x="3" y="6" width="18" height="13" rx="3" />
      <path d="m9 10 6 3-6 3v-6ZM8 3h8" />
    </>
  ),
  dashboard: (
    <>
      <rect x="3" y="3" width="7" height="7" rx="2" />
      <rect x="14" y="3" width="7" height="7" rx="2" />
      <rect x="3" y="14" width="7" height="7" rx="2" />
      <rect x="14" y="14" width="7" height="7" rx="2" />
    </>
  ),
  dubbing: (
    <>
      <path d="M4 8h4l5-4v16l-5-4H4V8Z" />
      <path d="M17 9a4 4 0 0 1 0 6M20 6a8 8 0 0 1 0 12" />
    </>
  ),
  editor: (
    <>
      <path d="m4 20 5-1 11-11-4-4L5 15l-1 5Z" />
      <path d="m13 7 4 4M4 4h6" />
    </>
  ),
  integrations: (
    <>
      <path d="M8 12h8M12 8v8" />
      <path d="M7 3h10v5h4v9h-4v4H7v-4H3V8h4V3Z" />
    </>
  ),
  library: (
    <>
      <rect x="3" y="4" width="18" height="16" rx="3" />
      <path d="m10 9 6 3-6 3V9Z" />
    </>
  ),
  logout: (
    <>
      <path d="M14 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h7a2 2 0 0 0 2-2v-3" />
      <path d="M10 12h11m-4-4 4 4-4 4" />
    </>
  ),
  menu: <path d="M4 7h16M4 12h16M4 17h16" />,
  plus: <path d="M12 5v14M5 12h14" />,
  schedule: (
    <>
      <rect x="3" y="5" width="18" height="16" rx="3" />
      <path d="M8 3v4M16 3v4M3 10h18M8 14h3M8 17h7" />
    </>
  ),
  settings: (
    <>
      <circle cx="12" cy="12" r="3" />
      <path
        d="M19 13.5v-3l-2.1-.7a7 7 0 0 0-.7-1.6l1-2-2.1-2.1-2 1a7 7 0 0 0-1.6-.7L10.5 2h-3l-.7 2.1a7 7 0 0 0-1.6.7l-2-1L1.1 5.9l1 2a7 7 0 0 0-.7 1.6L0 10.5v3l2.1.7a7 7 0 0 0 .7 1.6l-1 2 2.1 2.1 2-1a7 7 0 0 0 1.6.7l.7 2.1h3l.7-2.1a7 7 0 0 0 1.6-.7l2 1 2.1-2.1-1-2a7 7 0 0 0 .7-1.6L19 13.5Z"
        transform="translate(2.5 .25) scale(.9)"
      />
    </>
  ),
  streamers: (
    <>
      <circle cx="9" cy="8" r="3" />
      <path d="M3 20v-2a6 6 0 0 1 12 0v2M17 8a3 3 0 0 1 0 6M19 20v-2a4 4 0 0 0-2-3.5" />
    </>
  ),
};

interface IconProps extends SVGProps<SVGSVGElement> {
  name: IconName;
  /** The solid version, used for the active menu item (only some icons have one). */
  filled?: boolean;
}

export function Icon({ name, filled, ...props }: IconProps) {
  const mapped = legacyIconFor[name];
  const markup =
    mapped &&
    (filled && legacyIcons[mapped + "_f"] ? legacyIcons[mapped + "_f"] : legacyIcons[mapped]);
  if (markup) {
    // Static markup from the current app's own icon table, never user input.
    return (
      <svg
        viewBox="0 0 256 256"
        fill="currentColor"
        aria-hidden="true"
        {...props}
        dangerouslySetInnerHTML={{ __html: markup }}
      />
    );
  }
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      {...props}
    >
      {paths[name]}
    </svg>
  );
}
