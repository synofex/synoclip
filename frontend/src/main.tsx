import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";

import { App } from "./App";
import { ErrorBoundary } from "@/shared/components/ErrorBoundary";
import { AppProviders } from "@/shared/providers/AppProviders";
import { AppStateProvider } from "@/state/AppStateProvider";
import "@/shared/styles/global.css";

const root = document.getElementById("root");
const routerBase = window.location.pathname === "/react" || window.location.pathname.startsWith("/react/")
  ? "/react"
  : undefined;
const routePath = routerBase ? window.location.pathname.slice(routerBase.length) || "/" : window.location.pathname;
const publicAuthPage = ["/login", "/setup"].includes(routePath);

if (!root) {
  throw new Error("The React root element is missing.");
}

createRoot(root).render(
  <StrictMode>
    <BrowserRouter basename={routerBase}>
      <AppProviders>
        <ErrorBoundary>
          <AppStateProvider startPolling={!publicAuthPage}>
            <App />
          </AppStateProvider>
        </ErrorBoundary>
      </AppProviders>
    </BrowserRouter>
  </StrictMode>,
);
