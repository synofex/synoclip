import { Component, type ErrorInfo, type ReactNode } from "react";

interface ErrorBoundaryProps {
  children: ReactNode;
}

interface ErrorBoundaryState {
  failed: boolean;
}

export class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  state: ErrorBoundaryState = { failed: false };

  static getDerivedStateFromError(): ErrorBoundaryState {
    return { failed: true };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("The React application stopped unexpectedly.", error, info);
  }

  render() {
    if (this.state.failed) {
      return (
        <main className="fatal-screen">
          <section className="surface fatal-screen__card">
            <p className="eyebrow">Syno Clips</p>
            <h1>Something went wrong</h1>
            <p>Reload the page to start the app again. Your videos and saved work are not changed.</p>
            <button className="button button--primary" type="button" onClick={() => window.location.reload()}>
              Reload page
            </button>
          </section>
        </main>
      );
    }
    return this.props.children;
  }
}
