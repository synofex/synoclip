"""Test connection: read-only checks that prove a connected account can post, without posting anything.

Each platform is asked a few harmless questions with the account's own sign-in, renewed first through the same app the
uploads use (accounts._acc_keys: the account owner's own app, or the server's). The answer is a short list of checks and,
when something is wrong, a plain-language problem: what happened, why, and numbered steps to fix it.

The same explanations are used when an upload fails (studio/posting.py): a post that failed for a reason that will not
fix itself (a missing permission, the wrong app) stops at once and shows how to fix it; only passing trouble (the network,
a busy platform, a daily limit) is tried again.

Nothing here ever returns or writes down a token or a secret: platform messages are cleaned first (scrub)."""
import re
import time

import httpx

from . import accounts, safe

IG, FB, TT = accounts.IG, accounts.FB, accounts.TT
NAMES = accounts.PLATFORM_NAMES
PUBLISH_SCOPE = {"youtube": "youtube.upload", "instagram": "instagram_business_content_publish",
                 "tiktok": "video.publish", "facebook": "pages_manage_posts"}
FB_NEED = ("pages_show_list", "pages_read_engagement", "pages_manage_posts")
# What posting needs, and what only an extra feature needs. Extra permissions someone granted on top are never a
# problem: only a missing REQUIRED one fails the test (required - granted), a missing optional one is just a note.
# "instagram_fb": an Instagram account connected with "Continue with Facebook" (Facebook Login permissions)
REQUIRED = {"youtube": {"youtube.upload"}, "facebook": set(FB_NEED), "tiktok": {"video.publish"},
            "instagram_fb": set(accounts.IGFB_NEED)}
OPTIONAL = {"youtube": {"youtube.readonly": "view counts in Syno Clips"}, "facebook": {"read_insights": "view counts in Syno Clips", "business_management": "finding Pages owned by a Business portfolio"},
            "tiktok": {"user.info.basic": "showing the profile name"},
            "instagram_fb": {"pages_read_engagement": "reading the linked Page", "business_management": "finding Pages owned by a Business portfolio"}}
# a broader permission that includes a narrower one
COVERS = {"youtube": {"youtube": {"youtube.upload", "youtube.readonly"}, "youtube.force-ssl": {"youtube.upload", "youtube.readonly"}}}


class Fail(Exception):
    """A check that did not pass: the platform's answer (cleaned before anyone sees it), and its HTTP status."""

    def __init__(self, text, status=0, code="", why=""):
        super().__init__(str(text))
        self.status, self.code, self.why = status, code, why


# ------------------------------------------------------------------ keeping secrets out of every message
_SECRETISH = [re.compile(p, re.I) for p in (
    r"(access_token|refresh_token|client_secret|fb_exchange_token|input_token|code|token|SESSDATA|bili_jct|access_key)=[^&\s\"';]+",
    r"\"(access_token|refresh_token|client_secret|id_token)\"\s*:\s*\"[^\"]*\"",
    r"\b(Bearer|OAuth)\s+[\w.\-~+/=|]+",
    r"\b(EAA|IGQ|IGAA|ya29\.|1//|act\.|rft\.|GOCSPX-)[\w.\-~|]+",
    r"\b\d{6,25}\|[\w\-]{16,}",                                  # a Meta app token: app id | app secret
    r"[A-Za-z0-9_\-]{40,}")]                                      # anything long enough to be a token


def scrub(text, acc=None) -> str:
    """A platform message, safe to show and store: no tokens, no secrets, no server paths."""
    s = str(text or "")
    for k in ("access_token", "refresh_token", "token", "user_token", "sessdata", "bili_jct"):
        v = (acc or {}).get(k)
        if v and len(str(v)) >= 8:
            s = s.replace(str(v), "[hidden]")
    try:
        for which in ("own", "server"):
            _, secret = accounts.keys_for((acc or {}).get("owner"), accounts.app_platform(acc), which) if acc else ("", "")
            if secret and len(secret) >= 8:
                s = s.replace(secret, "[hidden]")
    except Exception:  # noqa: BLE001 - cleaning must never fail
        pass
    for rx in _SECRETISH:
        s = rx.sub(lambda m: (m.group(1) + "=[hidden]") if m.re is _SECRETISH[0] else "[hidden]", s)
    return safe.friendly(s, 300).strip()


# ------------------------------------------------------------------ plain-language problems
def _console(platform, acc):
    app_id = str((acc or {}).get("app_id") or "")
    if platform == "youtube":
        return "https://console.cloud.google.com/apis/credentials"
    if platform in ("instagram", "facebook"):
        return f"https://developers.facebook.com/apps/{app_id}/" if re.fullmatch(r"\d{6,25}", app_id) else "https://developers.facebook.com/apps"
    if platform == "bilibili":
        return "https://open.bilibili.com/"
    return "https://developers.tiktok.com/apps/"


