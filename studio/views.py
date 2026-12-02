"""Views analytics for one person: which studios, which live streams and videos, and which clips get the most views.

Built only from what Syno Clips already knows: every post it published and the view counts it reads back from the
platforms every two hours (YouTube, Instagram and Facebook; TikTok does not give them to apps like this one).
Nothing here calls a platform. A post's views are its total so far, counted on the day it was posted."""
import time

from . import creators, ctx, jobs, posting

PLATFORMS = ("youtube", "instagram", "tiktok", "facebook")
RANGES = (7, 30, 90, 365)


def _day(t):
    return time.strftime("%Y-%m-%d", time.localtime(t))


def report(days: int = 30) -> dict:
    days = days if days in RANGES else 30
    since = time.time() - days * 86400
    ctx.uid()                                     # signed-in only: everything below is this person's
    published = [p for p in posting._mine() if p["status"] == "posted"]
    posts = [p for p in published if (p.get("posted_at") or 0) >= since]
    studios = {c["id"]: c for c in creators.all_creators()}
    all_jobs = {j["id"]: j for j in jobs.list_jobs()}

    def clip_of(p):
        j = all_jobs.get(p["job"])
        return j, next((k for k in (j or {}).get("clips", []) if k["id"] == p["clip"]), None)

    # one row per clip (a clip posted to three accounts counts its views from all three)
    clips: dict = {}
    for p in posts:
        j, k = clip_of(p)
        key = (p["job"], p["clip"])
        row = clips.setdefault(key, {
            "job": p["job"], "clip": p["clip"], "title": (k or {}).get("title") or (k or {}).get("hook") or p.get("title") or "Clip",
            "cover": f"/media/{p['job']}/{k['cover']}" if k and k.get("cover") else "",
            "studio": (studios.get(p.get("creator")) or {}).get("name", ""), "studio_id": p.get("creator") or "",
            "live": bool(j and j.get("kind") == "live"), "score": (k or {}).get("score"),
            "views": 0, "counted": False, "posted_at": p.get("posted_at"), "posts": []})
        row["views"] += p.get("views") or 0
        row["counted"] = row["counted"] or p.get("views") is not None
        row["posted_at"] = min(row["posted_at"] or p["posted_at"], p["posted_at"])
        row["posts"].append({"platform": p["platform"], "account": p.get("account_name", ""), "views": p.get("views"),
                             "url": p.get("url") or ""})

    def roll(key_of, name_of):
        out: dict = {}
        for r in clips.values():
            k = key_of(r)
            if not k:
                continue
            g = out.setdefault(k, {"id": k, "name": name_of(r), "views": 0, "clips": 0, "posts": 0, "live": r["live"]})
            g["views"] += r["views"]
            g["clips"] += 1
            g["posts"] += len(r["posts"])
        for g in out.values():
            g["per_clip"] = round(g["views"] / g["clips"]) if g["clips"] else 0
        return sorted(out.values(), key=lambda g: -g["views"])

    by_studio = roll(lambda r: r["studio_id"], lambda r: r["studio"] or "No studio")
    by_video = roll(lambda r: r["job"], lambda r: (all_jobs.get(r["job"]) or {}).get("title") or "Video")
    for v in by_video:
        j = all_jobs.get(v["id"]) or {}
        v.update(studio=(studios.get(j.get("creator")) or {}).get("name", ""), created=j.get("created"))

    plat = {k: {"platform": k, "views": 0, "posts": 0, "counted": k != "tiktok"} for k in PLATFORMS}
    for p in posts:
        g = plat.setdefault(p["platform"], {"platform": p["platform"], "views": 0, "posts": 0, "counted": True})
        g["views"] += p.get("views") or 0
        g["posts"] += 1

    names = [_day(time.time() - i * 86400) for i in range(days - 1, -1, -1)]
    daily = {d: {"day": d, "views": 0, "posts": 0} for d in names}
    for p in posts:
        d = daily.get(_day(p["posted_at"]))
        if d:
            d["views"] += p.get("views") or 0
            d["posts"] += 1

    total = sum(r["views"] for r in clips.values())
    return {
        "days": days,
        "engagement": posting.social_totals(published, ctx.uid()),
        "totals": {"views": total, "posts": len(posts), "clips": len(clips),
                   "per_clip": round(total / len(clips)) if clips else 0,
                   "live_views": sum(r["views"] for r in clips.values() if r["live"]),
                   "upload_views": sum(r["views"] for r in clips.values() if not r["live"])},
        "studios": by_studio[:50],
        "streams": [v for v in by_video if v["live"]][:20],
        "videos": [v for v in by_video if not v["live"]][:20],
        "top_clips": sorted(clips.values(), key=lambda r: -r["views"])[:20],
        "platforms": [g for g in plat.values() if g["posts"] or g["platform"] in PLATFORMS],
        "daily": list(daily.values()),
        "updated": "Syno checks YouTube, Instagram and Facebook in batches every minute. Older posts can take longer to refresh. TikTok counts are unavailable.",
    }
