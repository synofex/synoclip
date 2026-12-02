import { useState } from "react";

import { api } from "@/shared/api/client";
import { useAppState } from "@/state/AppStateProvider";

/** The one owner of this Syno Clips: their email, a new password, and signing out of this device. */
export function AccountPanel() {
  const { snapshot, refreshStatus } = useAppState();
  const me = snapshot.status?.user;
  const [current, setCurrent] = useState("");
  const [password, setPassword] = useState("");
  const [notice, setNotice] = useState("");
  const [bad, setBad] = useState(false);
  const [busy, setBusy] = useState(false);
  if (!me) return null;
  const savePassword = async () => {
    setBusy(true);
    setBad(false);
    try {
      await api("/api/auth/password", {
        method: "POST",
        body: JSON.stringify({ current, new: password }),
      });
      setCurrent("");
      setPassword("");
      setNotice("Password changed. Other devices were signed out.");
      await refreshStatus();
    } catch (error) {
      setBad(true);
      setNotice(error instanceof Error ? error.message : "Could not change the password.");
    } finally {
      setBusy(false);
    }
  };
  const logout = async () => {
    await api("/api/auth/logout", { method: "POST" });
    window.location.assign("/login");
  };
  return (
    <div className="settings-stack">
      {notice && (
        <div className={`settings-notice${bad ? " settings-notice--bad" : ""}`} role="status">
          {notice}
        </div>
      )}
      <section className="settings-section surface">
        <header>
          <p className="eyebrow">Your account</p>
          <h2>Sign-in</h2>
          <p>
            This Syno Clips has one account. Open it on another device with this email and password.
          </p>
        </header>
        <div className="profile-card">
          <span className="profile-avatar">{(me.name || me.email).slice(0, 1).toUpperCase()}</span>
          <span>
            <strong>{me.name}</strong>
            <small>{me.email}</small>
          </span>
        </div>
      </section>
      <section className="settings-section surface">
        <header>
          <h2>Password</h2>
          <p>Change your password. Other devices are signed out when you do.</p>
        </header>
        <div className="settings-form">
          <label className="settings-field">
            Current password
            <input
              type="password"
              autoComplete="current-password"
              value={current}
              onChange={(event) => setCurrent(event.target.value)}
            />
          </label>
          <label className="settings-field">
            New password
            <input
              type="password"
              autoComplete="new-password"
              minLength={8}
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              placeholder="At least 8 characters"
            />
          </label>
        </div>
        <div className="settings-actions">
          <button
            className="button button--primary"
            disabled={busy || !current || password.length < 8}
            onClick={() => void savePassword()}
          >
            Change password
          </button>
          <button className="settings-button" onClick={() => void logout()}>
            Sign out of this device
          </button>
        </div>
      </section>
    </div>
  );
}
