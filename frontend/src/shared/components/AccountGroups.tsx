import type { PublishingAccountSummary } from "@/shared/api/types";
import { PlatformLogo } from "@/shared/components/PlatformLogo";
import { handle } from "@/shared/channelName";
import "./AccountGroups.css";

const NAMES: Record<string, string> = {
  youtube: "YouTube",
  instagram: "Instagram",
  facebook: "Facebook",
  tiktok: "TikTok",
  bilibili: "Bilibili",
};

/** Publishing accounts to tick, one card per platform (YouTube, Facebook, Instagram…) with its logo and a count. */
export function AccountGroups({
  accounts,
  selected,
  onChange,
}: {
  accounts: PublishingAccountSummary[];
  selected: string[];
  onChange: (ids: string[]) => void;
}) {
  const groups = new Map<string, PublishingAccountSummary[]>();
  for (const account of accounts) {
    const key = String(account.platform ?? "other");
    groups.set(key, [...(groups.get(key) ?? []), account]);
  }
  return (
    <div className="account-groups">
      {[...groups].map(([platform, list]) => {
        const ids = list.map((account) => account.id);
        const on = ids.filter((id) => selected.includes(id));
        const all = on.length === ids.length;
        return (
          <section className="account-group" key={platform}>
            <header>
              <PlatformLogo platform={platform} />
              <b>{NAMES[platform] || platform}</b>
              <small>
                {on.length} of {ids.length} ticked
              </small>
              <button
                type="button"
                onClick={() =>
                  onChange(
                    all
                      ? selected.filter((id) => !ids.includes(id))
                      : [...new Set([...selected, ...ids])],
                  )
                }
              >
                {all ? "None" : "All"}
              </button>
            </header>
            <div>
              {list.map((account) => (
                <label key={account.id} className={selected.includes(account.id) ? "is-on" : ""}>
                  <input
                    type="checkbox"
                    checked={selected.includes(account.id)}
                    onChange={(event) =>
                      onChange(
                        event.target.checked
                          ? [...selected, account.id]
                          : selected.filter((id) => id !== account.id),
                      )
                    }
                  />
                  <span>{handle(account)}</span>
                </label>
              ))}
            </div>
          </section>
        );
      })}
    </div>
  );
}
