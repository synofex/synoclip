"""The settings this computer runs with, shown on the Settings page: the stream highlight rules, the dubbing keys
(ElevenLabs and the fast dub's voice service), and the proxies YouTube requests may go through (one for every request,
and proxies in other countries for channels YouTube blocks here). Sound effects and music for clips are under
/api/setup/sfx and /api/setup/music (studio/server.py).

There is no sign-in: the gate in studio/server.py lets only the owner of this computer in, and refuses any change that
did not come from our own pages."""
from fastapi import APIRouter, Body, Depends, HTTPException, Request

from . import admin as admins

def _owner(request: Request):
    """The owner of this Syno Clips (the account chosen at set-up). Anyone else gets "not found"."""
    u = getattr(request.state, "user", None)
    if not u or not u.is_admin or u.disabled:
        raise HTTPException(404)
    return u


router = APIRouter(prefix="/api/setup", dependencies=[Depends(_owner)])


def _note(who, action: str, detail: str, target=None):
    """A line in the record of settings changes (studio/admin.py)."""
    from . import db
    with db.engine.begin() as c:
        admins._log(c, who.id, action, target, detail)


# ---------------------------------------------------------------- the speech model on this computer (studio/local_asr.py)
@router.get("/local-stt")
def local_stt_view():
    from . import local_asr
    return local_asr.public()


@router.put("/local-stt")
def local_stt_save(request: Request, body: dict = Body(...)):
    """Choose Parakeet, Whisper or none. Choosing one switches the cloud speech service off, so this computer's
    model is the one that hears videos (the cloud key stays saved for later)."""
    from . import cloud_asr, local_asr
    try:
        out = local_asr.save(body.get("engine"), body.get("whisper_model"))
    except ValueError as e:
        raise HTTPException(400, str(e))
    if out["engine"] and cloud_asr.enabled():
        cloud_asr.disable()
    _note(_owner(request), "stt:local", out["label"] or "no speech model on this computer")
    return local_asr.public()


# ---------------------------------------------------------------- stream highlights (studio/replay.py)
@router.get("/highlights")
def highlights_view():
    from . import replay
    return replay.settings()


@router.put("/highlights")
def highlights_save(request: Request, body: dict = Body(...)):
    from . import replay
    try:
        out = replay.save_settings(body)
    except replay.Refused as e:
        raise HTTPException(400, str(e))
    _note(_owner(request), "highlights:settings", f"stream highlights: pass score {out['pass_score']}, "
                                               f"{out['keep_min']:g} min, {out['keep_days']:g} days")
    return out


def _dub_do(fn, *a):
    from . import dub
    try:
        return fn(*a)
    except dub.Refused as e:
        raise HTTPException(e.status, str(e))


# ---------------------------------------------------------------- dubbing (studio/dub.py, studio/fast_dub.py)
@router.get("/editor")
def editor_view():
    from . import dub
    return dub.admin_view()


@router.put("/editor")
def editor_save(request: Request, body: dict = Body(...)):
    from . import dub
    me = _owner(request)
    changed = _dub_do(dub.save_settings, body)
    _note(me, "editor:settings", ("changed " + ", ".join(c.replace("_", " ") for c in changed)) if changed else "saved, nothing changed")
    return dub.admin_view()


@router.post("/editor/test")
def editor_test():
    from . import dub
    return _dub_do(dub.test_key)


@router.delete("/editor/key")
def editor_forget_key(request: Request):
    from . import dub
    dub.forget_key()
    _note(_owner(request), "editor:settings", "removed the ElevenLabs key")
    return dub.admin_view()


@router.post("/editor/tts-test")
def editor_tts_test():
    from . import fast_dub
    return _dub_do(fast_dub.test_key)


@router.delete("/editor/tts-key")
def editor_forget_tts_key(request: Request):
    from . import dub
    dub.forget_key("tts_key")
    _note(_owner(request), "editor:settings", "removed the voice service key (fast dub)")
    return dub.admin_view()


# ---------------------------------------------------------------- how YouTube is reached (studio/reach.py)
_YT_TEST = "https://www.youtube.com/watch?v=jNQXAC9IVRw"      # the first video on YouTube: short, and always there


@router.get("/youtube")
def youtube_view():
    from . import reach
    return reach.public()


@router.post("/youtube/settings")
def youtube_save(request: Request, body: dict = Body(...)):
    """Save the proxies YouTube requests may go through. Passwords are never sent back: a line that still shows
    a hidden password keeps the saved one."""
    from . import reach
    try:
        out = reach.save(body.get("proxies") or [], bool(body.get("always")))
    except ValueError as e:
        raise HTTPException(400, str(e))
    n = len(out["proxies"])
    _note(_owner(request), "youtube:settings",
          f"{n} {'proxy' if n == 1 else 'proxies'}" + ("; always used for YouTube" if out["always"] else ""))
    return out


@router.post("/youtube/forget")
def youtube_forget(request: Request):
    """Remove the proxies saved here, so SYNOFEX_YT_PROXY in .env is used again."""
    from . import reach
    reach.forget()
    _note(_owner(request), "youtube:settings", "removed the saved proxies")
    return reach.public()


@router.post("/youtube/test")
def youtube_test(request: Request):
    """Ask YouTube for one video's details on every route, and say which routes it answers."""
    from . import auth, media, reach
    try:
        auth.throttle("yttest:" + _owner(request).id, 12, 600)
    except auth.AuthError:
        raise HTTPException(429, "That's a lot of tests. Wait a few minutes.")

    def check(route):
        with media._ydl({"socket_timeout": 15}, route) as ydl:
            if not (ydl.extract_info(_YT_TEST, download=False) or {}).get("title"):
                raise RuntimeError("YouTube sent nothing back.")

    return {"results": reach.test(check), "status": reach.public()}


@router.get("/geo")
def geo_view():
    from . import reach
    return reach.geo_public()


@router.post("/geo")
def geo_add(request: Request, body: dict = Body(...)):
    """Add a proxy in another country. Its address is kept on the server; only the country and host come back."""
    from . import reach
    try:
        out = reach.geo_add(body.get("country"), body.get("url"))
    except ValueError as e:
        raise HTTPException(400, str(e))
    added = reach._geo_public_one(reach._geo_entry(body.get("country"), body.get("url"), "saved"))
    _note(_owner(request), "geo:add", f"country proxy {added['country']} ({added['host']})")   # never the login
    return out


@router.delete("/geo/{pid}")
def geo_remove(pid: str, request: Request):
    from . import reach
    p = reach.geo_get(pid)
    try:
        out = reach.geo_remove(pid)
    except KeyError:
        raise HTTPException(404, "No such proxy.")
    except ValueError as e:
        raise HTTPException(400, str(e))
    _note(_owner(request), "geo:remove", f"country proxy {p['country']} ({reach._geo_public_one(p)['host']})" if p else "country proxy")
    return out


@router.post("/geo/{pid}/test")
def geo_test(pid: str, request: Request):
    """Open YouTube through this proxy and say whether it answered and from which country."""
    from . import auth, reach
    try:
        auth.throttle("geotest:" + _owner(request).id, 20, 600)
    except auth.AuthError:
        raise HTTPException(429, "That's a lot of tests. Wait a few minutes.")
    try:
        return {"result": reach.geo_test(pid), "status": reach.geo_public()}
    except KeyError:
        raise HTTPException(404, "No such proxy.")
