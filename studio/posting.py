"""Post queue: decides when each finished clip goes to which account, posts it, and tracks views."""
import re
import secrets
import threading
import time
from pathlib import Path

import json

import httpx

from . import accounts, acctest, adult, alerts, atomic, config, creators, ctx, hashtags, jobs, live

_lock = threading.RLock()
_FILE = config.DATA_DIR / "posts.json"
try:
    _posts: list = json.loads(_FILE.read_text(encoding="utf-8")) if _FILE.exists() else []
except ValueError:
    _posts = []


def _mine() -> list:
    u = ctx.uid()
    return [p for p in _posts if p.get("user") == u]
OPEN = ("scheduled", "posting")


def _save():
    with _lock:
        atomic.write_json(_FILE, _posts, indent=1)


def _day(t):
    return time.strftime("%Y-%m-%d", time.localtime(t))


def _mirror(p):
    """Copy the post's state onto its clip so the clip card can show it."""
    job = jobs.get(p["job"])
    clip = next((c for c in job["clips"] if c["id"] == p["clip"]), None) if job else None
    if clip is not None:
        clip.setdefault("posts", {})[p["id"]] = {k: p.get(k) for k in ("account_name", "platform", "status", "url", "due_at", "error", "problem",
                                                           "waiting", "needs_action", "needs_look", "tries")}
        jobs.save(job)


POST_KEYS = ("autopost", "accounts", "post_min_score", "post_gap_min", "daily_cap", "post_order")


def plan_for(job) -> dict:
    """How a video's clips are posted: the choices made for this video on the setup page when there are some, else
    its streamer's Posting settings, else nothing automatic. Keys: POST_KEYS, plus "creator" (the streamer or None)."""
    c = creators.get(job["creator"]) if job.get("creator") else None
    base = {k: (c or creators.DEFAULTS).get(k, creators.DEFAULTS.get(k)) for k in POST_KEYS}
    if not c:
        base["autopost"] = False
    own = (job.get("options") or {}).get("post")
    if isinstance(own, dict):
        base.update({k: own[k] for k in POST_KEYS if k in own})
    base["creator"] = c
    return base


def _next_slot(account_id, gap_min, cap):
    """Earliest time that respects the gap between posts and the daily cap for this account."""
    mine = [p for p in _mine() if p["account"] == account_id and p["status"] in OPEN + ("posted",)]
    t = max(time.time(), max((p.get("posted_at") or p["due_at"] for p in mine), default=0) + gap_min * 60)
    for _ in range(30):
        if sum(1 for p in mine if _day(p.get("posted_at") or p["due_at"]) == _day(t)) < cap:
            break
        lt = time.localtime(t + 86400)
        t = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 9, 0, 0, 0, 0, -1))  # 9:00 next day
    return t


def enqueue(job, clip, account_ids, now=False, hold=False, at=None) -> list:
    """Line the clip up for each account. `hold`: wait until the whole video is made (best clips first on an uploaded
    or linked video), then the waiting posts are spaced out from that moment, best first (release())."""
    c = plan_for(job)
    made = []
    with _lock:
        for aid in account_ids:
            acc = accounts.get(aid)
            if not acc:
                continue
            if any(p["job"] == job["id"] and p["clip"] == clip["id"] and p["account"] == aid
                   and p["status"] in OPEN + ("posted",) for p in _mine()):
                continue  # never post the same clip to the same account twice
            for old in _mine():          # published by hand after the quality check held it back: this post replaces it
                if old["job"] == job["id"] and old["clip"] == clip["id"] and old["account"] == aid and old["status"] == "held":
                    old["status"] = "cancelled"
                    made.append(old)
            due = time.time() if now else _next_slot(aid, c["post_gap_min"], c["daily_cap"])
            if hold and not now:
                due = time.time() + 365 * 86400               # not before the video is finished: release() sets it
            if at is not None and not now:
                due = max(time.time(), float(at))             # a time the person picked (Schedule page)
            p = {"id": secrets.token_hex(8), "user": ctx.uid(), "job": job["id"], "clip": clip["id"], "creator": job["creator"],
                 "account": aid, "account_name": acc["name"], "platform": acc["platform"], "status": "scheduled",
                 "due_at": due, "created": time.time(), "title": clip.get("title") or clip.get("hook") or "Clip",
                 "score": clip.get("score", 0), "tries": 0, "url": "", "remote_id": "", "error": None, "views": None,
                 "gap": c["post_gap_min"], "cap": c["daily_cap"], "order": c.get("post_order") or "made"}
            if job.get("post_type"):
                p["post_type"] = job["post_type"]
            if hold and not now:
                p["hold"] = True
            if now or at is not None:
                p["fixed"] = True                      # "Publish now" or a picked time: never moved by re-ordering
            _posts.append(p)
            made.append(p)
        if not now and c.get("post_order") == "best":
            for aid in {p["account"] for p in made if p["status"] == "scheduled" and not p.get("hold")}:
                _respace(aid)
        _save()
    for p in _mine_touched(made):
        _mirror(p)
    return [p for p in made if p["status"] != "cancelled"]


def _mine_touched(made):
    """The posts whose times changed: the new ones and every waiting post of their accounts."""
    accs = {p["account"] for p in made}
    return list(made) + [p for p in _mine() if p["account"] in accs and p["status"] == "scheduled" and p not in made]


