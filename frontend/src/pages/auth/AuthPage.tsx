import { FormEvent, useEffect, useState } from "react";
import { useLocation } from "react-router-dom";

import { api, ApiError } from "@/shared/api/client";
import "./AuthPage.css";

function safeDestination(search: string) {
  const next = new URLSearchParams(search).get("next") || "";
  return /^\/(?![\\/])[^\\\t\r\n]*$/.test(next) ? next : "/app";
}

function errorMessage(error: unknown) {
  return error instanceof ApiError ? error.message : "Something went wrong. Try again.";
}

function AuthFrame({ children }: { children: React.ReactNode }) {
  return (
    <div className="auth-page">
      <div className="auth-page__glow" aria-hidden="true" />
      <header className="auth-topbar">
        <img src="/brand/logo-full.png" alt="Syno Clips" />
      </header>
      <main className="auth-main">{children}</main>
      <footer className="auth-footer">
        Syno Clips by Synofex · open source under the MIT licence
      </footer>
    </div>
  );
}

function PasswordField({
  value,
  onChange,
  fresh,
}: {
  value: string;
  onChange: (value: string) => void;
  fresh?: boolean;
}) {
  const [shown, setShown] = useState(false);
  return (
    <label>
      Password
      <span className="auth-password">
        <input
          aria-label="Password"
          type={shown ? "text" : "password"}
          autoComplete={fresh ? "new-password" : "current-password"}
          value={value}
          onChange={(event) => onChange(event.target.value)}
        />
        <button
          type="button"
          aria-label={shown ? "Hide password" : "Show password"}
          aria-pressed={shown}
          onClick={() => setShown((now) => !now)}
        >
          {shown ? "Hide" : "Show"}
        </button>
      </span>
      {fresh && <small>At least 8 characters.</small>}
    </label>
  );
}

/** Sign in on any device with the one owner's email and password. */
export function AuthPage() {
  const location = useLocation();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      await api("/api/auth/login", { method: "POST", body: JSON.stringify({ email, password }) });
      window.location.assign(safeDestination(location.search));
    } catch (caught) {
      setError(errorMessage(caught));
      setBusy(false);
    }
  };
  return (
    <AuthFrame>
      <section className="auth-card">
        <img className="auth-card__logo" src="/brand/logo-full.png" alt="Syno Clips" />
        <h1>Sign in</h1>
        <p>Use the email and password chosen when this Syno Clips was set up.</p>
        <form className="auth-form" onSubmit={submit} noValidate>
          {error && (
            <div className="auth-alert auth-alert--error" role="alert">
              {error}
            </div>
          )}
          <label>
            Email
            <input
              type="email"
              autoComplete="email"
              placeholder="you@example.com"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
            />
          </label>
          <PasswordField value={password} onChange={setPassword} />
          <button className="auth-button auth-button--primary" disabled={busy}>
            {busy ? "Please wait…" : "Sign in"}
          </button>
        </form>
      </section>
    </AuthFrame>
  );
}

/** The first time: choose the owner's email and password. */
export function SetupPage() {
  const [needsCode, setNeedsCode] = useState(false);
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    void api<{ needs_setup: boolean; needs_code: boolean }>("/api/auth/setup")
      .then((info) => {
        if (!info.needs_setup) window.location.assign("/login");
        setNeedsCode(info.needs_code);
      })
      .catch(() => undefined);
  }, []);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      await api("/api/auth/setup", {
        method: "POST",
        body: JSON.stringify({ name, email, password, code }),
      });
      window.location.assign("/app");
    } catch (caught) {
      setError(errorMessage(caught));
      setBusy(false);
    }
  };
  return (
    <AuthFrame>
      <section className="auth-card">
        <img className="auth-card__logo" src="/brand/logo-full.png" alt="Syno Clips" />
        <h1>Set up Syno Clips</h1>
        <p>
          Choose the email and password of this Syno Clips. There is one account: use the same email and
          password to open it on your phone or another computer.
        </p>
        <form className="auth-form" onSubmit={submit} noValidate>
          {error && (
            <div className="auth-alert auth-alert--error" role="alert">
              {error}
            </div>
          )}
          <label>
            Your name
            <input autoComplete="name" value={name} onChange={(event) => setName(event.target.value)} />
          </label>
          <label>
            Email
            <input
              type="email"
              autoComplete="email"
              placeholder="you@example.com"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
            />
          </label>
          <PasswordField value={password} onChange={setPassword} fresh />
          {needsCode && (
            <label>
              Setup code
              <input
                autoComplete="off"
                value={code}
                onChange={(event) => setCode(event.target.value)}
              />
              <small>
                This browser is not on the computer running Syno Clips (or it runs in Docker). The code is in
                the server's log when it starts; with Docker: docker compose logs app
              </small>
            </label>
          )}
          <button className="auth-button auth-button--primary" disabled={busy || password.length < 8}>
            {busy ? "Please wait…" : "Set up"}
          </button>
        </form>
      </section>
    </AuthFrame>
  );
}