def _whose(acc, admin):
    """Who can change the app: the person (their own app, or they run the server), or whoever runs the server."""
    return "own" if (acc or {}).get("app") == "own" else "admin" if admin else "server"


SERVER_APP_STEP = "This account uses this server's app: send the app steps below to the person who runs Syno Clips."


def problem(code, platform, acc=None, admin=False, scope="", detail="") -> dict:
    """The explanation for one kind of trouble: {code, title, why, fix: [steps], links: [{label, url}], reconnect,
    permanent}. `detail` is the platform's own (cleaned) words, shown small for anyone who wants them."""
    name, whose = NAMES.get(platform, "The platform"), _whose(acc, admin)
    console = _console(platform, acc)
    links, reconnect, permanent = [], False, True
    scope = scope or PUBLISH_SCOPE.get(platform, "")
    app_steps_note = [SERVER_APP_STEP] if whose == "server" else []
    if code == "reconnect":
        title, why = f"Reconnect {name}", f"{name} no longer accepts this account's sign-in. It expired, the password changed, or access was removed."
        fix = [f"Press Reconnect below and sign in on {name}.", "Allow everything Syno Clips asks for, then test again."]
        if platform == "youtube" and whose != "server":
            fix.append("If this keeps happening every few days: your Google app is still in Testing, and Google ends test sign-ins "
                       "after 7 days. In Google Cloud open Google Auth Platform, Audience, and press Publish app.")
            links.append({"label": "Google Auth Platform: Audience", "url": "https://console.cloud.google.com/auth/audience"})
        if platform == "facebook":
            fix.insert(1, "Choose this Page again in the list Facebook shows.")
        reconnect = True
    elif code == "missing_permission":
        title, why = f"{name} permission missing: {scope}", f"Syno Clips was not given the {scope} permission, so it cannot post here."
        if platform == "youtube":
            fix = app_steps_note + ([
                "Open Google Cloud, Google Auth Platform, Data access (the OAuth consent screen's Scopes).",
                "Press Add or remove scopes and add youtube.upload and youtube.readonly, then Save."]) + [
                "Press Reconnect, and on Google's page tick every box (Google lets you untick them, and one was left out)."]
            links.append({"label": "Google Auth Platform: Data access", "url": "https://console.cloud.google.com/auth/scopes"})
            links.append({"label": "Your Google account's app access", "url": "https://myaccount.google.com/permissions"})
        elif platform == "instagram" and accounts.via_facebook(acc or {}):
            fix = app_steps_note + ([
                "Open your app in Meta for Developers (the same app as Facebook Pages), then Use cases.",
                "Add the use case \"Manage messaging & content on Instagram\" (or the Instagram product, API setup with "
                "Facebook login).",
                "Add the permissions instagram_basic, instagram_content_publish and pages_show_list (and "
                "pages_read_engagement).",
                "While the app is in development, only people with a role on the app can connect: add yourself under App "
                "roles, or submit App Review for these permissions and switch the app to Live."]) + [
                "Press Reconnect, allow every permission and choose the Page linked to your Instagram account."]
            links.append({"label": "Meta for Developers: your app", "url": console})
        elif platform == "instagram":
            fix = app_steps_note + ([
                "Open your app in Meta for Developers, then Instagram, API setup with Instagram login.",
                "Under Permissions, add instagram_business_basic and instagram_business_content_publish."]) + [
                "Press Reconnect and leave every box ticked on Instagram's page."]
            links.append({"label": "Meta for Developers: your app", "url": console})
        elif platform == "facebook":
            fix = app_steps_note + ([
                "Open your app in Meta for Developers, then Use cases.",
                "Add the use case \"Manage everything on your Page\" and add pages_show_list, pages_read_engagement and "
                "pages_manage_posts to it.",
                "If you use Facebook Login for Business instead: open Facebook Login for Business, Configurations, Edit "
                "permissions, and add the same three. A configuration only grants its own list, whatever Syno Clips asks for."]) + [
                "Press Reconnect, allow every permission and choose this Page again."]
            links.append({"label": "Meta for Developers: your app", "url": console})
        else:
            fix = app_steps_note + ([
                "Open TikTok for Developers, then your app.",
                "Under Products, add Content Posting API and turn on Direct Post; under Scopes, add video.publish. Save "
                "(TikTok may review the change)."]) + [
                "Press Reconnect and allow posting on TikTok's page."]
            links.append({"label": "TikTok for Developers: your apps", "url": console})
        reconnect = True
    elif code == "ig_personal":
        title, why = "Switch Instagram to a Professional account", "Instagram only lets apps post to Creator and Business accounts. This one is a personal account."
        fix = ["In the Instagram app open your profile, the menu, then Account type and tools.",
               "Choose Switch to professional account and pick Creator or Business (it is free).",
               "Come back and press Reconnect."]
        links.append({"label": "Instagram help: professional accounts", "url": "https://help.instagram.com/502981923235522"})
        reconnect = True
    elif code == "ig_unlinked":
        title, why = "Instagram isn't linked to a Facebook Page", (
            "Continue with Facebook only finds Instagram professional accounts that are linked to a Facebook Page you "
            "manage, and this one isn't linked (any more).")
        fix = ["In the Instagram app: Settings, Account type and tools, and switch to a professional account if it isn't one.",
               "Link it to your Facebook Page: on Facebook open the Page's settings, Linked accounts, Instagram, and connect it.",
               "Press Reconnect, sign in with the Facebook account that manages that Page, and choose the Page."]
        links.append({"label": "Facebook help: link Instagram to a Page", "url": "https://www.facebook.com/help/1148909221857370"})
        reconnect = True
    elif code == "app_dev":
        title, why = f"Your {name} app isn't open to this account yet", (
            f"The {name} app is still in development (or waiting for review), and this account isn't allowed to use it yet.")
        if platform == "youtube":
            fix = app_steps_note + ["In Google Cloud open Google Auth Platform, Audience.",
                                    "Add this Google account under Test users, or press Publish app.", "Press Reconnect."]
            links.append({"label": "Google Auth Platform: Audience", "url": "https://console.cloud.google.com/auth/audience"})
        elif platform in ("instagram", "facebook"):
            fb_login = platform == "facebook" or accounts.via_facebook(acc or {})
            who = "a tester (or developer)" if fb_login else "an Instagram tester"
            who_acc = "the Facebook account you sign in with" if platform == "instagram" and fb_login else "this account"
            fix = app_steps_note + [f"Open your app in Meta for Developers, App roles, Roles, and add {who_acc} as {who}.",
                                    "Accept the invite (Facebook: the notification)." if fb_login else
                                    "Accept the invite (Instagram: Settings, Website permissions, Tester invites; Facebook: the notification).",
                                    "For everyone else: submit App Review for the permissions and switch the app to Live.",
                                    "Press Reconnect."]
            links.append({"label": "Meta for Developers: your app", "url": console})
        else:
            fix = app_steps_note + ["Open TikTok for Developers, your app, and add this TikTok account under Sandbox, Target users, "
                                    "or submit the app for review.", "Press Reconnect."]
            links.append({"label": "TikTok for Developers: your apps", "url": console})
        reconnect = True
    elif code == "app_unaudited":
        title, why = "TikTok only allows private posts for now", "Your TikTok app hasn't passed TikTok's review, so it can only post videos as private (only you see them)."
        fix = app_steps_note + ["Open TikTok for Developers, your app, and submit it for review with the Content Posting API (Direct Post).",
                                "Until then, set the streamer's visibility to Private or post by hand."]
        links.append({"label": "TikTok for Developers: your apps", "url": console})
    elif code == "invalid_app":
        title, why = "That's the Facebook app ID, not the Instagram app ID", (
            "Instagram answered \"Invalid platform app\": Instagram sign-in needs the Instagram app ID and secret, which are "
            "different from the Facebook app's.")
        fix = app_steps_note + ["Open your app in Meta for Developers, then Instagram, API setup with Instagram login.",
                                "Copy the Instagram app ID and Instagram app secret shown there.",
                                "Paste them in Integrations, Instagram, Use your own Instagram app, Replace keys, and Save.",
                                "Press Reconnect."]
        links.append({"label": "Meta for Developers: your app", "url": console})
        reconnect = True
    elif code == "app_keys":
        title, why = f"The {name} app's keys were changed", (f"{name} doesn't accept the app's id or secret any more: the app was "
                                                             "deleted, or its secret was reset.")
        fix = app_steps_note + [f"Open your app in {accounts.CONSOLES.get(platform, name)} and copy the id and secret again (reset the secret if you are not sure).",
                                f"Paste them in Integrations, {name}, Use your own {name} app, Replace keys, and Save.",
                                "Press Reconnect."]
        links.append({"label": accounts.CONSOLES.get(platform, name), "url": console})
        reconnect = True
    elif code == "api_disabled":
        title, why = "YouTube Data API is switched off", "The Google Cloud project behind the app doesn't have YouTube Data API v3 turned on."
        fix = app_steps_note + ["Open Google Cloud, APIs & Services, Library.", "Search YouTube Data API v3 and press Enable.",
                                "Wait a minute, then test again."]
        links.append({"label": "YouTube Data API v3", "url": "https://console.cloud.google.com/apis/library/youtube.googleapis.com"})
    elif code == "account_problem":
        title, why = f"This {name} account can't post right now", detail or f"{name} says this account can't publish."
        fix = [f"Open {name} and check the account for notices (a warning, a restriction, or a missing channel or Page role).",
               "Fix what it says, then test again."]
        detail = ""
    elif code == "ig_refused":
        title = "Instagram refused to publish on this account"
        why = ("The video uploaded, but Instagram stopped it at the last step with a general error. Other Instagram "
               "accounts on the same app post fine, so Instagram has something pending on this account.")
        fix = ["Open the Instagram app signed in as this account and look for a notice: \"confirm it's you\", a "
               "security check, a warning or a restriction. Complete it.",
               "Post one Reel by hand from the app, to check the account can publish.",
               "In Meta Business settings, Instagram accounts: if it shows \"Login needed\", log in again.",
               "Then press Reconnect here and retry the post."]
        reconnect, permanent = True, True
    elif code == "cookie_expired":
        title, why = "Paste a new Bilibili cookie", ("Bilibili no longer accepts the cookie saved for this account: it "
                                                     "expired, or you signed out or changed your password.")
        fix = ["Sign in to bilibili.com in your browser.",
               "Copy the SESSDATA and bili_jct cookies again (browser developer tools, Application, Cookies).",
               "Paste them in Integrations, Bilibili, then press Retry on the post."]
        reconnect, permanent = False, True
    elif code == "cookie_off":
        title, why = "Bilibili cookie posting is off", ("Posting to Bilibili with a cookie is switched off on this server.")
        fix = ["Connect Bilibili the official way (Integrations, Bilibili, Connect).",
               "Or ask the person who runs Syno Clips to switch cookie posting on."]
        reconnect, permanent = False, True
    elif code == "no_app":
        title, why = "Bilibili isn't set up on this server", ("Posting to Bilibili needs this server's Bilibili Open "
                                                              "Platform app, and none is saved.")
        fix = ["The person who runs Syno Clips registers an app at open.bilibili.com and saves its client id and secret "
               "in Settings, Integrations, with the other platforms' apps.", "Then press Connect again."]
        links.append({"label": "Bilibili Open Platform", "url": "https://open.bilibili.com/"})
        reconnect, permanent = False, True
    elif code == "rate_limit":
        title, why = f"{name}'s limit reached for now", f"{name} allows only so many posts or requests in a day, and this account (or app) has used them up."
        fix = ["Wait: the limit resets by itself (usually within 24 hours). Waiting posts are tried again later."]
        if platform == "youtube":
            fix.append("For more than about 6 uploads a day, ask Google for more quota (Google Cloud, YouTube Data API, Quotas).")
            links.append({"label": "YouTube API quotas", "url": "https://console.cloud.google.com/apis/api/youtube.googleapis.com/quotas"})
        permanent = False
    elif code == "network":
        title, why = f"Couldn't reach {name}", f"The connection to {name} failed or timed out. This is usually brief."
        fix = ["Try again in a minute."]
        permanent = False
    elif code == "platform_down":
        title, why = f"{name} is having trouble", f"{name} answered with an error on its side. This is usually brief."
        fix = ["Try again in a few minutes."]
        permanent = False
    else:
        code, title, why = "unknown", f"{name} refused", f"{name} said no, without a reason Syno Clips recognises."
        fix = ["Try again in a few minutes.", "If it keeps failing, press Reconnect."]
        reconnect, permanent = True, False
    return {"code": code, "title": title, "why": why, "fix": fix, "links": links, "reconnect": reconnect,
            "permanent": permanent, "platform": platform, **({"detail": detail} if detail else {})}