def _respace(account_id, start=None):
    """Space the waiting posts of one account again, from `start` (now) on, keeping its gap and daily limit: the
    best scores first for posts that asked for it, the order they were made for the rest. Posts being sent now, held
    ones and ones already given a time by hand are left alone."""
    with _lock:
        mine = [p for p in _mine() if p["account"] == account_id]
        waiting = [p for p in mine if p["status"] == "scheduled" and not p.get("hold") and not p.get("waiting") and not p.get("fixed")]
        if not waiting:
            return
        best = any(p.get("order") == "best" for p in waiting)
        waiting.sort(key=(lambda p: (-(p.get("score") or 0), p["created"])) if best else (lambda p: p["created"]))
        gap = max(5, int(waiting[0].get("gap") or 45)) * 60
        cap = max(1, int(waiting[0].get("cap") or 6))
        done = [p for p in mine if p["status"] in ("posted", "posting")]
        t = max(time.time() if start is None else start, max((p.get("posted_at") or p["due_at"] for p in done), default=0) + gap)
        for p in waiting:
            for _ in range(30):                               # the daily limit: on to 9:00 the next day when full
                if sum(1 for q in done if _day(q.get("posted_at") or q["due_at"]) == _day(t)) < cap:
                    break
                lt = time.localtime(t + 86400)
                t = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 9, 0, 0, 0, 0, -1))
            p["due_at"] = t
            done.append(p)
            t += gap


def respace_all() -> int:
    """After posting was paused and is switched on again: every account's waiting posts are spaced out from now with
    its gap and daily limit, so the posts that fell due during the pause don't all go out in one burst. Posts given a
    time by hand keep it unless it has passed, then they go one gap apart too. Returns how many accounts."""
    now = time.time()
    with _lock:
        mine = [p for p in _mine() if p["status"] == "scheduled" and not p.get("hold")]
        for p in mine:
            if p.get("fixed") and p["due_at"] < now:
                p.pop("fixed", None)                   # its time passed during the pause: it joins the spaced line
        ids = {p["account"] for p in mine}
    for aid in ids:
        _respace(aid, now)
    with _lock:
        _save()
    for p in mine:
        _mirror(p)
    return len(ids)


def release(job) -> int:
    """The whole video is made: its held posts get their times, best first, spaced from now. Returns how many."""
    with _lock:
        held = [p for p in _mine() if p["job"] == job["id"] and p["status"] == "scheduled" and p.get("hold")]
        for p in held:
            p.pop("hold", None)
        for aid in {p["account"] for p in held}:
            _respace(aid)
        _save()
    for p in _mine_touched(held):
        _mirror(p)
    return len(held)


def _hold(job, clip, account_ids, reason) -> list:
    """The quality check held this clip back (studio/qa.py): instead of lining it up, one post per account says so,
    with the reason, on the clip card and in the post list. Publishing it by hand still works and replaces it."""
    made = []
    with _lock:
        for aid in account_ids:
            acc = accounts.get(aid)
            if not acc or any(p["job"] == job["id"] and p["clip"] == clip["id"] and p["account"] == aid
                              and p["status"] in OPEN + ("posted", "held") for p in _mine()):
                continue
            p = {"id": secrets.token_hex(8), "user": ctx.uid(), "job": job["id"], "clip": clip["id"], "creator": job["creator"],
                 "account": aid, "account_name": acc["name"], "platform": acc["platform"], "status": "held",
                 "due_at": time.time(), "created": time.time(), "title": clip.get("title") or clip.get("hook") or "Clip",
                 "score": clip.get("score", 0), "tries": 0, "url": "", "remote_id": "", "error": reason, "views": None}
            _posts.append(p)
            made.append(p)
        _save()
    for p in made:
        _mirror(p)
    return made


def qa_warning(clip) -> str | None:
    """A plain warning for publishing by hand a clip the quality check found problems in; None when it passed."""
    from . import qa
    why = qa.held_reason(clip)
    return None if not why else ("The quality check found a problem with this clip: "
                                 + why.removeprefix("Held back: ") + ". It is published anyway, as you asked.")


def on_clip_ready(job, clip):
    """Called once when a clip first finishes rendering."""
    plan = plan_for(job)
    c = plan["creator"] or {}
    if not plan["autopost"] or not plan["accounts"]:
        return
    if clip.get("score", 0) < plan["post_min_score"]:
        return  # includes hand-made clips (score 0): those wait for you to press Post
    log = (lambda m: creators.log(c["id"], m)) if c.get("id") else (lambda m: None)
    from . import auth, plans
    u = auth.get_user(job.get("user") or "")
    if u and not u.is_admin and not plans.limits_for(u.id)["auto_publish"]:     # the account's "Auto-posting" tick
        # the account's Auto-posting tick is off: nothing new is lined up (posts already lined up still go out)
        log("Auto-posting is off: this clip waits for you to press Post.")
        return
    from . import adult, qa
    why = adult.held_reason(clip)
    if why:                  # looks 18+ (studio/adult.py): never posted by itself
        if _hold(job, clip, plan["accounts"], why):
            log(f"{why}. Not posted by itself: {clip.get('title') or clip.get('hook')}")
        return
    why = qa.held_reason(clip)
    if why:                  # failed the quality check even after being made again: not posted by itself
        if _hold(job, clip, plan["accounts"], why):
            log(f"{why}. Not posted by itself: {clip.get('title') or clip.get('hook')}")
        return
    # best clips first on an uploaded or linked video: wait for the whole video, then post the best first. A live
    # stream can't wait (it may run for hours): its waiting posts are re-ordered by score as each clip arrives.
    hold = plan.get("post_order") == "best" and job.get("kind") != "live" and job.get("status") not in ("done", "error")
    made = enqueue(job, clip, plan["accounts"], hold=hold)
    if made:
        log(f"{'Waiting for the whole video, then queued' if hold else 'Queued'} for {len(made)} account(s): "
            f"{clip.get('title') or clip.get('hook')}")


