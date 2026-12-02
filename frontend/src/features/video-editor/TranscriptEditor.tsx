import { useMemo, useState } from "react";

/** The caption extras the server keeps beside the retyped words (see CAPTION_EXTRA in studio/editor.py). */
export interface CaptionData {
  edits: Record<string, string>;
  timing?: Record<string, [number, number]>;
  breaks?: Record<string, string>;
  highlight?: Record<string, boolean>;
  emoji?: Record<string, string>;
}
interface Word {
  s: number;
  e: number;
  w: string;
}

const EMOJI = ["🔥", "😂", "😮", "💯", "👏", "❤️"];
const MAX_NUDGE = 5;
/** A new line starts after this much silence, or after this many words. */
const LINE_GAP = 0.8;
const LINE_WORDS = 8;

export const wordKey = (seconds: number) => seconds.toFixed(2);
const stamp = (seconds: number) => {
  const total = Math.max(0, seconds);
  return `${Math.floor(total / 60)}:${(total % 60).toFixed(1).padStart(4, "0")}`;
};
const round = (value: number) => Math.round(value * 100) / 100;

/**
 * Every caption line, word by word. Click a time to play the line; click a word to change it (type over it, empty it
 * to take it out), then move it a little earlier or later, highlight it, put an emoji after it or start a new line.
 * `captions` is the edit as the server has it; `onChange` receives the whole next value (saved and undoable).
 */