_SCOPES_ANY = sorted({s.rsplit("/", 1)[-1] for v in accounts.SCOPE_LIST.values() for s in v} | set(accounts.IGFB_SCOPES.split(",")),
                     key=len, reverse=True)


def _named_scope(platform, text):
    for s in _SCOPES_ANY:
        if s in text and (platform != "facebook" or s.startswith("pages_") or s == "read_insights"):
            return s
    return PUBLISH_SCOPE.get(platform, "")


def classify(platform, text, status=0) -> tuple:
    """(problem code, named permission) for a platform's answer."""
    t = str(text or "").lower()
    if platform == "youtube":
        if re.search(r"invalid_client|unauthorized_client|deleted_client|client secret|the oauth client was", t):
            return "app_keys", ""
        if re.search(r"accessnotconfigured|service_disabled|has not been used in project|api has not been used", t):
            return "api_disabled", ""
        if re.search(r"insufficientpermissions|access_token_scope_insufficient|insufficient authentication scopes|scope", t):
            return "missing_permission", _named_scope(platform, t)
        if re.search(r"quotaexceeded|dailylimitexceeded|ratelimitexceeded|uploadlimitexceeded|userratelimit|exceeded your quota", t):
            return "rate_limit", ""
        if re.search(r"org_internal|admin_policy_enforced|access_denied|not a test user|has not completed the google verification", t):
            return "app_dev", ""
        if re.search(r"invalid_grant|expired or revoked|invalid credentials|autherror|unauthenticated|invalid_token", t) or status == 401:
            return "reconnect", ""
        if re.search(r"channelsuspended|channelclosed|youtubesignuprequired|channelnotfound|no youtube channel|suspended|forbidden", t):
            return "account_problem", ""
    elif platform in ("instagram", "facebook"):
        code = re.search(r'"code"\s*:\s*(\d+)|\(#(\d+)\)', t)
        num = int(next(g for g in code.groups() if g)) if code else 0
        if "invalid platform app" in t:
            return "invalid_app", ""
        if re.search(r"client secret|client_secret|invalid app id|invalid client|error validating application|application has been deleted", t) or num in (101,):
            return "app_keys", ""
        if re.search(r"tester|developer role|app not active|in development mode|app is in development|not been approved|not available to this user", t):
            return "app_dev", ""
        if re.search(r"rate limit|too many calls|request limit|reduce the amount|maximum number of|2207042|content_publishing_limit", t) or num in (4, 17, 32, 613, 80001, 80002):
            return "rate_limit", ""
        if platform == "instagram" and re.search(r"not linked to (the|a|any|your) (facebook )?page|has an instagram professional account linked", t):
            return "ig_unlinked", ""
        if re.search(r"professional account|not a business|personal account|media_creator", t):
            return "ig_personal", ""
        if re.search(r"error validating access token|session has expired|invalid oauth|cannot parse access token|has not authorized|"
                     r"password|logged out|token.*(expired|invalid)", t) or num in (102, 190, 463, 467) or status == 401:
            return "reconnect", ""
        if re.search(r"administrator, editor|create_content|not have.*role|page role", t):
            return "account_problem", ""
        if re.search(r"permission|pages_|instagram_business|instagram_basic|instagram_content_publish|publish_video|not authorized|requires", t) \
                or num in (10, 200, 230, 283, 299):
            return "missing_permission", _named_scope(platform, t)
        if re.search(r"restricted|blocked|disabled|checkpoint|unpublished page", t) or num in (368,):
            return "account_problem", ""
        if platform == "instagram" and re.search(r"2207085|2207001|2207032", t):
            # Seen live: one Instagram account refused every publish with "Fatal" (2207085, not transient) while
            # another on the same Page app posted fine: a problem with that Instagram account, not with Syno Clips
            return "ig_refused", ""
    elif platform == "bilibili":
        if re.search(r"\(-101\)|账号未登录|cookie (?:expired|no longer)|signed this cookie out", t):
            return "cookie_expired", ""
        if re.search(r"client_id|client_secret|appkey|invalid app|签名|signature", t):
            return "app_keys", ""
        if re.search(r"\(-412\)|\(-352\)|\(21070\)|\(21540\)|频繁|too many|rate", t):
            return "rate_limit", ""
        if re.search(r"access.?token|refresh_token|invalid_grant|\(-2\)|\(-401\)|expired", t) or status == 401:
            return "reconnect", ""
        if re.search(r"\(21012\)|\(21013\)|封禁|banned|禁言", t):
            return "account_problem", ""
    elif platform == "tiktok":
        if re.search(r"invalid_client|client_key|client_secret|non_existent_client", t):
            return "app_keys", ""
        if "unaudited_client" in t:
            return "app_unaudited", ""
        if re.search(r"scope_not_authorized|scope_permission_missed|insufficient.?scope|video\.publish", t):
            return "missing_permission", "video.publish"
        if re.search(r"reached_active_user_cap|not_in_sandbox|sandbox|target user", t):
            return "app_dev", ""
        if re.search(r"rate_limit|spam_risk_too_many|too many|daily", t):
            return "rate_limit", ""
        if re.search(r"spam_risk_user_banned|banned|privacy_level_option_mismatch", t):
            return "account_problem", ""
        if re.search(r"access_token_invalid|invalid_grant|refresh_token|token_expired|expired|revoked|invalid_token", t) or status == 401:
            return "reconnect", ""
    if re.search(r"timed out|timeout|connecterror|connection (reset|refused|aborted)|name or service|getaddrinfo|network", t):
        return "network", ""
    if status >= 500 or re.search(r"\((5\d\d)\)|internal error|temporarily unavailable|service unavailable|backend error|try again later", t):
        return "platform_down", ""
    return "unknown", ""