def on_video_done(job):
    """A whole video is made: posts that waited for it go out, best first."""
    n = release(job)
    c = creators.get(job["creator"]) if job.get("creator") else None
    if n and c:
        creators.log(c["id"], f"Video finished: {n} post(s) lined up, best clips first")


def _caption(clip, creator, platform=""):
    """The post text: description, this platform's mix of hashtags (studio/hashtags.py), the creator's own line."""
    tags = hashtags.line(hashtags.for_platform(clip, creator, platform))
    return "\n\n".join(x for x in (clip.get("description", ""), tags, creator.get("post_footer", "")) if x)


# ---------------------------------------------------------------- never posted twice
# An upload can fail after the platform already has the video: the line drops or the wait runs out while the
# platform is still saying "done". Sending it again would post it twice. So such a post is first looked up on the
# platform (accounts.find_upload): found means posted, surely missing means it is sent again, and when the platform
# can't tell us, the post stops and waits for the person to decide.
LANDED_CHECK_MIN = 5            # minutes before looking the video up, so the platform has time to finish it
LANDED_WAIT_MAX = 6 * 3600      # seconds the platform may stay "still working on it" before the person is asked
NEEDS_LOOK = ("This may already be posted: the upload went out but the platform's answer was lost, and Syno Clips "
              "could not check. Look at the account; if the clip is not there, press Retry.")


def _maybe_landed(e, trace) -> bool:
    """True when the upload had gone out (the platform may have it) and the error is not a clear refusal: a timeout,
    a dropped line, the platform's own trouble (5xx) or giving up while it was still working on the video."""
    if not trace.get("sent") or isinstance(e, accounts.NeedsReconnect):
        return False
    if isinstance(e, (httpx.TransportError, accounts.Unsure)):
        return True
    m = re.search(r"\((5\d\d)\)", str(e))
    return bool(m)


def _needs_look(p, why=""):
    """Stop the post and ask the person: it may be on the platform already, and posting again could post it twice."""
    p.update(status="failed", waiting=False, needs_action=False, retry_at=None, needs_look=True, error=NEEDS_LOOK,
             problem={"code": "maybe_posted", "title": "Needs a look: it may already be posted",
                      "why": "The upload went out, but the answer was lost and the platform could not be checked"
                             + (f" ({why})" if why else "") + ".",
                      "fix": "Open the account and look for the clip. If it is there, nothing to do. If not, press Retry.",
                      "links": [], "reconnect": False})
    creators.log(p["creator"], f"Post on {p['account_name']} needs a look: it may already be posted. Not sent again.")
    alerts.notify(f"post on {p['account_name']} ({p['title']}) may already be posted: check it before retrying", kind="post")
    jobs.fire("post.failed", post=p)


def _check_landed(p, acc) -> bool:
    """For a post whose last try may have reached the platform. True when that settled it (posted, waiting for
    another look, or stopped for the person); False when the video surely is not there and can be sent again."""
    landed = p.get("landed") or {}
    got = accounts.find_upload(acc, landed)
    state = got.get("state")
    if state == "posted":
        p.pop("landed", None)
        p.update(status="posted", posted_at=time.time(), remote_id=str(got.get("id") or ""), url=got.get("url") or "",
                 error=None, problem=None, waiting=False, needs_action=False, retry_at=None, needs_look=False)
        creators.log(p["creator"], f"Found on {acc['name']}, already posted (not sent again): {p['title']}")
        jobs.fire("post.published", post=p)
        return True
    if state == "missing":
        p.pop("landed", None)
        return False
    if state == "wait" and time.time() - float(landed.get("at") or p.get("due_at") or 0) < LANDED_WAIT_MAX:
        wait = LANDED_CHECK_MIN * 60 * 2
        p.update(status="scheduled", due_at=time.time() + wait, retry_at=time.time() + wait, waiting=True)
        return True
    _needs_look(p, got.get("why") or ("the platform was still working on it hours later" if state == "wait" else ""))
    return True


def _publish_content(job, clip, acc):
    kind = job["post_type"]
    platform = acc["platform"]
    if platform not in accounts.feed_platforms().get(kind, ()):
        raise adult.Held("This account no longer supports the selected post type.")
    text = clip.get("description") or ""
    if kind == "text":
        return accounts.facebook_feed(acc, text, link=clip.get("link") or "")
    path = Path(job["dir"]) / "clips" / clip["file"]
    with adult.checked_photo(job, clip, path) as photo:
        if platform == "instagram":
            return accounts.instagram_photo(acc, photo, text, job["id"])
        return accounts.facebook_feed(acc, text, photo=photo)


