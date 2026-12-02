import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router-dom";

import { api } from "@/shared/api/client";
import type { NotificationsResponse } from "@/shared/api/types";
import { AppLoadError, AppLoading } from "@/pages/AppStatus";
import { openAddStreamer } from "@/features/streamers/AddStreamerDialog";
import { Icon } from "@/layout/Icon";
import {
  accountNavigation,
  type NavigationItem,
  primaryNavigation,
  routeMeta,
  settingsActive,
  sidebarAccountNavigation,
  toolNavigation,
} from "@/layout/navigation";
import { useAppState } from "@/state/AppStateProvider";
import { SlidingThumb, useSlidingThumb } from "@/layout/SlidingThumb";
import "@/layout/AppShell.css";

const COLLAPSED_KEY = "syno-sidebar-collapsed";

function initialCollapsed() {
  try {
    return window.localStorage.getItem(COLLAPSED_KEY) === "1";
  } catch {
    return false;
  }
}

function NavItem({
  item,
  onChoose,
  active,
}: {
  item: NavigationItem;
  onChoose?: () => void;
  /** Overrides when the item counts as the open page (Settings does not light up on Integrations). */
  active?: (path: string) => boolean;
}) {
  const { pathname } = useLocation();
  return (
    <NavLink
      to={item.to}
      end={item.end}
      className={({ isActive }) =>
        `shell-nav__link${(active ? active(pathname) : isActive) ? " is-active" : ""}`
      }
      title={item.label}
      onClick={onChoose}
    >
      {({ isActive }) => (
        <>
          {item.pic ? (
            <img className="shell-nav__pic" src={item.pic} alt="" />
          ) : (
            <Icon name={item.icon} filled={active ? active(pathname) : isActive} />
          )}
          <span>{item.label}</span>
          {item.badge && (
            <small className={/^\d+$/.test(item.badge) ? "is-count" : "is-tag"}>{item.badge}</small>
          )}
        </>
      )}
    </NavLink>
  );
}

function AppBanners() {
  const { snapshot } = useAppState();
  const status = snapshot.status;
  if (!status) return null;
  const banners: Array<{ kind: string; text: string; action?: { label: string; href: string } }> =
    [];
  if (snapshot.error)
    banners.push({
      kind: "danger",
      text: "Syno Clips can't be reached right now. This page stays as it is and updates when the connection returns.",
    });
  if (status.update) banners.push({ kind: "info", text: "A Syno Clips update is available." });
  if (!status.user.verified) {
    banners.push({
      kind: "warning",
      text: "Confirm your email address to keep your account secure.",
      action: { label: "Open security", href: "/app/settings/security" },
    });
  }
  if (!status.ai.ready) {
    banners.push({
      kind: "warning",
      text: "AI is not ready. Video analysis will wait until it is configured.",
      action: { label: "AI settings", href: "/app/settings/models" },
    });
  }
  if (!banners.length) return null;
  return (
    <div className="shell-banners" aria-label="Account notices">
      {banners.map((banner) => (
        <div className={`shell-banner shell-banner--${banner.kind}`} key={banner.text}>
          <span>{banner.text}</span>
          {banner.action && <Link to={banner.action.href}>{banner.action.label}</Link>}
        </div>
      ))}
    </div>
  );
}

function relativeTime(timestamp: number) {
  const seconds = Math.max(0, Math.round(Date.now() / 1000 - timestamp));
  if (seconds < 60) return "Just now";
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  if (seconds < 86_400) return `${Math.floor(seconds / 3600)}h ago`;
  return `${Math.floor(seconds / 86_400)}d ago`;
}