export function TranscriptEditor<T extends CaptionData>({
  words,
  captions,
  onChange,
  onSeek,
}: {
  words: Word[];
  captions: T;
  onChange: (next: T) => void;
  onSeek: (seconds: number) => void;
}) {
  const [picked, setPicked] = useState("");
  const [find, setFind] = useState("");
  const [replace, setReplace] = useState("");
  const edits = captions.edits ?? {};
  const timing = captions.timing ?? {};
  const breaks = captions.breaks ?? {};
  const highlight = captions.highlight ?? {};
  const emoji = captions.emoji ?? {};

  const lines = useMemo(() => {
    const out: Word[][] = [];
    for (const word of words) {
      const last = out[out.length - 1];
      const before = last?.[last.length - 1];
      const start =
        !last ||
        breaks[wordKey(word.s)] === "new" ||
        last.length >= LINE_WORDS ||
        (before && word.s - before.e > LINE_GAP);
      if (start) out.push([word]);
      else last.push(word);
    }
    return out;
  }, [words, breaks]);

  const shownText = (word: Word) => edits[wordKey(word.s)] ?? word.w;
  const finder = find.trim().toLowerCase();
  const matching = (word: Word) =>
    Boolean(finder) &&
    edits[wordKey(word.s)] !== "" &&
    shownText(word).toLowerCase().includes(finder);
  const visible = finder ? lines.filter((line) => line.some(matching)) : lines;
  const gone = Object.values(edits).filter((value) => value === "").length;

  const patch = (change: Partial<CaptionData>) => onChange({ ...captions, ...change });
  const setEdit = (word: Word, value: string) => {
    const next = { ...edits };
    if (value === word.w) delete next[wordKey(word.s)];
    else next[wordKey(word.s)] = value;
    patch({ edits: next });
  };
  const nudge = (targets: Word[], delta: number) => {
    const next = { ...timing };
    for (const word of targets) {
      const key = wordKey(word.s);
      const [ds, de] = next[key] ?? [0, 0];
      const moved: [number, number] = [
        Math.max(-MAX_NUDGE, Math.min(MAX_NUDGE, round(ds + delta))),
        Math.max(-MAX_NUDGE, Math.min(MAX_NUDGE, round(de + delta))),
      ];
      if (moved[0] || moved[1]) next[key] = moved;
      else delete next[key];
    }
    patch({ timing: next });
  };
  const flag = <V,>(map: Record<string, V>, key: string, value: V | undefined) => {
    const next = { ...map };
    if (value === undefined || value === "") delete next[key];
    else next[key] = value;
    return next;
  };
  const replaceAll = () => {
    if (!finder) return;
    const pattern = new RegExp(find.trim().replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi");
    const next = { ...edits };
    for (const word of words) {
      if (next[wordKey(word.s)] === "") continue;
      const text = shownText(word);
      if (pattern.test(text)) {
        pattern.lastIndex = 0;
        const value = text.replace(pattern, replace);
        if (value === word.w) delete next[wordKey(word.s)];
        else next[wordKey(word.s)] = value;
      }
      pattern.lastIndex = 0;
    }
    patch({ edits: next });
  };

  const pickedWord = words.find((word) => wordKey(word.s) === picked);
  const pickedKey = pickedWord ? wordKey(pickedWord.s) : "";
  const hits = finder ? words.filter(matching).length : 0;

  return (
    <div className="transcript">
      <div className="transcript__find">
        <input
          type="search"
          value={find}
          placeholder="Find"
          aria-label="Find in the captions"
          onChange={(event) => setFind(event.target.value)}
        />
        <input
          type="text"
          value={replace}
          placeholder="Replace with"
          aria-label="Replace with"
          onChange={(event) => setReplace(event.target.value)}
        />
        <button
          type="button"
          className="button button--small"
          disabled={!hits}
          onClick={replaceAll}
        >
          Replace all
        </button>
      </div>
      {finder && (
        <p className="transcript__hint" aria-live="polite">
          {hits ? `${hits} word${hits === 1 ? "" : "s"} found` : "Nothing found"}
        </p>
      )}
      <div className="transcript__lines">
        {visible.slice(0, 300).map((line) => (
          <div className="transcript__line" key={line[0].s}>
            <div className="transcript__head">
              <button
                type="button"
                className="transcript__time"
                title="Play this line"
                onClick={() => onSeek(line[0].s)}
              >
                {stamp(line[0].s)}
              </button>
              <span>
                <button
                  type="button"
                  aria-label="Line earlier"
                  title="The whole line 0.05 s earlier"
                  onClick={() => nudge(line, -0.05)}
                >
                  −0.05 s
                </button>
                <button
                  type="button"
                  aria-label="Line later"
                  title="The whole line 0.05 s later"
                  onClick={() => nudge(line, 0.05)}
                >
                  +0.05 s
                </button>
              </span>
            </div>
            <div className="transcript__words">
              {line.map((word) => {
                const key = wordKey(word.s);
                const removed = edits[key] === "";
                if (removed)
                  return (
                    <button
                      type="button"
                      className="transcript__word is-gone"
                      key={key}
                      title="Taken out. Click to bring it back"
                      onClick={() => setEdit(word, word.w)}
                    >
                      {word.w}
                    </button>
                  );
                const text = shownText(word);
                return (
                  <span key={key} className="transcript__chip">
                    <input
                      className={`transcript__word${picked === key ? " is-picked" : ""}${
                        highlight[key] ? " is-highlight" : ""
                      }${matching(word) ? " is-hit" : ""}${edits[key] !== undefined ? " is-changed" : ""}`}
                      aria-label={`Caption word ${text}`}
                      size={Math.max(2, text.length)}
                      defaultValue={text}
                      key={`${key}:${text}`}
                      onFocus={() => {
                        setPicked(key);
                        onSeek(word.s);
                      }}
                      onBlur={(event) => {
                        const value = event.target.value.trim();
                        if (value !== text) setEdit(word, value);
                      }}
                      onKeyDown={(event) => {
                        if (event.key === "Enter") event.currentTarget.blur();
                      }}
                    />
                    {emoji[key] && <span aria-hidden="true">{emoji[key]}</span>}
                  </span>
                );
              })}
            </div>
            {pickedWord && line.includes(pickedWord) && (
              <div
                className="transcript__tools"
                role="group"
                aria-label={`Change the word ${shownText(pickedWord)}`}
              >
                <div>
                  <span className="transcript__hint">
                    {stamp(pickedWord.s + (timing[pickedKey]?.[0] ?? 0))} to{" "}
                    {stamp(pickedWord.e + (timing[pickedKey]?.[1] ?? 0))}
                  </span>
                  <button type="button" onClick={() => nudge([pickedWord], -0.05)}>
                    ◀ Earlier
                  </button>
                  <button type="button" onClick={() => nudge([pickedWord], 0.05)}>
                    Later ▶
                  </button>
                  {timing[pickedKey] && (
                    <button
                      type="button"
                      onClick={() => patch({ timing: flag(timing, pickedKey, undefined) })}
                    >
                      Original timing
                    </button>
                  )}
                </div>
                <div>
                  <button
                    type="button"
                    aria-pressed={Boolean(highlight[pickedKey])}
                    title="Show it in the look's keyword colour"
                    onClick={() =>
                      patch({
                        highlight: flag(
                          highlight,
                          pickedKey,
                          highlight[pickedKey] ? undefined : true,
                        ),
                      })
                    }
                  >
                    Highlight
                  </button>
                  <button
                    type="button"
                    aria-pressed={breaks[pickedKey] === "new"}
                    disabled={line[0] === pickedWord && breaks[pickedKey] !== "new"}
                    title={line[0] === pickedWord ? "It already starts a line" : undefined}
                    onClick={() =>
                      patch({
                        breaks: flag(
                          breaks,
                          pickedKey,
                          breaks[pickedKey] === "new" ? undefined : "new",
                        ),
                      })
                    }
                  >
                    {breaks[pickedKey] === "new" ? "Undo the line break" : "New line from here"}
                  </button>
                  <button type="button" onClick={() => setEdit(pickedWord, "")}>
                    Take out
                  </button>
                </div>
                <div>
                  <span className="transcript__hint">Emoji after it</span>
                  {EMOJI.map((value) => (
                    <button
                      type="button"
                      key={value}
                      aria-pressed={emoji[pickedKey] === value}
                      aria-label={`Emoji ${value}`}
                      onClick={() =>
                        patch({
                          emoji: flag(
                            emoji,
                            pickedKey,
                            emoji[pickedKey] === value ? undefined : value,
                          ),
                        })
                      }
                    >
                      {value}
                    </button>
                  ))}
                </div>
              </div>
            )}
          </div>
        ))}
        {finder && !visible.length && <p className="transcript__hint">No caption line has that.</p>}
      </div>
      {gone > 0 && (
        <button
          type="button"
          className="link-button"
          onClick={() => {
            const next = { ...edits };
            for (const key of Object.keys(next)) if (next[key] === "") delete next[key];
            patch({ edits: next });
          }}
        >
          Bring back {gone} taken-out word{gone === 1 ? "" : "s"}
        </button>
      )}
    </div>
  );
}