def _post(p):
    job = jobs.get(p["job"])
    clip = next((c for c in job["clips"] if c["id"] == p["clip"]), None) if job else None
    acc = accounts.get(p["account"], uid=p["user"])      # the post's owner, named outright: this runs in the background
    trace = accounts.trace_begin()                       # how far the upload gets (see _maybe_landed)
    try:
        if not clip or clip.get("status") != "done":
            raise RuntimeError("The clip no longer exists or is not finished.")
        if not acc:
            raise RuntimeError("That account was disconnected.")
        if p.get("landed") and _check_landed(p, acc):
            _save()
            _mirror(p)
            return
        title = clip.get("title") or clip.get("hook") or "Post"
        if job.get("post_type"):
            rid, url = _publish_content(job, clip, acc)
        else:
            path = Path(job["dir"]) / "clips" / clip["file"]
            creator = creators.get(job["creator"]) or dict(creators.DEFAULTS, name="clips")
            title, cap = clip.get("title") or clip.get("hook") or "Clip", _caption(clip, creator, acc["platform"])
            own = (clip.get("captions") or {}).get(acc["platform"])
            if own:                                  # a scheduled video: the caption written for this platform, as it is
                title = own.get("title") or title
                cap = own.get("text") or ""
            with adult.checked_upload(job, clip, path) as path:
                if acc["platform"] == "youtube":         # #Shorts is already in the caption's mix; the full list goes in the hidden tags
                    rid, url = accounts.youtube_upload(acc, path, title, cap, hashtags.search_tags(clip, creator), creator["privacy"])
                elif acc["platform"] == "instagram":
                    rid, url = accounts.instagram_upload(acc, path, cap if own else f"{title}\n\n{cap}", job["id"])
                elif acc["platform"] == "tiktok":
                    rid, url = accounts.tiktok_upload(acc, path, cap if own else f"{title}\n\n{cap}", creator["privacy"])
                elif acc["platform"] == "facebook":
                    rid, url = accounts.facebook_upload(acc, path, cap if own else f"{title}\n\n{cap}", creator["privacy"])
                elif acc["platform"] == "bilibili":      # studio/bilipost.py: title, text and tags trimmed to Bilibili's limits
                    from . import bilipost
                    src = job.get("source") or {}
                    cover = Path(job["dir"]) / "clips" / clip["cover"] if clip.get("cover") else None
                    rid, url = bilipost.upload(acc, path, title, cap, hashtags.search_tags(clip, creator), creator,
                                               creator["privacy"], source_url=src.get("url") if src.get("type") == "url" else "",
                                               cover=cover, seconds=float(clip.get("end", 0) or 0) - float(clip.get("start", 0) or 0))
                else:
                    raise RuntimeError("That kind of account is no longer supported.")
        p.update(status="posted", posted_at=time.time(), remote_id=rid, url=url, error=None, problem=None, waiting=False,
                 needs_action=False, retry_at=None)
        creators.log(p["creator"], f"Posted to {acc['name']}: {title}")
        jobs.fire("post.published", post=p)
    except adult.Held as e:
        p.update(status="held", error=str(e), waiting=False, retry_at=None, needs_action=True)
    except Exception as e:  # noqa: BLE001
        if clip and acc and _maybe_landed(e, trace):
            # the platform may have it: look it up first instead of sending it again (see _check_landed)
            p["landed"] = {k: v for k, v in trace.items() if k != "sent"}
            p["landed"].setdefault("at", time.time())
            wait = LANDED_CHECK_MIN * 60
            p.update(status="scheduled", due_at=time.time() + wait, retry_at=time.time() + wait, waiting=True,
                     needs_action=False, error=(lambda m: m[:400])(acctest.scrub(e, acc)), problem=None)
            creators.log(p["creator"], f"Post on {p['account_name']}: no clear answer from the platform. Checking whether "
                                       f"it arrived before sending again, at {time.strftime('%H:%M', time.localtime(time.time() + wait))}")
            _save()
            _mirror(p)
            return
        if isinstance(e, accounts.CookieExpired) and acc and not acc.get("reconnect"):
            # a Bilibili cookie that signs in no more: the account says so, and its other posts stop at once too
            acc.update(reconnect=True, reconnect_why=str(e))
            accounts._put(acc)
        p["tries"] += 1
        p["error"] = (lambda m: m if len(m) <= 400 else m[:180] + " … " + m[-200:])(acctest.scrub(e, acc))          # never a token or secret, even when the platform repeats one
        prob = acctest.explain(p["platform"], e, acc) if clip and acc else None
        # the same plain explanation Test connection gives, shown on the post; "unknown" keeps the raw message only
        p["problem"] = {k: prob[k] for k in ("code", "title", "why", "fix", "links", "reconnect")} if prob and prob["code"] != "unknown" else None
        wait = _cooldown(p, prob, isinstance(e, accounts.NeedsReconnect))
        if wait is not None and clip and acc:
            # the post stays pending and is tried again after a cooldown (see _cooldown); it only fails when the
            # clip or account is gone, or after it has waited its longest
            p.update(status="scheduled", due_at=time.time() + wait, waiting=True,
                     retry_at=time.time() + wait, needs_action=bool(prob and prob.get("reconnect") or isinstance(e, accounts.NeedsReconnect)))
            if p["tries"] == 1 or p.get("needs_action"):
                creators.log(p["creator"], f"Post waiting on {p['account_name']}: {(prob or {}).get('title') or p['error'][:120]}. "
                                           f"Trying again {time.strftime('%H:%M', time.localtime(time.time() + wait))}")
        else:
            p.update(status="failed", waiting=False, retry_at=None)
            after = f" after {p['tries']} tries" if p.get("tries", 0) > 1 else ""
            creators.log(p["creator"], f"Post failed on {p['account_name']}{after}: {p['error']}")
            alerts.notify(f"post failed on {p['account_name']} ({p['title']}): {p['error'][:200]}", kind="post")
            jobs.fire("post.failed", post=p)
    _save()
    _mirror(p)


