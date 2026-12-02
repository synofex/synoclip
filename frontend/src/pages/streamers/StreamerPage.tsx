import { AccountGroups } from "@/shared/components/AccountGroups";
import { useEffect, useState } from "react";
import { Link, Navigate, useLocation, useNavigate, useParams } from "react-router-dom";

import { openAddStreamer } from "@/features/streamers/AddStreamerDialog";
import { WebcamMarker } from "@/features/webcam/WebcamMarker";
import type { Box } from "@/features/webcam/box";
import { Icon } from "@/layout/Icon";
import { api } from "@/shared/api/client";
import type { CreatorSummary, JobSummary } from "@/shared/api/types";
import { useAppState } from "@/state/AppStateProvider";
import "@/pages/streamers/StreamerPage.css";
import { ask, askText } from "@/shared/components/dialogs";

const platforms = {
  youtube: { name: "YouTube", hint: "https://www.youtube.com/@name" },
  twitch: { name: "Twitch", hint: "https://www.twitch.tv/name" },
  kick: { name: "Kick", hint: "https://kick.com/name" },
  bilibili: { name: "Bilibili", hint: "https://space.bilibili.com/123456" },
} as const;

type Platform = keyof typeof platforms;

function channelMap(creator: CreatorSummary) {
  return !Array.isArray(creator.channels) && creator.channels ? { ...creator.channels } : {};
}

function playerUrl(platform = "", embed = "") {
  if (!embed) return "";
  if (platform === "youtube")
    return `https://www.youtube-nocookie.com/embed/${encodeURIComponent(embed)}?autoplay=1&mute=1&playsinline=1`;
  if (platform === "twitch")
    return `https://player.twitch.tv/?channel=${encodeURIComponent(embed)}&parent=${encodeURIComponent(window.location.hostname)}&muted=true&autoplay=true`;
  if (platform === "kick")
    return `https://player.kick.com/${encodeURIComponent(embed)}?muted=true&autoplay=true`;
  return "";
}

function relative(timestamp: number) {
  const seconds = Math.max(0, Date.now() / 1000 - timestamp);
  if (seconds < 60) return "just now";
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86_400) return `${Math.floor(seconds / 3600)} h ago`;
  return new Date(timestamp * 1000).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
  });
}

/** The old address of "Add a streamer": show the dialog over the dashboard instead of a page of its own. */
function NewStreamer() {
  useEffect(() => openAddStreamer(), []);
  return <Navigate to="/app" replace />;
}

