"""Hashtags: cleaning, spam left out, the mix each platform gets, a creator's always and never tags, clips picked
without the AI still get tags, and editing a clip's tags. No AI and no network."""
import os
import sys
import tempfile

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-tags-")
os.environ.update(DATABASE_URL="", SYNOFEX_AI_KEY="",
                  SYNOFEX_AI_KEY_FILE="", SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765", GOOGLE_CLIENT_ID="",
                  GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="", SYNOFEX_CREDITS="")
sys.path.insert(0, ".")
import numpy as np  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from studio import brain, creators, ctx, db, hashtags as H, jobs, posting, server  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


# ---- cleaning one tag
check("# and spaces go, words join in CamelCase", (H.clean("#funny moments"), H.clean("GTA 5"), H.clean("elon-musk")),
      ("FunnyMoments", "GTA5", "ElonMusk"))
check("empty, numbers only and one letter are not tags", (H.clean(""), H.clean("   "), H.clean("2024"), H.clean("#"), H.clean("x")),
      ("", "", "", "", ""))
check("at most 30 characters", len(H.clean("a" * 50)), 30)
check("Hindi script is written in Roman letters", H.clean("यार क्या है"), "YaarKyaHai")
check("other letters are kept", H.clean("café"), "café")
check("emoji and punctuation go", H.clean("🔥fire!!"), "fire")
check("links and @handles are not tags", (H.clean("www.example.com"), H.clean("@someone"), H.clean("shop.com")), ("", "", ""))

# ---- lists: spam, repeats, limits
check("spam tags always go", H.clean_list(["followforfollow", "#L4L", "like4like", "F4F", "instagood", "Valorant"]), ["Valorant"])
check("the same tag in other capitals is kept once", H.clean_list(["Valorant", "valorant", "VALORANT", "Jett"]), ["Valorant", "Jett"])
check("a typed line is split on commas", H.clean_list("funny moments, gta 5, #fyp"), ["FunnyMoments", "Gta5", "fyp"])
check("a typed line of #tags is split on #", H.clean_list("#one #two"), ["one", "two"])
check("at most 15 tags", len(H.clean_list([f"tag{i}x" for i in range(40)])), 15)
check("the AI's empty words and platform tags go", H.from_ai(["Valorant", "viral", "fyp", "Shorts", "Reels", "trending", "Jett"]),
      ["Valorant", "Jett"])

# ---- the mix per platform
clip = {"id": "clip01", "title": "1v4 ace", "category": "clutch", "hashtags": ["Valorant", "Jett", "TenZ", "Ace", "Ranked"]}
gamer = {"niche": "gaming", "always_tags": [], "never_tags": []}
m = H.mixes(clip, gamer)
check("YouTube: at most 5, the clip's own tags first, #Shorts last",
      (len(m["youtube"]) <= 5, m["youtube"][:3], m["youtube"][-1]), (True, ["Valorant", "Jett", "TenZ"], "Shorts"))
check("YouTube gets one tag for the kind of moment or niche", any(t in H.CATEGORY_TAGS["clutch"] + H.NICHE_TAGS["gaming"] for t in m["youtube"]), True)
check("Instagram: 3 to 5, ends with #Reels", (3 <= len(m["instagram"]) <= 5, m["instagram"][-1]), (True, "Reels"))
check("TikTok: 3 to 5, no #fyp and no platform tag", (3 <= len(m["tiktok"]) <= 5, [t for t in m["tiktok"] if t.lower() in ("fyp", "shorts", "reels")]), (True, []))
check("Facebook: 2 to 3, ends with #Reels", (2 <= len(m["facebook"]) <= 3, m["facebook"][-1]), (True, "Reels"))
check("no platform's list repeats a tag", all(len({t.lower() for t in v}) == len(v) for v in m.values()), True)
check("#Shorts never reaches Instagram, #Reels never reaches YouTube",
      ("Shorts" in m["instagram"] or "Shorts" in m["facebook"], "Reels" in m["youtube"]), (False, False))
