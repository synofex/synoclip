import { useEffect } from "react";
import { Navigate, NavLink, Route, Routes, useLocation } from "react-router-dom";

import { Icon, type IconName } from "@/layout/Icon";
import { SlidingThumb, useSlidingThumb } from "@/layout/SlidingThumb";
import { AccountPanel } from "@/pages/settings/account";
import { ModelsPanel } from "@/pages/settings/ModelsPanel";
import { DubbingPanel, HighlightsPanel, ProxiesPanel, SoundsPanel } from "@/pages/settings/MorePanels";
import { PlanUsagePanel } from "@/pages/settings/plans";
import { IntegrationsPanel } from "@/pages/settings/integrations";
import { useAppState } from "@/state/AppStateProvider";
import "@/pages/settings/Settings.css";

interface Tab {
  path: string;
  label: string;
  help: string;
  icon: IconName;
}

const TABS: Tab[] = [
  { path: "models", label: "Models", help: "Speech to text and events finding", icon: "activity" },
  { path: "integrations", label: "Integrations", help: "Publishing, alerts and API", icon: "integrations" },
  { path: "proxies", label: "Proxies", help: "How YouTube is reached", icon: "settings" },
  { path: "dubbing", label: "Dubbing", help: "Voices for other languages", icon: "dubbing" },
  { path: "sounds", label: "Sounds", help: "Sound effects and music", icon: "library" },
  { path: "highlights", label: "Stream highlights", help: "Replay rules", icon: "commercial" },
  { path: "usage", label: "Usage", help: "Storage, streams and videos", icon: "analytics" },
  { path: "profile", label: "Account", help: "Email, password, sign out", icon: "admin" },
];

export function SettingsPage() {
  const { snapshot } = useAppState();
  const { pathname } = useLocation();
  const status = snapshot.status;
  const { ref: menuRef, thumb } = useSlidingThumb<HTMLElement>(
    ".settings-nav__link.is-active",
    pathname,
  );
  // on a narrow screen the menu scrolls sideways: keep the open page's tab in view
  useEffect(() => {
    document
      .querySelector(".settings-nav__link.is-active")
      ?.scrollIntoView?.({ block: "nearest", inline: "center" });
  }, [pathname]);
  if (!status) return null;

  return (
    <div className="settings-layout">
      <nav
        className={`settings-nav${thumb ? " has-thumb" : ""}`}
        aria-label="Settings sections"
        ref={menuRef}
      >
        <SlidingThumb box={thumb} />
        {TABS.map((tab) => (
          <NavLink
            key={tab.path}
            to={`/app/settings/${tab.path}`}
            className={({ isActive }) => `settings-nav__link${isActive ? " is-active" : ""}`}
          >
            <Icon name={tab.icon} />
            <span>{tab.label}</span>
          </NavLink>
        ))}
      </nav>
      <main className="settings-content">
        <Routes>
          <Route index element={<Navigate to="/app/settings/models" replace />} />
          <Route path="models" element={<ModelsPanel />} />
          <Route path="ai" element={<Navigate to="/app/settings/models" replace />} />
          <Route path="integrations" element={<IntegrationsPanel />} />
          <Route path="apps" element={<Navigate to="/app/settings/integrations" replace />} />
          <Route path="proxies" element={<ProxiesPanel />} />
          <Route path="dubbing" element={<DubbingPanel />} />
          <Route path="sounds" element={<SoundsPanel />} />
          <Route path="highlights" element={<HighlightsPanel />} />
          <Route path="usage" element={<PlanUsagePanel />} />
          <Route path="myusage" element={<Navigate to="/app/settings/usage" replace />} />
          <Route path="profile" element={<AccountPanel />} />
          <Route path="*" element={<Navigate to="/app/settings/models" replace />} />
        </Routes>
      </main>
    </div>
  );
}