def explain(platform, err, acc=None, admin=False) -> dict:
    """The plain-language problem for an error raised while testing or uploading."""
    if isinstance(err, accounts.CookieExpired):
        return problem("cookie_expired", platform, acc, admin)
    if platform == "bilibili" and isinstance(err, accounts.NeedsReconnect):
        from . import bilipost
        if isinstance(err, bilipost.CookieOff):
            return problem("cookie_off", platform, acc, admin)
        if str(err) == bilipost.NO_APP:
            return problem("no_app", platform, acc, admin)
    if isinstance(err, accounts.NeedsReconnect):
        p = problem("reconnect", platform, acc, admin)
        p["why"] = "The app this account was connected with was removed or replaced in Integrations."
        return p
    if isinstance(err, httpx.TransportError):
        return problem("network", platform, acc, admin)
    text = f"{err} {getattr(err, 'code', '') or ''}"
    code, scope = classify(platform, text, getattr(err, "status", 0) or 0)
    why = getattr(err, "why", "")
    return problem(code, platform, acc, admin, scope=scope, detail=why or (scrub(err, acc) if code in ("unknown", "account_problem") else ""))


# ------------------------------------------------------------------ talking to the platforms
def _ask(method, url, what, **kw):
    """One request: its JSON, or Fail with the platform's (raw, cleaned later) answer."""
    r = (httpx.get if method == "GET" else httpx.post)(url, timeout=kw.pop("timeout", 20), **kw)
    try:
        data = r.json()
    except ValueError:
        data = {}
    data = data if isinstance(data, dict) else {}
    err = data.get("error")
    if r.status_code >= 400 or (err and not (isinstance(err, dict) and err.get("code") == "ok")):   # TikTok: "ok" is success
        raise Fail(f"{what} ({r.status_code}): {str(r.text)[:400]}", r.status_code,
                   (err.get("code") if isinstance(err, dict) else err) or "")
    return data