# The owner's rule: when a platform refuses a post, it is tried at most 3 times, 24 hours apart. After the third
# refusal it is marked failed and the clip shows the reason in red. Reconnecting the account (or passing Test
# connection) tries a waiting post again at once, which still counts as one of its tries.
TRY_MAX = 3                                              # tries in all, the first one included
TRY_EVERY = 24 * 3600                                    # seconds between tries
LIMIT_EVERY, LIMIT_MAX = 60, 48                          # a platform's own rate limit ("too many uploads right now") is
                                                         # not a refusal of this clip: every hour, up to two days, and it
                                                         # does not use up a try


def _cooldown(p, prob, reconnect=False):
    """Seconds until this post's next try, or None when it has waited its longest and is marked failed."""
    code = (prob or {}).get("code") or "unknown"
    if code in ("cookie_expired", "cookie_off"):
        return None                                      # only the person can fix it (a new cookie): no pointless retries
    if code == "rate_limit":
        p["tries"] -= 1                                  # a limit is not this post's fault: it does not use up a try
        p["limit_waits"] = p.get("limit_waits", 0) + 1
        return LIMIT_EVERY * 60 if p["limit_waits"] <= LIMIT_MAX else None
    return TRY_EVERY if p["tries"] < TRY_MAX else None


def wake_account(account_id: str, uid=None):
    """An account was reconnected or passed Test connection: its waiting posts are tried again within a minute.
    `uid`: only that person's posts (two people can connect the same Page or channel, each with their own sign-in)."""
    n = 0
    with _lock:
        for p in _posts:
            if p.get("account") == account_id and p["status"] == "scheduled" and p.get("waiting")                     and (uid is None or p.get("user") == uid):
                p["due_at"] = min(p["due_at"], time.time() + 30)
                n += 1
    if n:
        _save()
    return n


def _release_stuck():
    """A safety net: posts held for a video that has since finished or failed (or is gone) are released."""
    for uid, jid in {(p.get("user"), p["job"]) for p in list(_posts) if p.get("hold") and p["status"] == "scheduled" and p.get("user")}:
        try:
            with ctx.as_user(uid):
                j = jobs.get(jid)
                if not j or j.get("status") in ("done", "error"):
                    release(j or {"id": jid})
        except Exception:  # noqa: BLE001
            pass


def _run():
    n = 0
    while True:
        time.sleep(15)
        n += 1
        if n % 8 == 0:                                      # every two minutes
            _release_stuck()
        due = [p for p in list(_posts) if p["status"] == "scheduled" and p["due_at"] <= time.time() and p.get("user") and not p.get("hold")]
        for p in due:
            try:
                with ctx.as_user(p["user"]):
                    if accounts.settings()["paused"]:
                        continue
                    if not accounts.get(p["account"], uid=p["user"]):     # removed since it was lined up: never tried
                        forget_account(p["user"], p["account"])
                        continue
                    if p["platform"] in ("instagram", "facebook") and accounts.meta_busy():
                        p["due_at"] = time.time() + 900       # Meta's hourly calls are nearly used up: try in 15 min
                        continue
                    with _lock:
                        if p["status"] != "scheduled":
                            continue
                        p["status"] = "posting"
                    _post(p)
            except Exception:  # noqa: BLE001
                pass


SOCIAL_METRICS = ("views", "likes", "comments")
SOCIAL_PLATFORMS = ("youtube", "instagram", "facebook")


def metric_count(value):
    """An omitted, hidden or malformed count stays unknown. Zero is a real measurement."""
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and len(value) <= 20 and value.isascii() and value.isdecimal():
        return int(value)
    return None


def _record_metrics(post, data):
    counts = {key: count for key in SOCIAL_METRICS if (count := metric_count(data.get(key))) is not None}
    if counts:
        now = time.time()
        with _lock:
            post.update(counts)
            post["stats_at"] = {**post.get("stats_at", {}), **dict.fromkeys(counts, now)}


def _followers_file(uid):
    return config.user_dir(uid) / "accounts" / "social-followers.json"


def _connected_owners():
    return [path.parent.parent.name for path in config.USERS_DIR.glob("*/accounts/accounts.json")]


_social_youtube_retry = 0.0


