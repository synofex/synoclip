import {
  createContext,
  type PropsWithChildren,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";

import { ApiError, api } from "@/shared/api/client";
import type { StatusResponse, SyncResponse } from "@/shared/api/types";
import { signInUrl } from "@/shared/routing";
import {
  applyFailure,
  applyStatus,
  type AppSnapshot,
  emptyAppSnapshot,
  mergeSyncSnapshot,
  pollDelay,
} from "@/state/appState";

interface AppStateValue {
  snapshot: AppSnapshot;
  can: (feature: string) => boolean;
  refreshStatus: () => Promise<void>;
  refreshSync: () => Promise<void>;
  loadMoreJobs: () => Promise<void>;
  retry: () => Promise<void>;
}

interface AppStateProviderProps extends PropsWithChildren {
  initialSnapshot?: AppSnapshot;
  startPolling?: boolean;
}

const AppStateContext = createContext<AppStateValue | null>(null);

function signInRedirect() {
  window.location.assign(signInUrl(window.location.pathname, window.location.search));
}

function messageFrom(error: unknown) {
  return error instanceof Error
    ? error.message
    : "Syno Clips could not load. Try again.";
}

export function AppStateProvider({
  children,
  initialSnapshot = emptyAppSnapshot,
  startPolling = true,
}: AppStateProviderProps) {
  const [snapshot, setSnapshot] = useState(initialSnapshot);
  const snapshotRef = useRef(snapshot);
  const syncingRef = useRef(false);
  snapshotRef.current = snapshot;

  const handleFailure = useCallback((error: unknown) => {
    if (error instanceof ApiError && error.status === 401) {
      signInRedirect();
      return;
    }
    setSnapshot((current) => applyFailure(current, messageFrom(error)));
  }, []);

  const refreshStatus = useCallback(async () => {
    try {
      const status = await api<StatusResponse>("/api/status");
      setSnapshot((current) => applyStatus(current, status));
    } catch (error) {
      handleFailure(error);
      throw error;
    }
  }, [handleFailure]);

  const refreshSync = useCallback(async () => {
    if (syncingRef.current) return;
    syncingRef.current = true;
    try {
      const current = snapshotRef.current;
      const params = new URLSearchParams();
      if (current.syncVersion) params.set("v", current.syncVersion);
      if (current.jobs.length > 50)
        params.set("n", String(current.jobs.length));
      const suffix = params.size ? `?${params.toString()}` : "";
      const sync = await api<SyncResponse>(`/api/sync${suffix}`);
      setSnapshot((value) => mergeSyncSnapshot(value, sync));
    } catch (error) {
      handleFailure(error);
      throw error;
    } finally {
      syncingRef.current = false;
    }
  }, [handleFailure]);

  const retry = useCallback(async () => {
    setSnapshot((current) => ({ ...current, phase: "loading", error: null }));
    await refreshStatus();
    await refreshSync();
  }, [refreshStatus, refreshSync]);

  const loadMoreJobs = useCallback(async () => {
    try {
      const current = snapshotRef.current;
      const sync = await api<SyncResponse>(
        `/api/sync?n=${Math.min(5000, Math.max(100, current.jobs.length + 50))}`,
      );
      setSnapshot((value) => mergeSyncSnapshot(value, sync));
    } catch (error) {
      handleFailure(error);
      throw error;
    }
  }, [handleFailure]);

  useEffect(() => {
    if (!startPolling) return;
    let stopped = false;
    let syncTimer = 0;

    const schedule = () => {
      if (stopped) return;
      syncTimer = window.setTimeout(
        async () => {
          try {
            await refreshSync();
          } catch {
            // The visible error state offers retry; the next scheduled poll still gets a chance to recover.
          } finally {
            schedule();
          }
        },
        pollDelay(snapshotRef.current, document.hidden),
      );
    };

    const start = async () => {
      try {
        await refreshStatus();
        await refreshSync();
      } catch {
        // The request helpers already recorded the error or started the sign-in redirect.
      } finally {
        schedule();
      }
    };

    const refreshNow = () => {
      if (!document.hidden) void refreshSync().catch(() => undefined);
    };
    void start();
    const statusTimer = window.setInterval(
      () => { if (!document.hidden) void refreshStatus().catch(() => undefined); },
      15_000,
    );
    window.addEventListener("focus", refreshNow);
    document.addEventListener("visibilitychange", refreshNow);

    return () => {
      stopped = true;
      window.clearTimeout(syncTimer);
      window.clearInterval(statusTimer);
      window.removeEventListener("focus", refreshNow);
      document.removeEventListener("visibilitychange", refreshNow);
    };
  }, [refreshStatus, refreshSync, startPolling]);

  const value = useMemo<AppStateValue>(
    () => ({
      snapshot,
      can: (feature) => snapshot.status?.plan?.feats[feature] !== false,
      refreshStatus,
      refreshSync,
      loadMoreJobs,
      retry,
    }),
    [loadMoreJobs, refreshStatus, refreshSync, retry, snapshot],
  );

  return (
    <AppStateContext.Provider value={value}>
      {children}
    </AppStateContext.Provider>
  );
}

export function useAppState() {
  const value = useContext(AppStateContext);
  if (!value)
    throw new Error("useAppState must be used inside AppStateProvider.");
  return value;
}