def _short(scope):
    return scope.rsplit("/", 1)[-1]


def _permissions(run, platform, granted, label):
    """Compare what was granted with what is needed: missing required ones fail (Fail), missing optional ones and
    extras only add a line."""
    direct = have = {_short(x) for x in granted}
    used = set()
    for broad, narrow in COVERS.get(platform, {}).items():
        if broad in direct:
            if (REQUIRED[platform] | set(OPTIONAL.get(platform, {}))) & narrow - direct:
                used.add(broad)
            have = have | narrow
    missing = sorted(REQUIRED[platform] - have)
    if missing:
        run.bad(label, "Missing " + ", ".join(missing))
        raise Fail("missing permission " + missing[0], 403, "insufficientPermissions" if platform == "youtube" else
                   "scope_not_authorized" if platform == "tiktok" else 200)
    run.ok(label, ", ".join(sorted(REQUIRED[platform])) + " granted.")
    for opt, feature in OPTIONAL.get(platform, {}).items():
        if opt not in have:
            run.info("Optional permission", f"{opt} wasn't granted: {feature} won't work. Posting still works.")
    extra = sorted(direct - REQUIRED[platform] - set(OPTIONAL.get(platform, {})) - used - {"openid", "email", "profile", "public_profile"})
    if extra:
        run.info("Extra permissions", f"Extra permissions granted: {', '.join(extra[:8])} (not used, fine).")


