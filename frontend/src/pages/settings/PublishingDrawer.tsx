import { useState } from "react";

import { AppSetup } from "@/pages/settings/AppSetup";
import { BilibiliPosting } from "@/pages/settings/BilibiliPosting";
import { api } from "@/shared/api/client";
import type { PublishingAccountSummary } from "@/shared/api/types";
import { Drawer } from "@/shared/components/Drawer";
import { ask } from "@/shared/components/dialogs";
import { PlatformLogo } from "@/shared/components/PlatformLogo";

const NAMES: Record<string, string> = {
  youtube: "YouTube",
  instagram: "Instagram",
  tiktok: "TikTok",
  facebook: "Facebook",
  bilibili: "Bilibili",
};
const OWN_APP_NOTE: Record<string, string> = {
  youtube:
    "Connect uses this server's YouTube app. You can register your own app with Google Cloud instead, used only for your own accounts.",
};

/**
 * One publishing platform in a panel from the right: how it works, the accounts linked to it (test or unlink them,
 * add another) and, below, the option to use your own app with the platform.
 */
export function PublishingDrawer({
  platform,
  accounts,
  canConnect,
  refresh,
  onClose,
}: {
  platform: string;
  accounts: PublishingAccountSummary[];
  /** The server (or the person's own app) can start a sign-in for this platform. */
  canConnect: boolean;
  refresh: () => Promise<unknown>;
  onClose: () => void;
}) {
  const name = NAMES[platform] || platform;
  const mine = accounts.filter((account) => String(account.platform) === platform);
  const stale = mine.some((account) => account.reconnect);
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");

  const test = async (id: string) => {
    setBusy(id);
    setNotice("");
    try {
      await api(`/api/accounts/${encodeURIComponent(id)}/test`, { method: "POST", body: "{}" });
      setNotice("Connection check completed.");
      await refresh();
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Connection check failed.");
    } finally {
      setBusy("");
    }
  };
  const unlink = async (account: PublishingAccountSummary) => {
    const label = String(account.name || account.label || "this account");
    if (
      !(await ask({
        title: `Unlink ${label}?`,
        message: "Scheduled posts for it will fail.",
        confirmLabel: "Unlink",
        danger: true,
      }))
    )
      return;
    await api(`/api/accounts/${encodeURIComponent(account.id)}`, { method: "DELETE" });
    await refresh();
    setNotice("Account unlinked.");
  };

  return (
    <Drawer label={`${name} publishing`} onClose={onClose}>
      <header className="pd-head">
        <PlatformLogo platform={platform} />
        <div>
          <small>Publishing</small>
          <h2>{name}</h2>
          <span>
            <span className={`pd-pill${mine.length && !stale ? "" : " is-warn"}`}>
              {stale ? "Reconnect needed" : mine.length ? "Connected" : "Not connected"}
            </span>
          </span>
        </div>
        <button type="button" aria-label="Close" onClick={onClose}>
          ×
        </button>
      </header>
      <div className="pd-body">
        <p className="pd-lead">
          Sign in on {name}'s own page: Syno Clips never sees your password.
        </p>
        <section className="pd-card">
          <h3>How it works</h3>
          <ol className="pd-steps">
            <li>
              <span>
                Press <b>Add another account</b> and sign in on {name}.
              </span>
            </li>
            <li>Allow Syno Clips to publish for you.</li>
            <li>Open a streamer's Settings and tick the accounts their clips go to.</li>
          </ol>
        </section>
        <section className="pd-card">
          <h3>Linked accounts</h3>
          {mine.length ? (
            mine.map((account) => (
              <div className="pd-account" key={account.id}>
                <div>
                  <span className={`pd-pill${account.reconnect ? " is-warn" : ""}`}>
                    {account.reconnect ? "Reconnect" : "Linked"}
                  </span>
                  <b>{account.name || account.label || "Account"}</b>
                </div>
                <div className="pd-actions">
                  <button
                    type="button"
                    className="button button--small"
                    disabled={busy === account.id}
                    onClick={() => void test(account.id)}
                  >
                    {busy === account.id ? "Testing…" : "Test connection"}
                  </button>
                  <button type="button" className="pd-link" onClick={() => void unlink(account)}>
                    Unlink
                  </button>
                </div>
              </div>
            ))
          ) : (
            <p>No {name} accounts linked yet.</p>
          )}
          {notice && (
            <div className="pd-notice" role="status">
              {notice}
            </div>
          )}
          {canConnect ? (
            <a
              className="button button--primary pd-add"
              href={`/oauth/${platform}/start${platform === "instagram" ? "?via=facebook" : ""}`}
            >
              + {mine.length ? "Add another account" : `Connect ${name}`}
            </a>
          ) : (
            <p>To link an account here, first add your own {name} app below.</p>
          )}
          {platform === "instagram" && canConnect && (
            <a className="pd-link pd-add" href="/oauth/instagram/start">
              Use Instagram login instead
            </a>
          )}
        </section>
        {platform === "bilibili" && <BilibiliPosting accounts={accounts} refresh={refresh} />}
        <section className="pd-card">
          <h3>Use your own {name} app</h3>
          <p>
            {OWN_APP_NOTE[platform] ||
              `Connect uses this server's ${name} app when it has one. You can register your own app with ${name} instead, used only for your own accounts.`}
          </p>
          <AppSetup only={platform} />
        </section>
      </div>
    </Drawer>
  );
}