function LiveStatus({ creator, job }: { creator: CreatorSummary; job?: JobSummary }) {
  const { refreshSync } = useAppState();
  const [busy, setBusy] = useState("");
  const [seconds, setSeconds] = useState(30);
  const [message, setMessage] = useState("");
  const channels = channelMap(creator);
  const liveProfiles = Object.entries(creator.profiles || {}).filter(
    ([platform, profile]) => profile.live && channels[platform] === profile.channel,
  );
  const start = async (channel = "") => {
    setBusy("start");
    setMessage("");
    try {
      await api(`/api/creators/${encodeURIComponent(creator.id)}/live`, {
        method: "POST",
        body: JSON.stringify({ channel }),
      });
      await refreshSync();
    } catch (caught) {
      setMessage(caught instanceof Error ? caught.message : "Could not start capturing.");
    } finally {
      setBusy("");
    }
  };
  const stop = async () => {
    if (
      !creator.live_job ||
      !(await ask({
        title: "End this live capture?",
        message: "Clips already made stay in the Library.",
        confirmLabel: "End capture",
        danger: true,
      }))
    )
      return;
    setBusy("stop");
    try {
      await api(`/api/live/${encodeURIComponent(creator.live_job)}/stop`, {
        method: "POST",
        body: "{}",
      });
      await refreshSync();
    } catch (caught) {
      setMessage(caught instanceof Error ? caught.message : "Could not stop this capture.");
    } finally {
      setBusy("");
    }
  };
  const clipNow = async () => {
    if (!creator.live_job) return;
    setBusy("clip");
    setMessage("");
    try {
      await api(`/api/live/${encodeURIComponent(creator.live_job)}/clip`, {
        method: "POST",
        body: JSON.stringify({ seconds }),
      });
      setMessage(`The last ${seconds} seconds are being made into a clip.`);
      await refreshSync();
    } catch (caught) {
      setMessage(caught instanceof Error ? caught.message : "Could not grab that moment.");
    } finally {
      setBusy("");
    }
  };
  if (creator.live_job) {
    const live = job?.live as
      | {
          elapsed?: number;
          lag?: number;
          reviewing?: boolean;
          next_review?: number;
        }
      | undefined;
    const ready = job?.clips?.filter((clip) => clip.status === "done").length || 0;
    const making =
      job?.clips?.filter((clip) => ["queued", "rendering"].includes(clip.status || "")).length || 0;
    const player = playerUrl(creator.live_rec?.platform, creator.live_rec?.embed);
    return (
      <section className="live-capture surface">
        <header>
          <div>
            <span className="live-dot" />
            Capturing now
          </div>
          <button
            className="library-text-button is-danger"
            type="button"
            disabled={busy === "stop"}
            onClick={() => void stop()}
          >
            End capture
          </button>
        </header>
        <div className="live-capture__body">
          {creator.show_screen !== false && player ? (
            <iframe
              className="live-capture__player"
              src={player}
              allow="autoplay; fullscreen; picture-in-picture"
              allowFullScreen
              title={`${creator.name || "Streamer"} live stream`}
            />
          ) : (
            <span className="live-capture__screen">
              <Icon name="commercial" />
              <small>
                {creator.show_screen === false
                  ? "Live screen hidden in Settings"
                  : creator.live_rec?.title || "Live stream"}
              </small>
            </span>
          )}
          <div className="live-capture__details">
            <h2>{creator.live_rec?.title || `${creator.name || "Streamer"} is live`}</h2>
            <div className="live-metrics">
              <span>
                <small>Captured</small>
                <strong>{Math.floor((live?.elapsed || 0) / 60)} min</strong>
              </span>
              <span>
                <small>Sync</small>
                <strong>
                  {live?.lag == null
                    ? "Starting"
                    : live.lag <= 1
                      ? "Live"
                      : `${Math.round(live.lag)}s behind`}
                </strong>
              </span>
              <span>
                <small>Clips</small>
                <strong>
                  {ready}
                  {making ? ` +${making}` : ""}
                </strong>
              </span>
              <span>
                <small>AI review</small>
                <strong>
                  {live?.reviewing
                    ? "Reviewing"
                    : live?.next_review != null
                      ? `in ${Math.ceil(live.next_review / 60)} min`
                      : "Listening"}
                </strong>
              </span>
            </div>
            <div className="grab-moment">
              <label>
                Grab last{" "}
                <select
                  value={seconds}
                  onChange={(event) => setSeconds(Number(event.target.value))}
                >
                  <option value="15">15 seconds</option>
                  <option value="30">30 seconds</option>
                  <option value="60">60 seconds</option>
                  <option value="90">90 seconds</option>
                </select>
              </label>
              <button
                className="button button--primary"
                type="button"
                disabled={busy === "clip"}
                onClick={() => void clipNow()}
              >
                <Icon name="commercial" />
                {busy === "clip" ? "Grabbing…" : "Grab moment"}
              </button>
            </div>
          </div>
        </div>
        {message && (
          <p className="streamer-message" role="status">
            {message}
          </p>
        )}
      </section>
    );
  }
  const available = liveProfiles.length
    ? liveProfiles
    : Object.entries(channels).map(([platform, channel]) => [platform, { channel }] as const);
  return (
    <section className="live-ready surface">
      <div>
        <p className="eyebrow">Live capture</p>
        <h2>
          {liveProfiles.length
            ? `${creator.name || "Streamer"} is live`
            : "Ready when they go live"}
        </h2>
        <p>
          {liveProfiles.length
            ? "Start capture and Syno Clips will review the stream continuously."
            : creator.auto_watch
              ? "Auto-capture is on. Syno Clips checks the linked channels and starts by itself."
              : "Start manually, or turn on auto-capture in Settings."}
        </p>
      </div>
      <div className="live-ready__actions">
        {available.length ? (
          available.map(([platform, profile]) => (
            <button
              className={`button ${liveProfiles.some(([key]) => key === platform) ? "button--primary" : "button--small"}`}
              type="button"
              disabled={busy === "start"}
              onClick={() => void start(profile.channel || "")}
              key={platform}
            >
              {liveProfiles.some(([key]) => key === platform) && <span className="live-dot" />}
              Capture {platforms[platform as Platform]?.name || platform}
            </button>
          ))
        ) : (
          <Link
            className="button button--primary"
            to={`/app/creators/${encodeURIComponent(creator.id)}/setup`}
          >
            Link a channel
          </Link>
        )}
      </div>
      {message && (
        <p className="streamer-error" role="alert">
          {message}
        </p>
      )}
    </section>
  );
}