class _Run:
    def __init__(self, acc, admin):
        self.acc, self.admin, self.checks, self.facts, self.notes = acc, admin, [], [], []

    def ok(self, name, detail=""):
        self.checks.append({"name": name, "ok": True, "detail": detail})

    def warn(self, name, detail):
        self.checks.append({"name": name, "ok": True, "warn": True, "detail": detail})

    def info(self, name, detail):
        self.checks.append({"name": name, "ok": True, "info": True, "detail": detail})

    def bad(self, name, detail=""):
        self.checks.append({"name": name, "ok": False, "detail": detail})


def _youtube(run):
    acc = run.acc
    cid, secret = accounts._acc_keys(acc, "youtube")
    tok = _ask("POST", "https://oauth2.googleapis.com/token", "Renewing the YouTube sign-in", timeout=30, data={
        "client_id": cid, "client_secret": secret, "refresh_token": acc["refresh_token"], "grant_type": "refresh_token"})
    if not tok.get("access_token"):
        raise Fail("invalid_grant: no access token came back", 400)
    acc.update(access_token=tok["access_token"], expires=time.time() + tok.get("expires_in", 3600) - 60)
    accounts._put(acc)
    run.ok("Sign-in renews", "Google renewed the sign-in with your app.")
    info = _ask("GET", "https://oauth2.googleapis.com/tokeninfo", "Reading the granted permissions",
                params={"access_token": acc["access_token"]})
    _permissions(run, "youtube", str(info.get("scope", "")).split(), "Permission to upload")
    ch = _ask("GET", "https://www.googleapis.com/youtube/v3/channels", "Reading the channel",
              params={"part": "snippet,status", "mine": "true"}, headers={"Authorization": f"Bearer {acc['access_token']}"})
    items = ch.get("items") or []
    if not items:
        run.bad("Channel", "This Google account has no YouTube channel.")
        raise Fail("channelNotFound", 404, why="This Google account has no YouTube channel. Create one on YouTube, then test again.")
    item = items[0]
    title, status = (item.get("snippet") or {}).get("title") or acc.get("name", ""), item.get("status") or {}
    run.ok("Channel", title)
    run.facts.append(["Channel", title])
    if status.get("isLinked") is False:
        run.bad("Channel can upload", "YouTube says the channel isn't fully set up.")
        raise Fail("channelNotFound", 403, why="The channel isn't fully set up. Open YouTube, finish creating the channel, then test again.")
    lu = status.get("longUploadsStatus")
    if lu:
        run.facts.append(["Videos over 15 minutes", {"allowed": "Allowed", "eligible": "Not yet (verify the channel on YouTube)",
                                                     "disallowed": "Not allowed"}.get(lu, lu)])
    if status.get("privacyStatus"):
        run.facts.append(["Channel visibility", str(status["privacyStatus"]).capitalize()])