def _youtube_backoff(error):
    global _social_youtube_retry
    if re.search(r"quotaExceeded|dailyLimitExceeded", str(error), re.I):
        _social_youtube_retry = time.monotonic() + 3600
    elif re.search(r"rateLimitExceeded|\(429\)", str(error), re.I):
        _social_youtube_retry = time.monotonic() + 900


def _refresh_followers(uid, connected):
    path = _followers_file(uid)
    previous = atomic.read_json(path, {}) or {}
    snapshot = dict(previous)
    for acc in connected:
        if acc["platform"] not in SOCIAL_PLATFORMS:
            continue
        aid = acc["id"]
        snapshot[aid] = {**previous.get(aid, {}), "checked": time.time()}
        if acc.get("reconnect") or (acc["platform"] != "youtube" and accounts.meta_busy()):
            continue
        try:
            count = metric_count(accounts.social_followers(acc))
            if count is not None:
                snapshot[aid].update(count=count, at=time.time())
            else:
                snapshot[aid].pop("count", None)
                snapshot[aid].pop("at", None)
        except Exception as exc:  # temporarily unavailable platforms leave their snapshots available
            if acc["platform"] == "youtube":
                _youtube_backoff(exc)
    if snapshot != previous:
        atomic.write_json(path, snapshot, mode=0o600)


def social_totals(posts, uid=None):
    """Cached engagement of distinct published posts and current follower counts of connected accounts."""
    distinct = {}
    for post in posts:
        if post.get("status") != "posted" or not post.get("remote_id"):
            continue
        entry = distinct.setdefault((post["platform"], post["remote_id"]), {})
        for key in SOCIAL_METRICS:
            count = metric_count(post.get(key))
            if count is not None:
                recorded = ((post.get("stats_at") or {}).get(key, 0), count)
                if recorded > entry.get(key, (-1, 0)):
                    entry[key] = recorded
    followers = {}
    for owner in ([uid] if uid else _connected_owners()):
        saved = atomic.read_json(_followers_file(owner), {}) or {}
        for acc in accounts._all(owner):
            entry = followers.setdefault((acc["platform"], acc["id"]), {})
            snapshot = saved.get(acc["id"]) or {}
            count = metric_count(snapshot.get("count"))
            if count is not None and snapshot.get("at", 0) >= entry.get("at", 0):
                entry.update(followers=count, at=snapshot["at"])

    result = {}
    for key in (*SOCIAL_METRICS, "followers"):
        resources = followers if key == "followers" else distinct
        values = [(row[key] if key == "followers" else row[key][1]) for row in resources.values() if key in row]
        updated = max((row.get("at", 0) if key == "followers" else row[key][0]
                       for row in resources.values() if key in row), default=0)
        result[key] = {"value": sum(values) if values else None, "reported": len(values), "total": len(resources),
                       "updated_at": updated or None}
    return result


def _stats_for(posts, connected):
    by_account = {a["id"]: a for a in connected if not a.get("reconnect")}
    due = sorted(posts, key=lambda p: (p.get("stats_checked") or 0, -(p.get("posted_at") or 0)))
    for aid, acc in by_account.items():
        if acc["platform"] != "youtube":
            continue
        batch = [p for p in due if p["account"] == aid][:100]
        if not batch:
            continue
        try:
            counts = accounts.youtube_video_stats(acc, list(dict.fromkeys(p["remote_id"] for p in batch)))
            for p in batch:
                _record_metrics(p, counts.get(p["remote_id"], {}))
        except Exception as exc:
            _youtube_backoff(exc)
        finally:
            with _lock:
                for p in batch:
                    p["stats_checked"] = time.time()

    meta = [p for p in due if p["platform"] in ("instagram", "facebook") and p["account"] in by_account]
    for p in meta[:12]:
        if accounts.meta_busy():
            break
        acc = by_account[p["account"]]
        try:
            _record_metrics(p, accounts.social_post_stats(acc, p["remote_id"]))
        except Exception:
            pass
        try:
            if not p.get("post_type") and not accounts.meta_busy():
                read_views = accounts.instagram_views if p["platform"] == "instagram" else accounts.facebook_views
                _record_metrics(p, {"views": read_views(acc, p["remote_id"])})
        except Exception:
            pass
        with _lock:
            p["stats_checked"] = time.time()


SOCIAL_INTERVAL = 60
# At most three YouTube quota units per pass: two video lists and one channel list.
# Meta uses up to two requests per post and one follower request, subject to its usage headers.
SOCIAL_YOUTUBE_BATCHES = 2
SOCIAL_META_POSTS = 4