check("the same clip always gets the same mix", H.mixes(clip, gamer), m)
check("YouTube's hidden tags take the full list (up to 15)",
      (H.search_tags(clip, gamer)[:5], len(H.search_tags(clip, gamer)) <= 15), (clip["hashtags"], True))

me = {"niche": "gaming", "always_tags": ["SynoClips", "Shorts"], "never_tags": ["Jett", "Gaming", "Reels"]}
m2 = H.mixes(clip, me)
check("always tags are added on every platform", all("SynoClips" in v for v in m2.values()), True)
check("never tags are taken out everywhere", any(t.lower() in ("jett", "gaming") for v in m2.values() for t in v), False)
check("a never tag can even switch off a platform tag", ("Reels" in m2["instagram"], m2["youtube"][-1]), (False, "Shorts"))
check("never tags are kept out of YouTube's hidden tags too", "Jett" in H.search_tags(clip, me), False)
check("limits hold with always tags", [len(m2[p]) <= H.LIMITS[p] for p in H.PLATFORMS], [True] * 4)

hing = {"id": "clip02", "title": "AI se naukri", "category": "take", "hashtags": ["ElonMusk", "AI Naukri", "Bharat"]}
mp = H.mixes(hing, {"niche": "podcast"})
check("a Hinglish podcast take mixes its topics with take and podcast tags",
      (mp["youtube"][:3], any(t in H.CATEGORY_TAGS["take"] + H.NICHE_TAGS["podcast"] for t in mp["youtube"])),
      (["ElonMusk", "AINaukri", "Bharat"], True))

bare = {"id": "c3", "category": "fail", "hashtags": []}
check("a clip with no tags of its own still gets tags everywhere", all(len(v) >= 2 for v in H.mixes(bare, {}).values()), True)
check("the no-AI fallback is never empty, for every kind of clip and niche",
      all(H.fallback(c, n) for c in H.CATEGORY_TAGS for n in H.NICHES), True)

# ---- clips picked without the AI
words = [{"w": w, "s": i * 0.5, "e": i * 0.5 + 0.4} for i, w in enumerate(("wait what is this " * 60).split())]
dbs = np.array([0.0] * 60 + [9.0] * 5 + [0.0] * 60)
loud = brain.fallback_by_loudness(dbs, words, 2, 30, 120)
smart = brain.fallback_smart(words, dbs, 2, 15, 40, 120)
check("clips picked by loudness have tags", bool(loud) and all(c["hashtags"] for c in loud), True)
check("clips picked without the AI have tags", bool(smart) and all(c["hashtags"] for c in smart), True)
check("an AI answer with no tags falls back to the kind of moment", brain._tidy({"category": "tip"}, 0, 1)["hashtags"][:1], ["Tips"])
check("the AI's tags are cleaned", brain._tidy({"hashtags": ["#Valorant", "fyp", "gta 5", "follow4follow"]}, 0, 1)["hashtags"],
      ["Valorant", "Gta5"])
from studio import reel  # noqa: E402
rj = {"clips": [{"id": "a", "hashtags": ["Valorant", "Jett"]}, {"id": "b", "hashtags": ["valorant", "Sova"]}]}
check("a reel named without the AI takes its clips' tags", reel._their_tags(rj, [{"clip": "a"}, {"clip": "b"}]), ["Valorant", "Jett", "Sova"])
check("...or general ones when they have none", bool(reel._their_tags({"clips": []}, [{"clip": "x"}])), True)
check("the prompt asks for specific tags and no generic ones", ("6 to 8 tags" in brain.RULES, "fyp" in brain.RULES), (True, True))

# ---- the post text
cap_yt = posting._caption(dict(clip, description="What a round."), dict(gamer, post_footer="Clipped by us"), "youtube")
check("YouTube's caption has #Shorts once", cap_yt.count("#Shorts"), 1)
check("caption: description, then tags, then the creator's line", cap_yt.split("\n\n")[0::2], ["What a round.", "Clipped by us"])
check("Instagram's caption uses its own mix", "#Reels" in posting._caption(clip, gamer, "instagram") and "#Shorts" not in posting._caption(clip, gamer, "instagram"), True)