def _publish_limit(run, lim):
    """Instagram's posts-left-today answer, as a fact and a check (both sign-in kinds answer the same way)."""
    row = (lim.get("data") or [{}])[0] if isinstance(lim.get("data"), list) else lim
    used, total = int(row.get("quota_usage") or 0), int((row.get("config") or {}).get("quota_total") or 0)
    if total:
        left = max(0, total - used)
        run.facts.append(["Posts left today", f"{left} of {total}"])
        if left <= 0:
            run.bad("Posts left today", f"All {total} used.")
            raise Fail(f"content_publishing_limit reached: {used} of {total}", 429)
        run.ok("Posts left today", f"{left} of {total}")
    else:
        run.ok("Permission to publish", "Instagram answered the posting-limit check.")


def _meta_granted(acc, token):
    """The Facebook Login permissions this account was given: from the person's own sign-in when it still works,
    otherwise from the Page token itself (asked with the app's own token). None when neither can be read."""
    if acc.get("user_token"):
        try:
            perms = _ask("GET", f"{FB}/me/permissions", "Checking the Facebook permissions",
                         params={"access_token": acc["user_token"]}).get("data", [])
            return {p.get("permission") for p in perms if p.get("status") == "granted"}
        except Fail as e:
            if classify("facebook", str(e), e.status)[0] != "reconnect":
                raise
    cid, secret = accounts._acc_keys(acc, "facebook")       # NeedsReconnect when the app was removed: says Reconnect
    if not (cid and secret):
        return None
    d = _ask("GET", f"{FB}/debug_token", "Checking the Page sign-in",
             params={"input_token": token, "access_token": f"{cid}|{secret}"}).get("data") or {}
    if d.get("is_valid") is False:
        raise Fail("Error validating access token: " + str((d.get("error") or {}).get("message") or "not valid"), 400, 190)
    if d.get("app_id") and str(d["app_id"]) != str(cid):
        raise Fail("Error validating access token: made by a different app", 400, 190)
    return set(d.get("scopes") or [])


def _page_role(run, acc, page):
    """Whether the person's role on the Page lets them create content (posting to the Page or its Instagram)."""
    tasks = None
    if acc.get("user_token"):
        try:
            got = _ask("GET", f"{FB}/me/accounts", "Reading your Page roles",
                       params={"fields": "id,tasks", "limit": 100, "access_token": acc["user_token"]}).get("data", [])
            row = next((p for p in got if str(p.get("id")) == str(page)), None)
            tasks = row.get("tasks") if row else []
        except Fail:
            tasks = None
    if tasks is None:
        tasks = acc.get("tasks")
    if tasks is not None:
        if "CREATE_CONTENT" not in tasks:
            run.bad("Your role on the Page", "Your Page role doesn't include creating content.")
            raise Fail("CREATE_CONTENT missing", 403, why="Your role on this Page doesn't allow posting. Ask a Page admin to give you "
                       "content (or full) access in the Page's settings, then test again.")
        run.ok("Your role on the Page", "Can create content.")


def _instagram_fb(run):
    """An Instagram account connected with Continue with Facebook: everything through graph.facebook.com, with the
    linked Page's token (it does not expire, so nothing is renewed)."""
    acc = run.acc
    accounts._usable(acc)
    token, igid, page = acc["token"], str(acc["user_id"]), str(acc.get("page_id") or "")
    me = _ask("GET", f"{FB}/{igid}", "Reading the Instagram account", params={"fields": "id,username", "access_token": token})
    user = "@" + str(me.get("username") or acc.get("name", "").lstrip("@"))
    run.ok("Sign-in works", f"{user}, through Facebook")
    run.facts.append(["Profile", user])
    if page:
        pg = _ask("GET", f"{FB}/{page}", "Reading the linked Facebook Page",
                  params={"fields": "id,name,instagram_business_account", "access_token": token})
        run.facts.append(["Facebook Page", pg.get("name") or acc.get("page_name") or page])
        if str((pg.get("instagram_business_account") or {}).get("id") or "") != igid:
            run.bad("Linked to the Page", "This Instagram account is no longer linked to the Facebook Page.")
            raise Fail("Instagram account is not linked to the Facebook Page", 400)
        run.ok("Linked to the Page", pg.get("name") or acc.get("page_name") or "")
    granted = _meta_granted(acc, token)
    if granted is not None:
        _permissions(run, "instagram_fb", granted, "Permissions")
    else:
        run.warn("Permissions", "Couldn't read the granted permissions (no app keys for this account).")
    if page:
        _page_role(run, acc, page)
    _publish_limit(run, _ask("GET", f"{FB}/{igid}/content_publishing_limit", "Reading the posting limit",
                             params={"fields": "quota_usage,config", "access_token": token}))