function NotificationsPanel({ open, close }: { open: boolean; close: () => void }) {
  const { refreshStatus } = useAppState();
  const queryClient = useQueryClient();
  const notifications = useQuery({
    queryKey: ["notifications"],
    queryFn: () => api<NotificationsResponse>("/api/notifications"),
    enabled: open,
  });

  const markRead = async () => {
    await api<{ ok: boolean }>("/api/notifications/read", { method: "POST" });
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["notifications"] }),
      refreshStatus(),
    ]);
  };

  if (!open) return null;
  return (
    <section className="popover notifications" aria-label="Notifications">
      <header>
        <div>
          <p className="eyebrow">Updates</p>
          <h2>Notifications</h2>
        </div>
        {notifications.data?.unread ? (
          <button className="text-button" type="button" onClick={() => void markRead()}>
            Mark all read
          </button>
        ) : null}
      </header>
      <div className="notifications__list">
        {notifications.isLoading && <p className="popover__message">Loading notifications…</p>}
        {notifications.isError && <p className="popover__message">Could not load notifications.</p>}
        {notifications.data?.items.length === 0 && (
          <p className="popover__message">You are all caught up.</p>
        )}
        {notifications.data?.items.map((item) => {
          const safeLink =
            item.link.startsWith("/") && !item.link.startsWith("//") ? item.link : "";
          const content = (
            <>
              <span className={`notification-dot${item.read ? " is-read" : ""}`} />
              <span>
                <strong>{item.title}</strong>
                {item.body && <span>{item.body}</span>}
                <time>{relativeTime(item.t)}</time>
              </span>
            </>
          );
          return safeLink ? (
            <Link className="notification" to={safeLink} key={item.id} onClick={close}>
              {content}
            </Link>
          ) : (
            <div className="notification" key={item.id}>
              {content}
            </div>
          );
        })}
      </div>
    </section>
  );
}

function AccountPanel({ open, close }: { open: boolean; close: () => void }) {
  const { snapshot } = useAppState();
  const user = snapshot.status?.user;
  if (!open || !user) return null;
  const items = accountNavigation;

  const logout = async () => {
    await api<{ ok?: boolean }>("/api/auth/logout", { method: "POST" });
    window.location.assign("/login");
  };

  return (
    <section className="popover account-popover" aria-label="Account menu">
      <div className="account-popover__identity">
        <strong>{user.name}</strong>
        <span>{user.email}</span>
      </div>
      <nav>
        {items.map((item) => (
          <NavItem item={item} key={item.to} onChoose={close} />
        ))}
        {snapshot.status?.links?.repo && (
          <a
            className="shell-nav__link"
            href={`${snapshot.status.links.repo.replace(/\/$/, "")}/issues`}
            target="_blank"
            rel="noreferrer"
            onClick={close}
          >
            <Icon name="bell" />
            <span>Report a problem or contribute</span>
          </a>
        )}
        <button className="shell-nav__link" type="button" onClick={() => void logout()}>
          <Icon name="logout" />
          <span>Sign out</span>
        </button>
      </nav>
    </section>
  );
}

