import { fileURLToPath, URL } from "node:url";

import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

export default defineConfig(({ mode, command }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const backend = env.VITE_BACKEND_URL || "http://127.0.0.1:8765";
  // A backend on another machine (the VPS) is reached by its own name, and its "this change came from our own page"
  // check must see its own address, so the request's Host, Origin and Referer say that. Local backends are untouched.
  const remote = /^https:\/\//.test(backend);
  const proxyPaths = [
    "/api",
    "/auth",
    "/oauth",
    "/media",
    "/pub",
    "/brand",
    "/shots",
    "/fonts",
    "/manifest.webmanifest",
    "/login",
    "/signup",
    "/reset",
  ];

  return {
    base: command === "build" ? "/react-assets/" : "/",
    plugins: [react()],
    resolve: {
      alias: {
        "@": fileURLToPath(new URL("./src", import.meta.url)),
      },
    },
    server: {
      port: 5173,
      strictPort: true,
      proxy: Object.fromEntries(
        proxyPaths.map((path) => [
          path,
          {
            target: backend,
            changeOrigin: remote,
            ...(remote && {
              cookieDomainRewrite: "",
              configure: (proxy: {
                on: (
                  event: string,
                  handler: (request: {
                    getHeader: (name: string) => unknown;
                    setHeader: (name: string, value: string) => void;
                  }) => void,
                ) => void;
              }) =>
                proxy.on("proxyReq", (request) => {
                  if (request.getHeader("origin"))
                    request.setHeader("origin", backend.replace(/\/$/, ""));
                  if (request.getHeader("referer"))
                    request.setHeader("referer", `${backend.replace(/\/$/, "")}/`);
                }),
            }),
          },
        ]),
      ),
    },
    build: {
      outDir: "dist",
      emptyOutDir: true,
      manifest: true,
      // One page: the app, with its Set up and Sign in pages. There is no public website.
      rollupOptions: {
        input: {
          main: fileURLToPath(new URL("./index.html", import.meta.url)),
        },
      },
    },
    test: {
      environment: "jsdom",
      setupFiles: "./src/test/setup.ts",
      css: true,
    },
  };
});