def _instagram(run):
    acc = run.acc
    if accounts.via_facebook(acc):
        return _instagram_fb(run)
    accounts._usable(acc)
    old = acc.get("token")
    token = accounts._ig_token(acc)                                     # renewed weekly, as the upload does
    if token != old:
        run.ok("Sign-in renews", "Instagram renewed the sign-in.")
    auth = {"Authorization": f"Bearer {token}"}
    me = _ask("GET", f"{IG}/me", "Reading the Instagram account", params={"fields": "user_id,username,account_type"}, headers=auth)
    run.ok("Sign-in works", "@" + str(me.get("username") or acc.get("name", "").lstrip("@")))
    run.facts.append(["Profile", "@" + str(me.get("username") or acc.get("name", "").lstrip("@"))])
    kind = str(me.get("account_type") or "").upper()
    if kind not in ("BUSINESS", "MEDIA_CREATOR"):
        run.bad("Professional account", "This is a personal Instagram account.")
        raise Fail("personal account: account_type " + (kind or "unknown"), 400)
    run.ok("Professional account", {"BUSINESS": "Business account", "MEDIA_CREATOR": "Creator account"}[kind])
    age = time.time() - acc.get("token_time", time.time())
    if age > 55 * 86400:
        run.warn("Sign-in age", "The sign-in is almost 60 days old. Instagram may end it soon: reconnect to be safe.")
    _publish_limit(run, _ask("GET", f"{IG}/{me.get('user_id') or acc.get('user_id')}/content_publishing_limit",
                             "Reading the posting limit", params={"fields": "quota_usage,config"}, headers=auth))


def _facebook(run):
    acc = run.acc
    accounts._usable(acc)
    token, page = acc["token"], acc["page_id"]
    me = _ask("GET", f"{FB}/{page}", "Reading the Facebook Page", params={"fields": "id,name,link", "access_token": token})
    name = me.get("name") or acc.get("name", "")
    run.ok("Page sign-in works", name)
    run.facts.append(["Page", name])
    granted = _meta_granted(acc, token)
    if granted is not None:
        _permissions(run, "facebook", granted, "Permissions")
    else:
        run.warn("Permissions", "Couldn't read the granted permissions (no app keys for this account).")
    _page_role(run, acc, page)


def _tiktok(run):
    acc = run.acc
    tok = accounts._tt_tokens({"grant_type": "refresh_token", "refresh_token": acc["refresh_token"]}, accounts._acc_keys(acc, "tiktok"))
    acc.update(access_token=tok["access_token"], refresh_token=tok.get("refresh_token", acc["refresh_token"]),
               expires=time.time() + int(tok.get("expires_in", 7200)) - 120)
    accounts._put(acc)
    run.ok("Sign-in renews", "TikTok renewed the sign-in with your app.")
    if tok.get("scope"):
        _permissions(run, "tiktok", re.split(r"[,\s]+", str(tok["scope"]).strip()), "Permission to post")
    info = accounts._tiktok_creator(acc)
    user = info.get("creator_username") or ""
    run.ok("Creator check", "TikTok answered the creator check.")
    run.facts.append(["Profile", "@" + user if user else info.get("creator_nickname") or acc.get("name", "")])
    opts = info.get("privacy_level_options") or []
    if info.get("max_video_post_duration_sec"):
        run.facts.append(["Longest video", f"{int(info['max_video_post_duration_sec'])} seconds"])
    if opts == ["SELF_ONLY"] or "private until" in str(acc.get("detail", "")):
        run.notes.append(problem("app_unaudited", "tiktok", acc, run.admin))
        run.warn("Who can see posts", "Only you (private): the TikTok app hasn't passed TikTok's review, or the account is private.")
        run.facts.append(["Posts will be", "Private"])
    elif opts:
        run.ok("Who can see posts", "Public posting allowed.")


def _bilibili(run):
    from . import bilipost
    bilipost.test_account(run)


TESTS = {"youtube": _youtube, "instagram": _instagram, "facebook": _facebook, "tiktok": _tiktok, "bilibili": _bilibili}


def run(acc, admin=False) -> dict:
    """Test one account (already looked up for its owner). Never posts anything; never returns a token."""
    platform = acc.get("platform", "")
    out = _Run(acc, admin)
    prob = None
    try:
        TESTS[platform](out)
    except Exception as e:  # noqa: BLE001 - every failure becomes a plain explanation
        prob = explain(platform, e, acc, admin)
        if not out.checks or out.checks[-1]["ok"]:
            out.bad(prob["title"], prob["why"])
    res = {"ok": prob is None, "account": {"id": acc["id"], "name": acc.get("name", ""), "platform": platform,
                                           "label": NAMES.get(platform, ""), "login": "facebook" if accounts.via_facebook(acc) else ""},
           "checks": out.checks, "facts": out.facts, "at": time.time()}
    if prob:
        res["problem"] = prob
    elif out.notes:
        res["notice"] = out.notes[0]
    return res
