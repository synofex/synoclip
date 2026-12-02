export function AppLoading() {
  return (
    <main className="loading-screen" aria-busy="true" aria-label="Loading Syno Clips">
      <img src="/brand/logo-mark.png" width="48" height="48" alt="" />
      <span className="loading-screen__bar" />
      <span className="sr-only">Loading Syno Clips</span>
    </main>
  );
}

interface AppLoadErrorProps {
  message: string | null;
  retry: () => Promise<void>;
}

export function AppLoadError({ message, retry }: AppLoadErrorProps) {
  return (
    <main className="fatal-screen">
      <section className="surface fatal-screen__card" aria-labelledby="load-error-title">
        <p className="eyebrow">Could not load Syno Clips</p>
        <h1 id="load-error-title">Check the connection and try again</h1>
        <p>{message || "The server did not answer."}</p>
        <button className="button button--primary" type="button" onClick={() => void retry()}>
          Try again
        </button>
      </section>
    </main>
  );
}
