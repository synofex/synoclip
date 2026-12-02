import { type ComponentType, lazy, Suspense } from "react";
import { Navigate, Route, Routes } from "react-router-dom";

import { AppShell } from "@/layout/AppShell";
import { DashboardPage } from "@/pages/dashboard/DashboardPage";
import { AddStreamerHost } from "@/features/streamers/AddStreamerDialog";
import { DialogHost } from "@/shared/components/dialogs";

/** Every page except the shell and the dashboard loads when it is first opened, so the first screen stays small. */
function page<K extends string>(load: () => Promise<Record<K, ComponentType<any>>>, name: K) {
  // eslint-disable-line @typescript-eslint/no-explicit-any
  return lazy(async () => ({ default: (await load())[name] }));
}

const ClipEditorPage = page(() => import("@/pages/clip-editor/ClipEditorPage"), "ClipEditorPage");
const LibraryPage = page(() => import("@/pages/library/LibraryPage"), "LibraryPage");
const StreamerPage = page(() => import("@/pages/streamers/StreamerPage"), "StreamerPage");
const DubbingPage = page(() => import("@/features/video-editor/DubbingPage"), "DubbingPage");
const EditorWorkspace = page(
  () => import("@/features/video-editor/EditorWorkspace"),
  "EditorWorkspace",
);
const ProjectHub = page(() => import("@/features/video-editor/ProjectHub"), "ProjectHub");
const SchedulePage = page(() => import("@/pages/schedule/SchedulePage"), "SchedulePage");
const AnalyticsPage = page(() => import("@/pages/analytics/AnalyticsPage"), "AnalyticsPage");
const UsagePage = page(() => import("@/pages/usage/UsagePage"), "UsagePage");
const SettingsPage = page(() => import("@/pages/settings/SettingsPage"), "SettingsPage");
const AuthPage = page(() => import("@/pages/auth/AuthPage"), "AuthPage");
const SetupPage = page(() => import("@/pages/auth/AuthPage"), "SetupPage");

function Loading() {
  return <div className="route-loading" role="status" aria-label="Loading" />;
}

export function App() {
  return (
    <Suspense fallback={<Loading />}>
      <Routes>
        <Route path="/login" element={<AuthPage />} />
        <Route path="/setup" element={<SetupPage />} />
        <Route path="/app" element={<AppShell />}>
          <Route index element={<DashboardPage />} />
          <Route path="videos" element={<LibraryPage />}>
            <Route path=":jobId/clips/:clipId" element={<ClipEditorPage />} />
          </Route>
          <Route path="creators/:creatorId/*" element={<StreamerPage />} />
          <Route path="editor" element={<ProjectHub />} />
          <Route path="editor/:projectId" element={<EditorWorkspace />} />
          <Route path="dubbing" element={<DubbingPage />} />
          <Route path="dubbing/:projectId" element={<EditorWorkspace initialTab="dub" />} />
          <Route path="schedule" element={<SchedulePage />} />
          <Route path="analytics" element={<AnalyticsPage />} />
          <Route path="usage" element={<UsagePage />} />
          <Route path="settings/*" element={<SettingsPage />} />
          <Route path="auto-edit" element={<Navigate to="/app/editor" replace />} />
          <Route path="*" element={<Navigate to="/app" replace />} />
        </Route>
        <Route path="*" element={<Navigate to="/app" replace />} />
      </Routes>
      <DialogHost />
      <AddStreamerHost />
    </Suspense>
  );
}
