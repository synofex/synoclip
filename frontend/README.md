# Syno Clips React frontend

This folder contains the new React frontend. The existing pages in `../web/` stay in place while screens are migrated.

## Local development

Start FastAPI from the repository root:

```powershell
python -m studio.server
```

Then start Vite in another terminal:

```powershell
cd frontend
npm install
npm run dev
```

Vite proxies API, media, authentication and existing brand assets to FastAPI. This keeps browser requests same-origin during development.

- App entry: `http://127.0.0.1:5173/app`
- Admin entry: `http://127.0.0.1:5173/admin`

Both routes use the same `index.html`, `src/main.tsx` and `src/App.tsx`. React Router chooses the screen.

## Current migration stage

The shared application foundation and signed-in shell are present:

- typed, same-origin API requests with cookie sessions
- `/api/status` boot data and adaptive `/api/sync` polling
- desktop, collapsed and mobile navigation layouts
- plan-gated tools, account notices, notifications and sign-out
- route placeholders for the screens that will move next

The feature screens and admin console are not migrated yet. Production still uses the existing pages in `../web/`.

## Side-by-side server preview

Build the frontend, then start FastAPI:

```powershell
cd frontend
npm run build
cd ..
python -m studio.server
```

- The app: `http://127.0.0.1:8765/app` (sign in at `/login`); old `/react/...` links redirect to the plain address

Docker builds the same bundle in a Node build stage. React's fingerprinted files are served under `/react-assets/` with long-lived caching; the private HTML entry is always revalidated.

## Checks

```powershell
npm test
npm run build
```

Production files are written to `frontend/dist/`. They are generated files and are not committed.