export function AppShell() {
  const { snapshot, retry } = useAppState();
  const location = useLocation();
  const [collapsed, setCollapsed] = useState(initialCollapsed);
  const [streamersOpen, setStreamersOpen] = useState(
    () => window.localStorage.getItem("syno-sidebar-streamers") !== "0",
  );
  const toggleStreamers = () =>
    setStreamersOpen((open) => {
      window.localStorage.setItem("syno-sidebar-streamers", open ? "0" : "1");
      return !open;
    });
  const [mobileOpen, setMobileOpen] = useState(false);
  const [notificationsOpen, setNotificationsOpen] = useState(false);
  const [accountOpen, setAccountOpen] = useState(false);
  const headerActionsRef = useRef<HTMLDivElement>(null);

  const status = snapshot.status;
  const baseMeta = routeMeta(location.pathname, snapshot.creators);
  const meta =
    location.pathname === "/app"
      ? {
          ...baseMeta,
          subtitle: `${new Date().toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" })}${snapshot.creators.filter((creator) => creator.live_job).length ? ` · ${snapshot.creators.filter((creator) => creator.live_job).length} capturing live` : ""}`,
        }
      : baseMeta;
  const tools = toolNavigation(status);
  const libraryCount = snapshot.jobs.filter(
    (job) => !(job.kind === "post" && !job.editor_library),
  ).length;
  const { ref: navRef, thumb } = useSlidingThumb<HTMLElement>(
    ".shell-nav__link.is-active",
    `${location.pathname}|${collapsed}`,
  );

  useEffect(() => {
    document.title = `${meta.title} · Syno Clips`;
    setMobileOpen(false);
    setNotificationsOpen(false);
    setAccountOpen(false);
  }, [location.pathname, meta.title]);

  useEffect(() => {
    const close = (event: MouseEvent) => {
      if (!headerActionsRef.current?.contains(event.target as Node)) {
        setNotificationsOpen(false);
        setAccountOpen(false);
      }
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setMobileOpen(false);
        setNotificationsOpen(false);
        setAccountOpen(false);
      }
    };
    document.addEventListener("pointerdown", close);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", close);
      document.removeEventListener("keydown", escape);
    };
  }, []);

  if (snapshot.phase === "loading") return <AppLoading />;
  if (snapshot.phase === "error" || !status)
    return <AppLoadError message={snapshot.error} retry={retry} />;

  const toggleCollapsed = () => {
    setCollapsed((current) => {
      const next = !current;
      try {
        window.localStorage.setItem(COLLAPSED_KEY, next ? "1" : "0");
      } catch {
        /* Storage may be disabled. */
      }
      return next;
    });
  };

  const creatorItems: NavigationItem[] = snapshot.creators.map((creator) => ({
    label: creator.name || "Streamer",
    to: `/app/creators/${encodeURIComponent(creator.id)}`,
    icon: "streamers",
    // the channel's own picture, once it has been saved for the channel the streamer records
    pic:
      creator.profile?.pic && creator.profile.channel === creator.channel
        ? `/api/creators/${encodeURIComponent(creator.id)}/avatar?v=${Math.round(creator.profile.at ?? 0)}`
        : undefined,
  }));
  const userInitial = status.user.name.trim().charAt(0).toUpperCase() || "S";

  return (
    <div
      className={`app-shell${collapsed ? " is-collapsed" : ""}${mobileOpen ? " is-mobile-open" : ""}`}
    >
      <a className="skip-link" href="#main-content">
        Skip to content
      </a>
      <button
        className="shell-scrim"
        type="button"
        aria-label="Close menu"
        onClick={() => setMobileOpen(false)}
      />
      <aside className="shell-sidebar" id="app-navigation" aria-label="Main navigation">
        <div className="shell-brand">
          <Link to="/app" aria-label="Syno Clips dashboard">
            <img src="/brand/logo-mark.png" alt="" width="38" height="38" />
            <span>Syno Clips</span>
          </Link>
          <button
            className="shell-fold"
            type="button"
            onClick={toggleCollapsed}
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <g
                fill="none"
                stroke="currentColor"
                strokeWidth="1.8"
                strokeLinecap="round"
                strokeLinejoin="round"
              >
                <rect x="3.5" y="4.5" width="17" height="15" rx="3.5" />
                <path d="M9.5 4.5v15" />
              </g>
            </svg>
          </button>
          <button
            className="icon-button shell-sidebar__close"
            type="button"
            aria-label="Close menu"
            onClick={() => setMobileOpen(false)}
          >
            <Icon name="close" />
          </button>
        </div>
        <nav className={`shell-nav${thumb ? " has-thumb" : ""}`} ref={navRef}>
          <SlidingThumb box={thumb} />
          <div className="shell-nav__group">
            {primaryNavigation.map((item) => (
              <NavItem
                item={
                  item.to === "/app/videos" && libraryCount > 0
                    ? { ...item, badge: String(libraryCount) }
                    : item
                }
                key={item.to}
              />
            ))}
          </div>
          <div className="shell-nav__group">
            <p className="shell-nav__label">Tools</p>
            {tools.map((item) => (
              <NavItem item={item} key={item.to} />
            ))}
          </div>
          <div className="shell-nav__group">
            <button
              type="button"
              className="shell-nav__label shell-nav__label--toggle"
              aria-expanded={streamersOpen}
              onClick={() => toggleStreamers()}
            >
              Streamers
              <Icon name="chevron" />
            </button>
            {streamersOpen && creatorItems.map((item) => <NavItem item={item} key={item.to} />)}
            <button type="button" className="shell-nav__link" onClick={openAddStreamer}>
              <Icon name="plus" />
              <span>Add streamer</span>
            </button>
          </div>
          <div className="shell-nav__group shell-nav__group--end">
            <p className="shell-nav__label">Account</p>
            {sidebarAccountNavigation().map((item) => (
              <NavItem item={item} key={item.to} />
            ))}
            <NavItem
              item={{ label: "Settings", to: "/app/settings", icon: "settings" }}
              active={settingsActive}
            />
          </div>
        </nav>
      </aside>

      <div className="shell-workspace">
        <header className="shell-header">
          <button
            className="icon-button shell-menu-button"
            type="button"
            aria-label="Open menu"
            aria-controls="app-navigation"
            aria-expanded={mobileOpen}
            onClick={() => setMobileOpen(true)}
          >
            <Icon name="menu" />
          </button>
          <div className="shell-header__titles">
            <h1>{meta.title}</h1>
            <p>{meta.subtitle}</p>
          </div>
          <div className="shell-header__actions" ref={headerActionsRef}>
            <div className="popover-anchor">
              <button
                className="icon-button"
                type="button"
                aria-label={`Notifications${snapshot.unread ? `, ${snapshot.unread} unread` : ""}`}
                aria-expanded={notificationsOpen}
                onClick={() => {
                  setNotificationsOpen((value) => !value);
                  setAccountOpen(false);
                }}
              >
                <Icon name="bell" />
                {snapshot.unread > 0 && (
                  <span className="unread-badge">
                    {snapshot.unread > 99 ? "99+" : snapshot.unread}
                  </span>
                )}
              </button>
              <NotificationsPanel
                open={notificationsOpen}
                close={() => setNotificationsOpen(false)}
              />
            </div>
            <div className="popover-anchor">
              <button
                className="account-button"
                type="button"
                aria-label="Open account menu"
                aria-expanded={accountOpen}
                onClick={() => {
                  setAccountOpen((value) => !value);
                  setNotificationsOpen(false);
                }}
              >
                {status.user.photo ? (
                  <img src={`/api/me/photo?v=${status.user.photo}`} alt="" />
                ) : (
                  <span>{userInitial}</span>
                )}
                <span className="account-button__name">{status.user.name}</span>
                <Icon name="chevron" />
              </button>
              <AccountPanel
                open={accountOpen}
                close={() => setAccountOpen(false)}
              />
            </div>
          </div>
        </header>
        <AppBanners />
        <main className="shell-content" id="main-content" tabIndex={-1}>
          <Outlet />
        </main>
      </div>

      <nav className="mobile-tabs" aria-label="Quick navigation">
        <NavItem item={primaryNavigation[0]} />
        <NavItem item={primaryNavigation[1]} />
        <button className="shell-nav__link" type="button" onClick={() => setMobileOpen(true)}>
          <Icon name="streamers" />
          <span>Streamers</span>
        </button>
        <button
          className="shell-nav__link"
          type="button"
          onClick={() => {
            setNotificationsOpen(true);
            setAccountOpen(false);
          }}
        >
          <Icon name="bell" />
          <span>Inbox</span>
          {snapshot.unread > 0 && <small>{snapshot.unread}</small>}
        </button>
        <button
          className="shell-nav__link"
          type="button"
          onClick={() => {
            setAccountOpen(true);
            setNotificationsOpen(false);
          }}
        >
          <Icon name="menu" />
          <span>More</span>
        </button>
      </nav>
    </div>
  );
}
