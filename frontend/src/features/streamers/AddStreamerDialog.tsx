import { useQuery } from "@tanstack/react-query";
import { type FormEvent, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";

import { api } from "@/shared/api/client";
import type { CreatorSummary } from "@/shared/api/types";
import { Modal } from "@/shared/components/Modal";
import { useAppState } from "@/state/AppStateProvider";
import "./AddStreamerDialog.css";

interface ChannelPreview {
  name: string;
  pic?: string;
  platform?: string;
  followers?: string;
  note?: string;
}

/** Opens "Add a streamer" over whatever page is showing (the sidebar, the dashboard and the Story page all use it). */
let opener: (() => void) | null = null;
let wanted = false; // asked for before the dialog's host was mounted (its address opened directly)
export const openAddStreamer = () => {
  if (opener) opener();
  else wanted = true;
};

/** Waits until typing stops, so a channel is looked up once and not on every letter. */
function useDebounced(value: string, ms: number) {
  const [later, setLater] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setLater(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return later;
}

/** Mount once. The dialog is the current app's: a channel link and a name, then the streamer's own page opens. */
export function AddStreamerHost() {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    opener = () => setOpen(true);
    if (wanted) {
      wanted = false;
      setOpen(true);
    }
    return () => {
      opener = null;
    };
  }, []);
  return open ? <AddStreamerDialog onClose={() => setOpen(false)} /> : null;
}

function AddStreamerDialog({ onClose }: { onClose: () => void }) {
  const navigate = useNavigate();
  const { refreshSync } = useAppState();
  const [name, setName] = useState("");
  const [channel, setChannel] = useState("");
  const [autoName, setAutoName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const link = useDebounced(channel.trim(), 400);
  const preview = useQuery({
    queryKey: ["channel-preview", link],
    queryFn: () => api<ChannelPreview>(`/api/channel-preview?url=${encodeURIComponent(link)}`),
    enabled: link.length > 0,
    retry: 0,
    staleTime: 5 * 60_000,
  });
  const found = preview.data;
  // the name is filled in from the channel, unless the person typed their own
  useEffect(() => {
    if (found?.name && (!name.trim() || name === autoName)) {
      setName(found.name);
      setAutoName(found.name);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [found?.name]);

  const submit = async (event?: FormEvent) => {
    event?.preventDefault();
    if (!name.trim()) return setError("Give the streamer a name, or paste a channel link.");
    setBusy(true);
    setError("");
    try {
      const creator = await api<CreatorSummary>("/api/creators", {
        method: "POST",
        body: JSON.stringify({ name: name.trim(), channel: channel.trim() }),
      });
      await refreshSync();
      onClose();
      navigate(`/app/creators/${encodeURIComponent(creator.id)}/setup`);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not add this streamer.");
      setBusy(false);
    }
  };

  return (
    <Modal
      title="Add a streamer"
      description="Each streamer gets their own page: their channels, clip settings and the accounts their clips are posted to."
      busy={busy}
      onClose={onClose}
      footer={
        <>
          <button className="button" type="button" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button
            className="button button--primary"
            type="submit"
            form="add-streamer-form"
            disabled={busy}
          >
            {busy ? "Adding…" : "Add streamer"}
          </button>
        </>
      }
    >
      <form
        id="add-streamer-form"
        className="add-streamer"
        onSubmit={(event) => void submit(event)}
      >
        <label className="modal__field">
          Channel link
          <input
            value={channel}
            onChange={(event) => setChannel(event.target.value)}
            placeholder="https://www.youtube.com/@name, twitch.tv/name, kick.com/name"
            data-autofocus
          />
        </label>
        {link && channel.trim() === link && (
          <div className={`channel-preview${preview.isError ? " is-bad" : ""}`} aria-live="polite">
            {preview.isFetching && <span>Looking up this channel…</span>}
            {!preview.isFetching && preview.isError && (
              <span>
                {preview.error instanceof Error
                  ? preview.error.message
                  : "Couldn't open that channel."}
              </span>
            )}
            {!preview.isFetching && found && (
              <>
                {found.pic ? (
                  <img src={found.pic} alt="" />
                ) : (
                  <span className="channel-preview__ph" />
                )}
                <div>
                  <b>{found.name}</b>
                  <span>{[found.platform, found.followers].filter(Boolean).join(" · ")}</span>
                  {found.note && (
                    <span>
                      {found.note}. That is a video link, so its channel is linked instead.
                    </span>
                  )}
                </div>
              </>
            )}
          </div>
        )}
        <label className="modal__field">
          Name
          <input
            value={name}
            maxLength={100}
            onChange={(event) => setName(event.target.value)}
            placeholder="Filled in from the channel, or type one"
          />
        </label>
        {error && (
          <p className="modal__error" role="alert">
            {error}
          </p>
        )}
      </form>
    </Modal>
  );
}
