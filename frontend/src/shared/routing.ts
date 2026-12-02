export function isReactPreview(path: string = window.location.pathname) {
  return path === "/react" || path.startsWith("/react/");
}

/** Where the signed-in app lives: /react/app while the preview runs beside the current app, /app after the switch. */
export function appHome() {
  return isReactPreview() ? "/react/app" : "/app";
}

/** The sign-in page to send someone to, keeping the page they were on. Stays inside the preview when they were in it. */
export function signInUrl(pathname: string, search = "") {
  return `${isReactPreview(pathname) ? "/react" : ""}/login?next=${encodeURIComponent(pathname + search)}`;
}
