import type { CSSProperties } from "react";

import { LOGO } from "@/pages/settings/logos";
import "./PlatformLogo.css";

/**
 * The real brand logo of a publishing platform (YouTube, Instagram, TikTok, Facebook, Bilibili), drawn the way the
 * Integrations page draws it. The markup is fixed text from logos.ts, never anything a person typed. An unknown
 * platform shows its first two letters instead.
 */
export function PlatformLogo({ platform }: { platform: string }) {
  const entry = LOGO[platform];
  if (!entry)
    return (
      <span className="platform-logo platform-logo--letters" aria-hidden="true">
        {platform.slice(0, 2)}
      </span>
    );
  const [background, markup, color] = entry;
  return (
    <span
      className="platform-logo"
      aria-hidden="true"
      style={{ "--logo-bg": background, color: color || "#fff" } as CSSProperties}
      dangerouslySetInnerHTML={{ __html: markup }}
    />
  );
}