def _stats_tick(now):
    minute_start = now - now % SOCIAL_INTERVAL
    connected, follower_due = {}, {True: [], False: []}
    for uid in _connected_owners():
        snapshot = atomic.read_json(_followers_file(uid), {}) or {}
        for acc in accounts._all(uid):
            platform = acc["platform"]
            if platform not in SOCIAL_PLATFORMS or acc.get("reconnect"):
                continue
            key = (uid, acc["id"])
            connected[key] = acc
            checked = (snapshot.get(acc["id"]) or {}).get("checked", 0)
            if checked < minute_start:
                follower_due[platform == "youtube"].append((checked, key))

    batches, meta_posts = {}, []
    with _lock:
        published = [p for p in _posts if p.get("status") == "posted" and p.get("remote_id")]
    due_posts = []
    for post in published:
        key = (post.get("user"), post.get("account"))
        if key in connected and (post.get("stats_checked") or 0) < minute_start:
            due_posts.append(post)
    ordered = sorted(due_posts, key=lambda p: (p.get("stats_checked") or 0, -(p.get("posted_at") or 0)))
    # Keep one slot per provider for recent publishing while the other slots rotate through the backlog.
    hot = {}
    for post in due_posts:
        posted_at = post.get("posted_at") or 0
        if now - posted_at > 6 * 3600:
            continue
        key = (post.get("user"), post.get("account"))
        youtube = connected[key]["platform"] == "youtube"
        if posted_at > hot.get(youtube, (0, None))[0]:
            hot[youtube] = (posted_at, post)
    first = [post for _, post in hot.values()]
    prioritized = {id(post) for post in first}
    for post in (*first, *(p for p in ordered if id(p) not in prioritized)):
        key = (post.get("user"), post.get("account"))
        if connected[key]["platform"] == "youtube":
            if key in batches or len(batches) < SOCIAL_YOUTUBE_BATCHES:
                batch = batches.setdefault(key, [])
                if len(batch) < 50:
                    batch.append(post)
        elif len(meta_posts) < SOCIAL_META_POSTS:
            meta_posts.append((key, post))

    for is_youtube, due in follower_due.items():
        if due and (time.monotonic() >= _social_youtube_retry if is_youtube else not accounts.meta_busy()):
            _, key = min(due)
            with ctx.as_user(key[0]):
                _refresh_followers(key[0], [connected[key]])
    for key, batch in batches.items():
        if time.monotonic() < _social_youtube_retry:
            break
        with ctx.as_user(key[0]):
            _stats_for(batch, [connected[key]])
    for key, post in meta_posts:
        if accounts.meta_busy():
            break
        with ctx.as_user(key[0]):
            _stats_for([post], [connected[key]])
    if batches or meta_posts:
        _save()


def _stats():
    while True:
        started = time.monotonic()
        try:
            _stats_tick(time.time())
        except Exception:  # an unavailable platform or account must never stop the refresh loop
            pass
        time.sleep(max(1, SOCIAL_INTERVAL - (time.monotonic() - started)))


def cancel(pid):
    with _lock:
        p = next((p for p in _mine() if p["id"] == pid), None)
        if not p or p["status"] != "scheduled":
            raise ValueError("Only posts that are still waiting can be cancelled.")
        p["status"] = "cancelled"
        _save()
    _mirror(p)


THUMBS_DOWN_NOTE = "Stopped because you gave it a thumbs down"


def stop_for_clip(job_id: str, clip_id: str, note: str = THUMBS_DOWN_NOTE) -> int:
    """Cancel this person's posts of one clip that are still waiting (not ones being sent right now), with a note
    saying why. Returns how many. Taking the reason back does not line them up again: Retry on each one does."""
    with _lock:
        hit = [p for p in _mine() if p["job"] == job_id and p["clip"] == clip_id and p["status"] == "scheduled"]
        for p in hit:
            p.update(status="cancelled", error=note, problem=None, waiting=False, needs_action=False, retry_at=None,
                     stopped=note)
        if hit:
            _save()
    for p in hit:
        _mirror(p)
    if hit:
        ctx.bump()
    return len(hit)


def stopped_for_clip(job_id: str, clip_id: str, note: str = THUMBS_DOWN_NOTE) -> int:
    """How many of this person's posts of one clip are cancelled with that note (and not lined up again since)."""
    return sum(1 for p in _mine() if p["job"] == job_id and p["clip"] == clip_id and p["status"] == "cancelled"
               and p.get("stopped") == note)


def retry(pid):
    with _lock:
        p = next((p for p in _mine() if p["id"] == pid), None)
        waiting = bool(p and p["status"] == "scheduled" and p.get("waiting"))
        if not p or (p["status"] not in ("failed", "cancelled", "held") and not waiting):
            raise ValueError("Only failed, cancelled, held back or waiting posts can be retried.")
        if not waiting and any(q is not p and q["job"] == p["job"] and q["clip"] == p["clip"] and q["account"] == p["account"]
                               and q["status"] in OPEN + ("posted",) for q in _mine()):
            # the clip was posted (or lined up) again to this account since: retrying this one would post it twice
            raise ValueError("This clip is already posted or waiting to be posted to that account.")
        if waiting:
            p["due_at"] = time.time()                  # Try now: keeps its count of tries and waits
        else:
            # the person decided: a post that "needs a look" is sent again as they asked
            p.pop("landed", None)
            p.update(status="scheduled", due_at=time.time(), tries=0, error=None, problem=None, waiting=False,
                     needs_action=False, limit_waits=0, action_waits=0, needs_look=False)
        _save()
    _mirror(p)