# ---- creator settings and editing a clip's tags through the website
def signup(email):
    c = TestClient(server.app, base_url=BASE, follow_redirects=False)
    r = __import__("_signup").signup(c, {"email": email, "password": "test-pass-123", "name": "Sam Jones"}, ORIGIN)
    assert r.status_code == 200, r.text
    return c, r.json()["user"]


a, ua = signup("tags-ann@example.com")
b, ub = signup("tags-bob@example.com")
r = a.post("/api/creators", json={"name": "Ann plays"}, headers=ORIGIN)
cid = r.json()["id"]
r = a.put(f"/api/creators/{cid}", json={"niche": "gaming", "always_tags": "Ann Plays, #AnnClips, follow4follow, a, b c, d e, f g, h i",
                                         "never_tags": ["Twitch"] * 3 + [f"t{i}x" for i in range(30)]}, headers=ORIGIN)
c = r.json()
check("creator settings: niche, always (cleaned, spam out, at most 5) and never (at most 20)",
      (r.status_code, c["niche"], c["always_tags"][:2], len(c["always_tags"]), "follow4follow" in [t.lower() for t in c["always_tags"]], len(c["never_tags"])),
      (200, "gaming", ["AnnPlays", "AnnClips"], 5, False, 20))
check("an unknown niche becomes other", a.put(f"/api/creators/{cid}", json={"niche": "spam"}, headers=ORIGIN).json()["niche"], "other")
a.put(f"/api/creators/{cid}", json={"niche": "gaming"}, headers=ORIGIN)

with ctx.as_user(ua["id"]):
    job = jobs.create({"type": "url", "url": "https://www.youtube.com/watch?v=abc", "name": "A stream"}, {"creator": cid}, enqueue=False)
    job.update(duration=100.0, width=1920, height=1080, status="done", title="A stream", creator=cid)
    job["clips"].append({"id": "clip01", "status": "done", "file": "clip01.mp4", "title": "Ace", "description": "Big round.",
                         "category": "clutch", "hashtags": ["Valorant"], "score": 80, "start": 1.0, "end": 20.0, "version": 1})
    jobs.save(job)
jid = job["id"]
url = f"/api/jobs/{jid}/clips/clip01/hashtags"
r = a.get(url)
v = r.json()
check("the clip's tags and each platform's mix come from the server",
      (r.status_code, v["hashtags"], sorted(v["platforms"]), v["platforms"]["youtube"][0], v["platforms"]["youtube"][-1]),
      (200, ["Valorant"], ["any", "facebook", "instagram", "tiktok", "youtube"], "Valorant", "Shorts"))
check("the copy text has the title, description and tags", v["copy"]["any"].startswith("Ace\n\nBig round.\n\n#Valorant"), True)
check("another person cannot read them", b.get(url).status_code, 404)
before = job["clips"][0].get("version")
r = a.put(url, json={"hashtags": ["#Valorant", "valorant", "funny moments", "follow4follow", "", "123"] + [f"extra{i}x" for i in range(30)]}, headers=ORIGIN)
v = r.json()
check("saving cleans, drops spam and repeats, and keeps at most 15",
      (r.status_code, v["hashtags"][:2], len(v["hashtags"]), job["clips"][0]["hashtags"] == v["hashtags"]), (200, ["Valorant", "FunnyMoments"], 15, True))
check("saving tags does not make the clip again", (job["clips"][0]["status"], job["clips"][0].get("version")), ("done", before))
check("another person cannot change them", (b.put(url, json={"hashtags": ["x1"]}, headers=ORIGIN).status_code, job["clips"][0]["hashtags"][0]), (404, "Valorant"))
check("a bad body is taken as no tags", a.put(url, json={"hashtags": {"a": 1}}, headers=ORIGIN).json()["hashtags"], [])
check("an unknown clip is 404", a.get(f"/api/jobs/{jid}/clips/nope/hashtags").status_code, 404)

sys.exit(1 if fails else 0)