function StreamerOverview({ creator }: { creator: CreatorSummary }) {
  const { snapshot } = useAppState();
  const jobs = snapshot.jobs.filter((job) => job.creator === creator.id);
  const liveJob = jobs.find((job) => job.id === creator.live_job);
  const ready = jobs
    .flatMap((job) =>
      (job.clips || []).filter((clip) => clip.status === "done").map((clip) => ({ job, clip })),
    )
    .slice(0, 8);
  return (
    <div className="streamer-overview">
      <LiveStatus creator={creator} job={liveJob} />
      <section className="streamer-section">
        <header>
          <h2>Recent clips</h2>
          <Link to="/app/videos">Open Library</Link>
        </header>
        {ready.length ? (
          <div className="streamer-clips">
            {ready.map(({ job, clip }) => (
              <Link
                to={`/app/videos/${encodeURIComponent(job.id)}/clips/${encodeURIComponent(clip.id)}`}
                key={`${job.id}:${clip.id}`}
              >
                <span>
                  {clip.cover ? (
                    <img src={`/media/${job.id}/${clip.cover}?v=${clip.version || 0}`} alt="" />
                  ) : (
                    <Icon name="commercial" />
                  )}
                  {clip.score && <b>{clip.score}</b>}
                </span>
                <strong>{clip.title || clip.hook || "Untitled clip"}</strong>
              </Link>
            ))}
          </div>
        ) : (
          <div className="streamer-empty surface">
            <Icon name="commercial" />
            <strong>No clips yet</strong>
            <span>Capture a live stream or add one of this streamer's videos.</span>
          </div>
        )}
      </section>
      <section className="streamer-section">
        <header>
          <h2>Activity</h2>
          <Link to={`/app/creators/${encodeURIComponent(creator.id)}/activity`}>See all</Link>
        </header>
        <div className="streamer-log surface">
          {creator.log?.length ? (
            creator.log.slice(0, 8).map((row, index) => (
              <div key={`${row.t}:${index}`}>
                <span />
                <p>
                  {row.msg}
                  <small>{relative(row.t)}</small>
                </p>
              </div>
            ))
          ) : (
            <p>No activity yet.</p>
          )}
        </div>
      </section>
    </div>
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
    <label className="streamer-toggle">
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

function asBox(value: unknown): Box | null {
  return Array.isArray(value) &&
    value.length === 4 &&
    value.every((n) => typeof n === "number" && Number.isFinite(n))
    ? (value as Box)
    : null;
}

function StreamerSettings({ creator }: { creator: CreatorSummary }) {
  const { snapshot, refreshSync } = useAppState();
  const navigate = useNavigate();
  const [draft, setDraft] = useState<CreatorSummary>({
    ...creator,
    channels: channelMap(creator),
    accounts: [...(creator.accounts || [])],
  });
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [marking, setMarking] = useState(false);
  useEffect(
    () =>
      setDraft({
        ...creator,
        channels: channelMap(creator),
        accounts: [...(creator.accounts || [])],
      }),
    [creator],
  );
  const set = <K extends keyof CreatorSummary>(key: K, value: CreatorSummary[K]) =>
    setDraft((current) => ({ ...current, [key]: value }));
  const channels = channelMap(draft);
  const setChannel = (platform: Platform, value: string) => {
    const next = { ...channels };
    if (value.trim()) next[platform] = value;
    else delete next[platform];
    set("channels", next);
  };
  const save = async () => {
    setBusy(true);
    setMessage("");
    try {
      await api(`/api/creators/${encodeURIComponent(creator.id)}`, {
        method: "PUT",
        body: JSON.stringify(draft),
      });
      await refreshSync();
      setMessage("Streamer settings saved.");
    } catch (caught) {
      setMessage(caught instanceof Error ? caught.message : "Could not save these settings.");
    } finally {
      setBusy(false);
    }
  };
  const remove = async () => {
    const typed = await askText({
      title: `Remove ${creator.name}?`,
      message:
        "This removes the streamer, their settings and all their videos with every clip, for good. It cannot be undone.",
      label: "Name",
      mustType: creator.name,
      confirmLabel: "Remove streamer",
      danger: true,
    });
    if (typed !== creator.name) return;
    await api(`/api/creators/${encodeURIComponent(creator.id)}`, {
      method: "DELETE",
    });
    await refreshSync();
    navigate("/app");
  };
  return (
    <div className="streamer-settings">
      <section className="streamer-settings__section surface">
        <header>
          <span>
            <Icon name="streamers" />
          </span>
          <div>
            <h2>Channels</h2>
            <p>Where live captures and videos come from.</p>
          </div>
        </header>
        <div className="channel-list">
          {(Object.keys(platforms) as Platform[]).map((platform) => (
            <label key={platform}>
              <strong>{platforms[platform].name}</strong>
              <input
                value={channels[platform] || ""}
                onChange={(event) => setChannel(platform, event.target.value)}
                placeholder={platforms[platform].hint}
              />
            </label>
          ))}
        </div>
        <Toggle
          label="Start clipping when they go live"
          help="Checks linked channels and starts capturing automatically."
          checked={Boolean(draft.auto_watch)}
          onChange={(value) => set("auto_watch", value)}
        />
        <Toggle
          label="Show the live screen"
          help="Turn off to use less browser data while capturing."
          checked={draft.show_screen !== false}
          onChange={(value) => set("show_screen", value)}
        />
      </section>
      <section className="streamer-settings__section surface">
        <header>
          <span>
            <Icon name="activity" />
          </span>
          <div>
            <h2>Live clipping</h2>
            <p>How the AI finds moments while the stream runs.</p>
          </div>
        </header>
        <div className="streamer-mode">
          <button
            type="button"
            aria-pressed={draft.clip_mode === "ai"}
            onClick={() => set("clip_mode", "ai")}
          >
            <strong>AI decides</strong>
            <small>Recommended</small>
          </button>
          <button
            type="button"
            aria-pressed={draft.clip_mode !== "ai"}
            onClick={() => set("clip_mode", "custom")}
          >
            <strong>Custom</strong>
            <small>Your numbers</small>
          </button>
        </div>
        <div className="streamer-fields">
          <label>
            Review every
            <select
              value={draft.ai_every_min || 3}
              onChange={(event) => set("ai_every_min", Number(event.target.value))}
            >
              <option value="1">1 minute</option>
              <option value="2">2 minutes</option>
              <option value="3">3 minutes</option>
              <option value="5">5 minutes</option>
              <option value="10">10 minutes</option>
            </select>
          </label>
          <label>
            Most clips per hour
            <input
              type="number"
              min="1"
              max="60"
              value={draft.live_per_hour || 4}
              onChange={(event) => set("live_per_hour", Number(event.target.value))}
            />
          </label>
          <label>
            Trigger words
            <input
              value={draft.trigger_words || ""}
              onChange={(event) => set("trigger_words", event.target.value)}
            />
          </label>
          <label>
            Speech language
            <select
              value={draft.live_lang || "auto"}
              onChange={(event) => set("live_lang", event.target.value)}
            >
              <option value="auto">Automatic</option>
              <option value="en">English</option>
              <option value="ur">Urdu</option>
              <option value="hi">Hindi</option>
              <option value="pa">Punjabi</option>
              <option value="es">Spanish</option>
              <option value="ar">Arabic</option>
            </select>
          </label>
        </div>
      </section>
      <section className="streamer-settings__section surface">
        <header>
          <span>
            <Icon name="commercial" />
          </span>
          <div>
            <h2>Clip look</h2>
            <p>Defaults for this streamer's clips.</p>
          </div>
        </header>
        <div className="streamer-fields">
          <label>
            Caption style
            <select
              value={draft.style || "soft"}
              onChange={(event) => set("style", event.target.value)}
            >
              {Object.entries(snapshot.status?.styles || {}).map(([id, name]) => (
                <option value={id} key={id}>
                  {name}
                </option>
              ))}
            </select>
          </label>
          <label>
            Framing
            <select
              value={draft.layout || "face"}
              onChange={(event) => set("layout", event.target.value)}
            >
              {Object.entries(
                Array.isArray(snapshot.status?.layouts) ? {} : snapshot.status?.layouts || {},
              ).map(([id, name]) => (
                <option value={id} key={id}>
                  {String(name)}
                </option>
              ))}
            </select>
          </label>
          <label>
            {draft.clip_mode === "ai" ? "Longest AI clip" : "Longest clip"}
            <input
              type="number"
              min={draft.clip_mode === "ai" ? 20 : 10}
              max={draft.clip_mode === "ai" ? 90 : 180}
              value={draft.clip_mode === "ai" ? draft.ai_max_len || 90 : draft.max_len || 60}
              onChange={(event) =>
                set(draft.clip_mode === "ai" ? "ai_max_len" : "max_len", Number(event.target.value))
              }
            />
          </label>
          {draft.clip_mode !== "ai" && (
            <label>
              Shortest clip
              <input
                type="number"
                min="5"
                max="120"
                value={draft.min_len || 15}
                onChange={(event) => set("min_len", Number(event.target.value))}
              />
            </label>
          )}
          <label>
            Clips per video
            <input
              type="number"
              min="1"
              max="20"
              value={draft.max_clips || 6}
              onChange={(event) => set("max_clips", Number(event.target.value))}
            />
          </label>
          <label>
            Music
            <select
              value={draft.music || ""}
              onChange={(event) => set("music", event.target.value)}
            >
              <option value="">Off</option>
              <option value="auto">Automatic</option>
            </select>
          </label>
          <label>
            Colour
            <select
              value={draft.color || ""}
              onChange={(event) => set("color", event.target.value)}
            >
              <option value="">Natural</option>
              <option value="vivid">Vivid</option>
            </select>
          </label>
          {draft.layout === "split" && (
            <>
              <label>
                Webcam position
                <select
                  value={draft.facecam_pos || "top"}
                  onChange={(event) => set("facecam_pos", event.target.value)}
                >
                  <option value="top">On top</option>
                  <option value="bottom">At the bottom</option>
                </select>
              </label>
              <label>
                Webcam timing
                <select
                  value={draft.facecam_sync || 0}
                  onChange={(event) => set("facecam_sync", Number(event.target.value))}
                >
                  <option value="-500">0.5s earlier</option>
                  <option value="-250">0.25s earlier</option>
                  <option value="0">As recorded</option>
                  <option value="250">0.25s later</option>
                  <option value="500">0.5s later</option>
                </select>
              </label>
            </>
          )}
        </div>
        {draft.layout === "split" && (
          <p className="streamer-settings__note">
            {Array.isArray(creator.facecam_cam)
              ? "Webcam marked. Facecam split clips of this streamer use that box."
              : "No webcam box yet: it is looked for in each video."}{" "}
            <button type="button" className="library-text-button" onClick={() => setMarking(true)}>
              {Array.isArray(creator.facecam_cam) ? "Change" : "Mark it"}
            </button>
          </p>
        )}
        <Toggle
          label="Beep bad words"
          help="Masks the word in captions and adds a soft beep."
          checked={draft.bleep !== false}
          onChange={(value) => set("bleep", value)}
        />
        <Toggle
          label="Sound effects"
          help="Soft effects on headings and cuts."
          checked={Boolean(draft.sfx)}
          onChange={(value) => set("sfx", value)}
        />
        <Toggle
          label="Transitions"
          help="A quick soft flash where pauses were cut."
          checked={Boolean(draft.transitions)}
          onChange={(value) => set("transitions", value)}
        />
        <details className="streamer-more">
          <summary>Bad word options</summary>
          <div className="streamer-fields">
            <label>
              Sound
              <select
                value={draft.bleep_sound || "beep"}
                onChange={(event) =>
                  set("bleep_sound", event.target.value as CreatorSummary["bleep_sound"])
                }
              >
                <option value="beep">Short beep</option>
                <option value="silence">Silence only</option>
              </select>
            </label>
            <label>
              In captions
              <select
                value={draft.bleep_caps || "mask"}
                onChange={(event) =>
                  set("bleep_caps", event.target.value as CreatorSummary["bleep_caps"])
                }
              >
                <option value="mask">First letter and stars</option>
                <option value="hide">Leave the word out</option>
                <option value="show">Show the word</option>
              </select>
            </label>
            <label>
              Also beep these words
              <input
                value={(draft.bleep_extra || []).join(", ")}
                onChange={(event) =>
                  set(
                    "bleep_extra",
                    event.target.value
                      .split(",")
                      .map((value) => value.trim())
                      .filter(Boolean),
                  )
                }
                placeholder="word, another word"
              />
            </label>
          </div>
        </details>
      </section>
      <section className="streamer-settings__section surface">
        <header>
          <span>
            <Icon name="schedule" />
          </span>
          <div>
            <h2>Publishing</h2>
            <p>Choose where strong clips go.</p>
          </div>
        </header>
        <Toggle
          label="Publish good clips automatically"
          help="Only clips above the chosen score are scheduled."
          checked={Boolean(draft.autopost)}
          onChange={(value) => set("autopost", value)}
        />
        {snapshot.publishingAccounts.length ? (
          <AccountGroups
            accounts={snapshot.publishingAccounts}
            selected={draft.accounts || []}
            onChange={(ids) => set("accounts", ids)}
          />
        ) : (
          <p>No publishing accounts connected yet.</p>
        )}
        <div className="streamer-fields">
          <label>
            Minimum score
            <input
              type="number"
              min="0"
              max="100"
              value={draft.post_min_score || 75}
              onChange={(event) => set("post_min_score", Number(event.target.value))}
            />
          </label>
          <label>
            Minutes between posts
            <input
              type="number"
              min="5"
              value={draft.post_gap_min || 45}
              onChange={(event) => set("post_gap_min", Number(event.target.value))}
            />
          </label>
          <label>
            Daily limit
            <input
              type="number"
              min="1"
              max="50"
              value={draft.daily_cap || 6}
              onChange={(event) => set("daily_cap", Number(event.target.value))}
            />
          </label>
          <label>
            Visibility
            <select
              value={draft.privacy || "public"}
              onChange={(event) => set("privacy", event.target.value)}
            >
              <option value="public">Public</option>
              <option value="unlisted">Unlisted</option>
              <option value="private">Private</option>
            </select>
          </label>
          <label>
            Text added to every post
            <input
              value={draft.post_footer || ""}
              onChange={(event) => set("post_footer", event.target.value)}
              placeholder="Clipped from @streamer"
            />
          </label>
        </div>
      </section>
      <section className="streamer-settings__section surface">
        <header>
          <span>
            <Icon name="activity" />
          </span>
          <div>
            <h2>Hashtags</h2>
            <p>Extra context added to publishing captions.</p>
          </div>
        </header>
        <div className="streamer-fields">
          <label>
            Channel topic
            <select
              value={draft.niche || "other"}
              onChange={(event) => set("niche", event.target.value)}
            >
              {[
                "gaming",
                "podcast",
                "comedy",
                "education",
                "business",
                "tech",
                "sports",
                "music",
                "lifestyle",
                "news",
                "other",
              ].map((value) => (
                <option value={value} key={value}>
                  {value.charAt(0).toUpperCase() + value.slice(1)}
                </option>
              ))}
            </select>
          </label>
          <label>
            Always add
            <input
              value={(draft.always_tags || []).join(", ")}
              onChange={(event) =>
                set(
                  "always_tags",
                  event.target.value
                    .split(",")
                    .map((value) => value.trim())
                    .filter(Boolean),
                )
              }
              placeholder="YourChannel, YourShow"
            />
          </label>
          <label>
            Never use
            <input
              value={(draft.never_tags || []).join(", ")}
              onChange={(event) =>
                set(
                  "never_tags",
                  event.target.value
                    .split(",")
                    .map((value) => value.trim())
                    .filter(Boolean),
                )
              }
            />
          </label>
        </div>
      </section>
      <section className="streamer-settings__section streamer-danger surface">
        <div>
          <h2>Remove streamer</h2>
          <p>Deletes this streamer, their videos and every clip permanently.</p>
        </div>
        <button className="button button--small" type="button" onClick={() => void remove()}>
          Remove streamer
        </button>
      </section>
      <div className="streamer-save">
        <span role="status">{message}</span>
        <button
          className="button button--primary"
          type="button"
          disabled={busy}
          onClick={() => void save()}
        >
          {busy ? "Saving…" : "Save settings"}
        </button>
      </div>
      {marking && (
        <WebcamMarker
          help={`Drag a box over ${creator.name || "the streamer"}'s webcam on this picture of their stream. Every Facecam split clip shows it big, with the game in the other part. You can also mark the part of the game to show.`}
          picture={`/api/creators/${encodeURIComponent(creator.id)}/frame`}
          findUrl={`/api/creators/${encodeURIComponent(creator.id)}/find-webcam`}
          cam={asBox(creator.facecam_cam)}
          game={asBox(creator.facecam_game)}
          onClose={() => setMarking(false)}
          onSave={async (cam, game) => {
            await api(`/api/creators/${encodeURIComponent(creator.id)}`, {
              method: "PUT",
              body: JSON.stringify({ facecam_cam: cam, facecam_game: game, layout: "split" }),
            });
            await refreshSync();
            setMessage("Webcam marked. Facecam split clips of this streamer use it.");
          }}
        />
      )}
    </div>
  );
}

export function StreamerPage() {
  const { creatorId = "" } = useParams();
  const location = useLocation();
  const { snapshot } = useAppState();
  if (creatorId === "new") return <NewStreamer />;
  const creator = snapshot.creators.find((value) => value.id === creatorId);
  if (!creator)
    return (
      <div className="streamer-empty surface">
        <Icon name="streamers" />
        <strong>Streamer not found</strong>
        <Link to="/app">Back to dashboard</Link>
      </div>
    );
  const tab = location.pathname.endsWith("/setup")
    ? "setup"
    : location.pathname.endsWith("/activity")
      ? "activity"
      : "clips";
  return (
    <div className="streamer-page">
      <nav className="streamer-tabs" aria-label="Streamer sections">
        <Link
          className={tab === "clips" ? "is-active" : ""}
          to={`/app/creators/${encodeURIComponent(creator.id)}`}
        >
          Clips & live
        </Link>
        <Link
          className={tab === "activity" ? "is-active" : ""}
          to={`/app/creators/${encodeURIComponent(creator.id)}/activity`}
        >
          Activity
        </Link>
        <Link
          className={tab === "setup" ? "is-active" : ""}
          to={`/app/creators/${encodeURIComponent(creator.id)}/setup`}
        >
          Settings
        </Link>
      </nav>
      {tab === "setup" ? (
        <StreamerSettings creator={creator} />
      ) : tab === "activity" ? (
        <section className="streamer-activity surface">
          <h2>Activity</h2>
          {creator.log?.length ? (
            creator.log.map((row, index) => (
              <div key={`${row.t}:${index}`}>
                <time>{new Date(row.t * 1000).toLocaleString()}</time>
                <p>{row.msg}</p>
              </div>
            ))
          ) : (
            <p>No activity yet.</p>
          )}
        </section>
      ) : (
        <StreamerOverview creator={creator} />
      )}
    </div>
  );
}