def overview() -> dict:
    today = _day(time.time())
    _posts = _mine()  # everything below is about the signed-in user only
    rows = []
    all_cs, all_js = creators.all_creators(), jobs.list_jobs()
    for c in all_cs:
        js = [j for j in all_js if j["creator"] == c["id"]]
        clips = [k for j in js for k in j["clips"] if k.get("status") == "done"]
        ps = [p for p in _posts if p["creator"] == c["id"]]
        views = sum(p["views"] or 0 for p in ps)
        rows.append({
            "id": c["id"], "name": c["name"],
            "state": "recording" if live.active_for(c["id"]) else "waiting" if c["auto_watch"] and c["channel"] else "idle",
            "autopost": c["autopost"] and bool(c["accounts"]),
            "clips_today": sum(1 for k in clips if _day(k.get("made_at", 0)) == today), "clips_total": len(clips),
            "posted_today": sum(1 for p in ps if p["status"] == "posted" and _day(p["posted_at"]) == today),
            "posted_total": sum(1 for p in ps if p["status"] == "posted"),
            "queued": sum(1 for p in ps if p["status"] in OPEN), "failed": sum(1 for p in ps if p["status"] == "failed"),
            "views": views, "earnings": round(views / 1000 * c["rate_per_1k"], 2)})
    names = {c["id"]: c["name"] for c in all_cs}
    queue = sorted((p for p in _posts if p["status"] in OPEN), key=lambda p: p["due_at"])
    done = sorted((p for p in _posts if p["status"] in ("posted", "failed", "held")), key=lambda p: -(p.get("posted_at") or p["due_at"]))[:15]
    show = [{**{k: v for k, v in p.items() if k != "user"}, "creator_name": names.get(p["creator"], "")} for p in queue + done]
    # last 14 days, oldest first, for the home graph
    days = [_day(time.time() - 86400 * i) for i in range(13, -1, -1)]
    made, posted, views = {d: 0 for d in days}, {d: 0 for d in days}, {d: 0 for d in days}
    for j in all_js:
        for k in j["clips"]:
            d = _day(k.get("made_at") or j["created"])
            if k.get("status") == "done" and d in made:
                made[d] += 1
    for p in _posts:
        if p["status"] == "posted" and _day(p["posted_at"]) in posted:
            posted[_day(p["posted_at"])] += 1
            views[_day(p["posted_at"])] += p["views"] or 0
    daily = [{"day": d, "clips": made[d], "posted": posted[d], "views": views[d]} for d in days]
    return {"paused": accounts.settings()["paused"], "creators": rows, "posts": show, "daily": daily,
            "alerts": alerts.configured(), "recording": len(live.active_mine())}


def digest_text() -> str:
    o = overview()
    lines = ["Syno Clips daily summary"]
    for r in o["creators"]:
        lines.append(f"- {r['name']}: {r['state']}, {r['clips_today']} clips today, {r['posted_today']} posted today, "
                     f"{r['queued']} waiting, {r['failed']} failed, {r['views']} views")
    if not o["creators"]:
        lines.append("No creators set up yet.")
    if o["paused"]:
        lines.append("Posting is paused.")
    return "\n".join(lines)


REMOVED_NOTE = "Cancelled: this account was removed from Syno Clips"


def forget_account(uid: str, aid: str) -> int:
    """An account was removed: its uploads still waiting (scheduled or held) are cancelled, with the reason, and no
    streamer keeps it ticked for posting. Returns how many uploads were cancelled."""
    with _lock:
        hit = [p for p in _posts if p.get("user") == uid and p.get("account") == aid and p["status"] in ("scheduled", "held")]
        for p in hit:
            p.update(status="cancelled", error=REMOVED_NOTE, problem=None, waiting=False, needs_action=False, retry_at=None)
        if hit:
            _save()
    with ctx.as_user(uid):
        for p in hit:
            try:
                _mirror(p)
            except Exception:  # noqa: BLE001
                pass
        for c in creators.all_creators():
            if aid in (c.get("accounts") or []):
                try:
                    creators.update(c["id"], {"accounts": [a for a in c["accounts"] if a != aid]})
                except Exception:  # noqa: BLE001
                    pass
    return len(hit)


def sweep_removed() -> int:
    """At start: uploads waiting for an account that no longer exists (removed before this check was added) are
    cancelled, and streamers stop ticking accounts that are gone."""
    n = 0
    owners = {}
    for p in list(_posts):
        if p.get("user") and p["status"] in ("scheduled", "held"):
            owners.setdefault(p["user"], set()).add(p["account"])
    for uid, aids in owners.items():
        for aid in aids:
            try:
                if not accounts.get(aid, uid=uid):
                    n += forget_account(uid, aid)
            except Exception:  # noqa: BLE001
                pass
    return n


def start():
    with _lock:
        for p in _posts:
            if p["status"] == "posting":  # interrupted mid-upload last time
                p.update(status="failed", error="Syno Clips restarted during this upload. Check the account, then retry.")
        _save()
    try:
        sweep_removed()
    except Exception:  # noqa: BLE001
        pass
    jobs.on_clip_ready.append(on_clip_ready)
    jobs.on_video_done.append(on_video_done)
    threading.Thread(target=_run, daemon=True).start()
    threading.Thread(target=_stats, daemon=True).start()
    threading.Thread(target=alerts.digest_loop, args=(digest_text,), daemon=True).start()
    threading.Thread(target=alerts.keep_awake_loop,
                     args=(lambda: bool(live.active()) or any(p["status"] in OPEN for p in _posts),), daemon=True).start()
