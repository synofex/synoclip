import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api } from "@/shared/api/client";
import type { ClipSummary, JobSummary } from "@/shared/api/types";
import { Modal } from "@/shared/components/Modal";

export type Vote = { vote: number; reasons: string[]; note: string };
interface VotesData {
  votes: Record<string, Vote>;
  reasons: Record<string, string>;
}

/** The current app's thumbs (Phosphor artwork). */
export function Thumb({ down }: { down?: boolean }) {
  return (
    <svg viewBox="0 0 256 256" fill="currentColor" aria-hidden="true">
      <path
        d={
          down
            ? "M239.82,157l-12-96A24,24,0,0,0,204,40H32A16,16,0,0,0,16,56v88a16,16,0,0,0,16,16H75.06l37.78,75.58A8,8,0,0,0,120,240a40,40,0,0,0,40-40V184h56a24,24,0,0,0,23.82-27ZM72,144H32V56H72Zm150,21.29a7.88,7.88,0,0,1-6,2.71H152a8,8,0,0,0-8,8v24a24,24,0,0,1-19.29,23.54L88,150.11V56H204a8,8,0,0,1,7.94,7l12,96A7.87,7.87,0,0,1,222,165.29Z"
            : "M234,80.12A24,24,0,0,0,216,72H160V56a40,40,0,0,0-40-40,8,8,0,0,0-7.16,4.42L75.06,96H32a16,16,0,0,0-16,16v88a16,16,0,0,0,16,16H204a24,24,0,0,0,23.82-21l12-96A24,24,0,0,0,234,80.12ZM32,112H72v88H32ZM223.94,97l-12,96a8,8,0,0,1-7.94,7H88V105.89l36.71-73.43A24,24,0,0,1,144,56V80a8,8,0,0,0,8,8h64a8,8,0,0,1,7.94,9Z"
        }
      />
    </svg>
  );
}

interface Options {
  /** Where the short messages go ("Thanks. We'll look for more clips like this one."). */
  onNotice: (text: string) => void;
  /** When given, a thumbs-down can go straight on to fixing the clip in the editor. */
  onFixInEditor?: (job: JobSummary, clip: ClipSummary) => void;
}

/**
 * Thumbs up and thumbs down on clips, shared by the Library and the clip editor: the votes already given, a quick
 * save that undoes itself if the server refuses, and the "What's wrong with this clip?" dialog for a thumbs-down.
 * Render `dialog` once; call `rate(job, clip, 1 | -1)` from the buttons.
 */
export function useClipVotes({ onNotice, onFixInEditor }: Options) {
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: ["clip-votes"],
    queryFn: () => api<VotesData>("/api/votes"),
    staleTime: 60_000,
    retry: 0,
  });
  const votes = query.data?.votes ?? {};
  const [voting, setVoting] = useState<null | { job: JobSummary; clip: ClipSummary }>(null);
  const [picked, setPicked] = useState<string[]>([]);
  const [note, setNote] = useState("");

  const save = async (
    job: JobSummary,
    clip: ClipSummary,
    vote: number,
    reasons: string[] = [],
    text = "",
  ) => {
    const key = `${job.id}:${clip.id}`;
    const before = queryClient.getQueryData<VotesData>(["clip-votes"]);
    queryClient.setQueryData<VotesData>(["clip-votes"], (old) => {
      const next = { ...(old?.votes ?? {}) };
      if (vote) next[key] = { vote, reasons, note: text };
      else delete next[key];
      return { votes: next, reasons: old?.reasons ?? {} };
    });
    try {
      const result = await api<{ message?: string }>(
        `/api/jobs/${encodeURIComponent(job.id)}/clips/${encodeURIComponent(clip.id)}/vote`,
        { method: "PUT", body: JSON.stringify({ vote, reasons, note: text }) },
      );
      if (result?.message) onNotice(result.message);
      return true;
    } catch (caught) {
      queryClient.setQueryData(["clip-votes"], before);
      onNotice(caught instanceof Error ? caught.message : "Could not save your rating.");
      return false;
    }
  };

  const rate = (job: JobSummary, clip: ClipSummary, value: 1 | -1) => {
    const current = votes[`${job.id}:${clip.id}`];
    if (value === 1) {
      if (current?.vote === 1) void save(job, clip, 0);
      else
        void save(job, clip, 1).then(
          (ok) => ok && onNotice("Thanks. We'll look for more clips like this one."),
        );
      return;
    }
    setPicked(current?.vote === -1 ? current.reasons : []);
    setNote(current?.vote === -1 ? current.note : "");
    setVoting({ job, clip });
  };
  const send = async (withReasons: boolean, thenEdit = false) => {
    if (!voting) return;
    const target = voting;
    setVoting(null);
    const ok = await save(
      target.job,
      target.clip,
      -1,
      withReasons ? picked : [],
      withReasons ? note : "",
    );
    if (ok && withReasons) onNotice("Thanks, that helps.");
    if (thenEdit) onFixInEditor?.(target.job, target.clip);
  };
  const takeBack = () => {
    if (!voting) return;
    const target = voting;
    setVoting(null);
    void save(target.job, target.clip, 0);
  };
  const hadDislike = voting ? votes[`${voting.job.id}:${voting.clip.id}`]?.vote === -1 : false;

  const dialog = voting && (
    <Modal
      title="What's wrong with this clip?"
      description="Tick what fits. It helps us pick and edit better clips for you."
      onClose={() => setVoting(null)}
      footer={
        <>
          {hadDislike ? (
            <button className="button" type="button" onClick={takeBack}>
              Take back
            </button>
          ) : (
            <button className="button" type="button" onClick={() => void send(false)}>
              Skip
            </button>
          )}
          {onFixInEditor && voting.clip.status === "done" && (
            <button className="button" type="button" onClick={() => void send(true, true)}>
              Send and fix in editor
            </button>
          )}
          <button
            className="button button--primary"
            type="button"
            data-autofocus
            onClick={() => void send(true)}
          >
            Send
          </button>
        </>
      }
    >
      <div className="modal__options">
        {Object.entries(query.data?.reasons ?? {}).map(([key, label]) => (
          <label key={key}>
            <input
              type="checkbox"
              checked={picked.includes(key)}
              onChange={(event) =>
                setPicked((current) =>
                  event.target.checked ? [...current, key] : current.filter((item) => item !== key),
                )
              }
            />
            {label}
          </label>
        ))}
      </div>
      <label className="modal__field">
        What should we improve? <small>(optional)</small>
        <textarea
          rows={2}
          maxLength={1000}
          value={note}
          onChange={(event) => setNote(event.target.value)}
        />
      </label>
    </Modal>
  );

  return { votes, rate, dialog };
}
