import type { PublishingAccountSummary } from "@/shared/api/types";
import { useAppState } from "@/state/AppStateProvider";

/** How a channel is shown everywhere but the Integrations page: its handle ("@name"), or its name when it has none. */
export function handle(account: PublishingAccountSummary) {
  return String(account.username || account.name || account.label || "Account");
}

/** The handle of the account a post went to, found by its id or the name it was posted under; else that name. */
export function useHandle() {
  const { snapshot } = useAppState();
  const accounts = snapshot.publishingAccounts;
  return (name?: string, id?: string) => {
    const account =
      (id && accounts.find((item) => item.id === id)) ||
      accounts.find((item) => item.name === name);
    return account ? handle(account) : name || "";
  };
}
