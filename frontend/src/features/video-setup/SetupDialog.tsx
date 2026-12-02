import { AccountGroups } from "@/shared/components/AccountGroups";
import { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";

import { WebcamMarker } from "@/features/webcam/WebcamMarker";
import { fileStill } from "@/features/webcam/frame";
import { api } from "@/shared/api/client";
import type { PublishingAccountSummary, StatusResponse } from "@/shared/api/types";
import type {
  ClipOptions,
  DraftItem,
  QuoteResponse,
  RecipeResponse,
  WebcamDrafts,
} from "@/features/video-setup/types";

interface SetupDialogProps {
  items: DraftItem[];
  creator: string;
  status: StatusResponse;
  accounts: PublishingAccountSummary[];
  onClose: () => void;
  onCreate: (options: ClipOptions, webcams: WebcamDrafts) => Promise<void>;
  /** Choices to start from, such as the ones a video was made with. Only settings this form has are used. */
  initial?: Record<string, unknown>;
}

function minuteLabel(seconds: number) {
  if (!seconds) return "Length not known yet";
  const minutes = seconds / 60;
  return `about ${minutes < 10 ? Math.round(minutes * 10) / 10 : Math.round(minutes)} min`;
}

function Field({
  label,
  children,
  help,
}: {
  label: string;
  children: React.ReactNode;
  help?: string;
}) {
  return (
    <label className="setup-field">
      <span>{label}</span>
      {children}
      {help && <small>{help}</small>}
    </label>
  );
}

function Toggle({
  label,
  help,
  checked,
  onChange,
}: {
  label: string;
  help: string;
  checked: boolean;
  onChange: (value: boolean) => void;
}) {
  return (
    <label className="setup-toggle">
      <input
        type="checkbox"
        checked={checked}
        onChange={(event) => onChange(event.target.checked)}
      />
      <span>
        <strong>{label}</strong>
        <small>{help}</small>
      </span>
    </label>
  );
}

export function SetupDialog({
  items,
  creator,
  status,
  accounts,
  onClose,
  onCreate,
  initial,
}: SetupDialogProps) {
  const [recipe, setRecipe] = useState<RecipeResponse | null>(null);
  const [options, setOptions] = useState<ClipOptions | null>(null);
  const [quote, setQuote] = useState<QuoteResponse | null>(null);
  const [quoteBusy, setQuoteBusy] = useState(false);
  const [remember, setRemember] = useState(false);
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState("");
  const [fromMinute, setFromMinute] = useState("");
  const [toMinute, setToMinute] = useState("");
  // Facecam split: the webcam box marked for each video here, the picture taken, and which one is open
  const [webcams, setWebcams] = useState<WebcamDrafts>({});
  const [stills, setStills] = useState<Record<string, string>>({});
  const [marking, setMarking] = useState("");
  const [markError, setMarkError] = useState("");

  useEffect(() => {
    let live = true;
    api<RecipeResponse>(`/api/recipe${creator ? `?creator=${encodeURIComponent(creator)}` : ""}`)
      .then((value) => {
        if (!live) return;
        setRecipe(value);
        setRemember(value.remembered);
        const earlier = Object.fromEntries(
          Object.entries(initial ?? {}).filter(([key]) => key in value.options),
        );
        setOptions({
          ...value.options,
          ...earlier,
          edit: { ...value.edit },
        } as ClipOptions);
      })
      .catch(
        (caught) =>
          live &&
          setError(caught instanceof Error ? caught.message : "Could not load clip settings."),
      );
    return () => {
      live = false;
    };
  }, [creator]);

  const finalOptions = useMemo(() => {
    if (!options) return null;
    const next = { ...options };
    const start = Number(fromMinute);
    const end = Number(toMinute);
    if (start > 0) next.range_start = start * 60;
    else delete next.range_start;
    if (end > 0) next.range_end = end * 60;
    else delete next.range_end;
    return next;
  }, [fromMinute, options, toMinute]);

  useEffect(() => {
    if (!finalOptions) return;
    const timer = window.setTimeout(() => {
      setQuoteBusy(true);
      api<QuoteResponse>("/api/quote", {
        method: "POST",
        body: JSON.stringify({
          items: items.map((item) =>
            item.kind === "link" ? { url: item.url } : { duration: item.duration },
          ),
          options: finalOptions,
          creator,
        }),
      })
        .then(setQuote)
        .catch(() => setQuote(null))
        .finally(() => setQuoteBusy(false));
    }, 250);
    return () => window.clearTimeout(timer);
  }, [creator, finalOptions, items]);

  const set = <K extends keyof ClipOptions>(key: K, value: ClipOptions[K]) =>
    setOptions((current) => (current ? { ...current, [key]: value } : current));
  const rangeBad = Boolean(toMinute && Number(toMinute) <= (Number(fromMinute) || 0));
  const create = async () => {
    if (!finalOptions || rangeBad) return;
    setCreating(true);
    setError("");
    try {
      if (remember && !recipe?.studio) {
        const { range_start: _start, range_end: _end, edit, ...saved } = finalOptions;
        await api("/api/recipe", {
          method: "PUT",
          body: JSON.stringify({ options: saved, edit }),
        });
      }
      await onCreate(finalOptions, webcams);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not start these videos.");
      setCreating(false);
    }
  };

  const styles = Object.entries(status.styles || {});
  const layouts = Array.isArray(status.layouts) ? [] : Object.entries(status.layouts || {});
  const has = (feature: string) => status.plan?.feats[feature] !== false;
  const post = {
    autopost: false,
    accounts: [] as string[],
    post_min_score: 75,
    post_gap_min: 45,
    daily_cap: 6,
    post_order: "best",
    ...(options?.post || {}),
  };
  const setPost = (values: Partial<typeof post>) => options && set("post", { ...post, ...values });

  return createPortal(
    <div
      className="setup-backdrop"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !creating) onClose();
      }}
    >
      <section
        className="setup-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="clip-setup-title"
      >
        <header className="setup-dialog__head">
          <div>
            <p className="eyebrow">Before anything starts</p>
            <h2 id="clip-setup-title">Set up your clips</h2>
            <p>Choose how {items.length === 1 ? "this video is" : "these videos are"} clipped.</p>
          </div>
          <button
            type="button"
            className="setup-close"
            onClick={onClose}
            disabled={creating}
            aria-label="Close"
          >
            ×
          </button>
        </header>
        {!options || !recipe ? (
          <div className="setup-loading" aria-busy="true">
            {error || "Getting your saved settings…"}
          </div>
        ) : (
          <div className="setup-dialog__body">
            <main className="setup-sections">
              <section>
                <h3>Clipping</h3>
                <div className="setup-choice" role="radiogroup" aria-label="Who picks the moments">
                  <button
                    type="button"
                    aria-pressed={options.clip_mode === "ai"}
                    onClick={() => set("clip_mode", "ai")}
                  >
                    <strong>AI decides</strong>
                    <small>Recommended · finds moments that stand out</small>
                  </button>
                  <button
                    type="button"
                    aria-pressed={options.clip_mode === "custom"}
                    onClick={() => set("clip_mode", "custom")}
                  >
                    <strong>Custom</strong>
                    <small>Use your clip count and lengths</small>
                  </button>
                </div>
                {options.clip_mode === "ai" ? (
                  <Field label="Longest clip">
                    <select
                      value={options.ai_max_len}
                      onChange={(e) => set("ai_max_len", Number(e.target.value))}
                    >
                      <option value="30">30 seconds</option>
                      <option value="45">45 seconds</option>
                      <option value="60">60 seconds</option>
                      <option value="90">Up to 90 seconds</option>
                    </select>
                  </Field>
                ) : (
                  <div className="setup-grid">
                    <Field label="Clips, at most">
                      <input
                        type="number"
                        min={recipe.limits.max_clips[0]}
                        max={recipe.limits.max_clips[1]}
                        value={options.max_clips}
                        onChange={(e) => set("max_clips", Number(e.target.value))}
                      />
                    </Field>
                    <Field label="Shortest clip">
                      <input
                        type="number"
                        min={recipe.limits.min_len[0]}
                        max={recipe.limits.min_len[1]}
                        value={options.min_len}
                        onChange={(e) => set("min_len", Number(e.target.value))}
                      />
                    </Field>
                    <Field label="Longest clip">
                      <input
                        type="number"
                        min={recipe.limits.max_len[0]}
                        max={recipe.limits.max_len[1]}
                        value={options.max_len}
                        onChange={(e) => set("max_len", Number(e.target.value))}
                      />
                    </Field>
                  </div>
                )}
                <div className="setup-grid">
                  <Field label="From minute" help="Leave empty for the start">
                    <input
                      inputMode="numeric"
                      min="0"
                      type="number"
                      value={fromMinute}
                      onChange={(e) => setFromMinute(e.target.value)}
                    />
                  </Field>
                  <Field label="To minute" help="Leave empty for the end">
                    <input
                      inputMode="numeric"
                      min="0"
                      type="number"
                      value={toMinute}
                      onChange={(e) => setToMinute(e.target.value)}
                    />
                  </Field>
                  {has("reel") && (
                    <Field label="Highlight reel">
                      <select
                        value={options.reel}
                        onChange={(e) => set("reel", Number(e.target.value))}
                      >
                        <option value="0">Off</option>
                        <option value="30">30 seconds</option>
                        <option value="45">45 seconds</option>
                        <option value="60">60 seconds</option>
                      </select>
                    </Field>
                  )}
                </div>
                {rangeBad && (
                  <p className="setup-error" role="alert">
                    The end must be after the start.
                  </p>
                )}
              </section>
              <section>
                <h3>Captions and look</h3>
                <div className="setup-grid">
                  <Field label="Caption style">
                    <select value={options.style} onChange={(e) => set("style", e.target.value)}>
                      {styles.length ? (
                        styles.map(([id, name]) => (
                          <option value={id} key={id}>
                            {name}
                          </option>
                        ))
                      ) : (
                        <option value={options.style}>{options.style}</option>
                      )}
                    </select>
                  </Field>
                  <Field label="Framing">
                    <select value={options.layout} onChange={(e) => set("layout", e.target.value)}>
                      {layouts.length ? (
                        layouts.map(([id, name]) => (
                          <option value={id} key={id}>
                            {String(name)}
                          </option>
                        ))
                      ) : (
                        <option value={options.layout}>{options.layout}</option>
                      )}
                    </select>
                  </Field>
                  {options.layout === "split" &&
                    status.plan?.feats?.webcam !== false &&
                    status.plan?.feats?.split !== false && (
                      <div className="setup-webcams">
                        <strong>Webcam</strong>
                        <p>
                          Mark the webcam on a picture of the video, or leave it and it is looked
                          for in the video.
                        </p>
                        {items.map((item) => {
                          const name = item.kind === "link" ? item.preview.title : item.file.name;
                          return (
                            <div className="setup-webcams__row" key={item.id}>
                              <span title={name}>{name}</span>
                              <em>
                                {webcams[item.id] ? "Webcam marked" : "Looked for in the video"}
                              </em>
                              <button
                                type="button"
                                className="button button--small"
                                onClick={async () => {
                                  setMarkError("");
                                  if (item.kind === "file" && !stills[item.id]) {
                                    try {
                                      const url = await fileStill(item.file);
                                      setStills((current) => ({ ...current, [item.id]: url }));
                                    } catch (caught) {
                                      setMarkError(
                                        caught instanceof Error
                                          ? caught.message
                                          : "Could not take a picture of that video.",
                                      );
                                      return;
                                    }
                                  }
                                  setMarking(item.id);
                                }}
                              >
                                {webcams[item.id] ? "Change" : "Mark it"}
                              </button>
                            </div>
                          );
                        })}
                        {markError && <p className="setup-webcams__error">{markError}</p>}
                      </div>
                    )}
                  <Field label="Resolution">
                    <select
                      value={options.quality}
                      onChange={(e) => set("quality", Number(e.target.value))}
                    >
                      <option value="720">720p · faster</option>
                      <option value="1080">1080p · sharper</option>
                    </select>
                  </Field>
                  {has("vivid") && (
                    <Field label="Colour">
                      <select
                        value={options.color}
                        onChange={(e) => set("color", e.target.value as ClipOptions["color"])}
                      >
                        <option value="natural">Natural</option>
                        <option value="vivid">Vivid</option>
                      </select>
                    </Field>
                  )}
                </div>
                <Toggle
                  label="Beep bad words"
                  help="Swearing is beeped and masked in captions."
                  checked={options.bleep}
                  onChange={(value) => set("bleep", value)}
                />
              </section>
              <section>
                <h3>Sound and pace</h3>
                <div className="setup-toggles">
                  {has("enhance") && (
                    <Toggle
                      label="Enhance audio"
                      help="Clean up and even out the voice."
                      checked={options.enhance}
                      onChange={(value) => set("enhance", value)}
                    />
                  )}
                  {has("zoom") && (
                    <Toggle
                      label="Auto zoom"
                      help="A gentle push on key moments."
                      checked={options.zoom}
                      onChange={(value) => set("zoom", value)}
                    />
                  )}
                  {has("sfx") && (
                    <Toggle
                      label="Sound effects"
                      help="A soft pop and whoosh, under the voice."
                      checked={options.sfx}
                      onChange={(value) => set("sfx", value)}
                    />
                  )}
                  {has("transitions") && (
                    <Toggle
                      label="Transitions"
                      help="A quick soft flash where pauses were cut."
                      checked={options.transitions}
                      onChange={(value) => set("transitions", value)}
                    />
                  )}
                  <Toggle
                    label="Cut long pauses"
                    help="Quiet gaps are removed; laughs and game sound stay."
                    checked={options.edit.tight}
                    onChange={(value) => set("edit", { ...options.edit, tight: value })}
                  />
                </div>
                <div className="setup-grid">
                  {has("music") && (
                    <Field label="Music">
                      <select value={options.music} onChange={(e) => set("music", e.target.value)}>
                        <option value="off">Off</option>
                        <option value="auto">Auto · fits each clip</option>
                        {recipe.music
                          .filter((m) => m.ready)
                          .map((m) => (
                            <option value={m.id} key={m.id}>
                              {m.name}
                            </option>
                          ))}
                      </select>
                    </Field>
                  )}
                  <Field label="Speed">
                    <select
                      value={options.edit.speed}
                      onChange={(e) =>
                        set("edit", {
                          ...options.edit,
                          speed: Number(e.target.value),
                        })
                      }
                    >
                      {recipe.speeds.map((speed) => (
                        <option value={speed} key={speed}>
                          {speed === 1 ? "Normal" : `${speed}×`}
                        </option>
                      ))}
                    </select>
                  </Field>
                </div>
              </section>
              {has("autopost") && (
                <section>
                  <h3>Publishing</h3>
                  <Toggle
                    label="Publish good clips automatically"
                    help="Clips that pass review are scheduled to your selected accounts."
                    checked={Boolean(post.autopost)}
                    onChange={(value) => setPost({ autopost: value })}
                  />
                  {Boolean(post.autopost) && (
                    <>
                      {accounts.length ? (
                        <AccountGroups
                          accounts={accounts}
                          selected={post.accounts}
                          onChange={(ids) => setPost({ accounts: ids })}
                        />
                      ) : (
                        <p>Connect a publishing account in Settings first.</p>
                      )}
                      <div className="setup-grid">
                        <Field label="Minimum score">
                          <input
                            type="number"
                            min="0"
                            max="100"
                            value={post.post_min_score}
                            onChange={(e) =>
                              setPost({
                                post_min_score: Number(e.target.value),
                              })
                            }
                          />
                        </Field>
                        <Field label="Minutes between posts">
                          <input
                            type="number"
                            min="1"
                            value={post.post_gap_min}
                            onChange={(e) => setPost({ post_gap_min: Number(e.target.value) })}
                          />
                        </Field>
                        <Field label="Daily limit">
                          <input
                            type="number"
                            min="1"
                            max="50"
                            value={post.daily_cap}
                            onChange={(e) => setPost({ daily_cap: Number(e.target.value) })}
                          />
                        </Field>
                      </div>
                    </>
                  )}
                </section>
              )}
            </main>
            <aside className="setup-summary">
              <h3>Summary</h3>
              <ul>
                <li>
                  {options.clip_mode === "ai"
                    ? `AI picks up to ${recipe.limits.max_clips[1]} clips`
                    : `Up to ${options.max_clips} clips, ${options.min_len}–${options.max_len} seconds`}
                </li>
                <li>{status.styles[options.style] || options.style} captions</li>
                <li>
                  {String(
                    (status.layouts as Record<string, unknown>)[options.layout] || options.layout,
                  )}{" "}
                  at {options.quality}p
                </li>
                <li>{options.bleep ? "Bad words beeped" : "Bad words unchanged"}</li>
              </ul>
              <div className="setup-quote" aria-live="polite">
                <span>Video to process</span>
                <strong>{quoteBusy ? "Working it out…" : minuteLabel(quote?.seconds || 0)}</strong>
              </div>
              {quote?.warning && (
                <p className="setup-warning" role="alert">
                  {quote.warning}
                </p>
              )}
              {error && (
                <p className="setup-error" role="alert">
                  {error}
                </p>
              )}
              {!recipe.studio && (
                <label className="setup-remember">
                  <input
                    type="checkbox"
                    checked={remember}
                    onChange={(e) => setRemember(e.target.checked)}
                  />{" "}
                  Remember these settings
                </label>
              )}
              <button
                className="button button--primary setup-create"
                type="button"
                disabled={creating || rangeBad}
                onClick={() => void create()}
              >
                {creating
                  ? "Starting…"
                  : items.length > 1
                    ? `Create (${items.length} videos)`
                    : "Create"}
              </button>
              <small>Nothing is processed until you press Create.</small>
            </aside>
          </div>
        )}
      </section>
      {marking &&
        (() => {
          const item = items.find((value) => value.id === marking);
          if (!item) return null;
          const isLink = item.kind === "link";
          return (
            <WebcamMarker
              help="Drag a box over the webcam on this picture. Every Facecam split clip shows it big, with the game in the other part."
              picture={isLink ? "/api/setup/frame" : stills[item.id]}
              pictureInit={
                isLink
                  ? {
                      method: "POST",
                      headers: { "Content-Type": "application/json" },
                      body: JSON.stringify({ url: item.url }),
                    }
                  : undefined
              }
              findUrl={isLink ? "/api/setup/find-webcam" : undefined}
              findBody={isLink ? { url: item.url } : undefined}
              cam={webcams[item.id]?.cam ?? null}
              game={webcams[item.id]?.game ?? null}
              onClose={() => setMarking("")}
              onSave={async (cam, game) => {
                setWebcams((current) => {
                  const next = { ...current };
                  if (cam) next[item.id] = { cam, game };
                  else delete next[item.id];
                  return next;
                });
              }}
            />
          );
        })()}
    </div>,
    document.body,
  );
}
