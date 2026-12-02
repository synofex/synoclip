"""Permission tests against a throwaway Syno Clips server. Usage: test_permissions.py <base url> <project root> <python exe>"""
import sys

import httpx

BASE, ROOT, PY = sys.argv[1], sys.argv[2], sys.argv[3]
ORIGIN = {"Origin": BASE}
fails = []


def check(name, got, want):
    ok = got == want if not callable(want) else want(got)
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    if not ok:
        fails.append(name)


def client():
    return httpx.Client(base_url=BASE, timeout=30, follow_redirects=False)


def signup(email, extra=None):
    c = client()
    r = __import__("_signup").signup(c, {"email": email, "password": "test-pass-123", "name": "<img src=x onerror=alert(1)>", **(extra or {})}, ORIGIN)
    assert r.status_code == 200, r.text
    return c, r.json()["user"]


anon = client()
a, ua = signup("alice@example.com", {"is_admin": True, "role": "admin"})
b, ub = signup("bob@example.com")

# ---- the first account is the owner chosen at set-up; any other account is a normal user, whatever it sends
check("the owner set up first", ua["role"], "admin")
check("another account is a normal user", (ub["role"], ub["is_admin"]), ("user", False))
check("no AI key: the app still answers, and says so", a.get("/api/status").json()["ai"]["ready"], False)

# ---- the admin area does not exist for them
# ---- there is no admin console: signed out it asks for sign-in, signed in it does not exist
for who, c, want in (("anon", anon, 401), ("owner", a, 404), ("user", b, 404)):
    for path in ("/admin", "/admin/users", "/api/admin/overview", f"/api/admin/users/{ub['id']}"):
        check(f"{who} GET {path} -> {want}", c.get(path).status_code, want)
    check(f"{who} disable -> {want}", c.post(f"/api/admin/users/{ub['id']}/disabled", json={"disabled": True}, headers=ORIGIN).status_code, want)
check("anon /app -> login", anon.get("/app").status_code, 303)
react_login = anon.get("/app/videos")
check("anon React preview -> login", (react_login.status_code, react_login.headers.get("location")),
      (303, "/login?next=/app/videos"))
check("anon opens React login", anon.get("/login").status_code, lambda x: x in (200, 503))
check("anon /api/status -> 401", anon.get("/api/status").status_code, 401)
check("signed-in user opens React preview", a.get("/app").status_code, lambda x: x in (200, 503))
react_signed_in = a.get("/login")
check("signed-in React login -> app", (react_signed_in.status_code, react_signed_in.headers.get("location")),
      (303, "/app"))
check("old /react link goes to the plain address", (a.get("/react/app/videos?x=1").status_code, a.get("/react/app/videos?x=1").headers.get("location")), (308, "/app/videos?x=1"))

# ---- a user cannot give themselves a role
b.put("/api/settings", json={"is_admin": True, "role": "admin"}, headers=ORIGIN)
check("settings cannot change role", b.get("/api/auth/me").json()["user"]["role"], "user")
check("cross-site POST refused", a.post("/api/settings", json={}, headers={"Origin": "https://evil.example"}).status_code, 403)

# ---- one user's data is invisible to another
r = a.post("/api/creators", json={"name": "Alice Secret"}, headers=ORIGIN)
check("alice creates a creator", r.status_code, 200)
cid = r.json()["id"]
check("bob sees no creators", b.get("/api/creators").json(), [])
check("bob cannot edit alice's creator", b.put(f"/api/creators/{cid}", json={"name": "pwned"}, headers=ORIGIN).status_code, 404)
check("bob cannot record alice's creator", b.post(f"/api/creators/{cid}/live", json={}, headers=ORIGIN).status_code, lambda s: s in (403, 404))
check("bob cannot read alice's avatar", b.get(f"/api/creators/{cid}/avatar").status_code, 404)
check("alice's creator unchanged", a.get("/api/creators").json()[0]["name"], "Alice Secret")
check("bob sees no jobs", b.get("/api/jobs").json(), [])
check("bob job lookup with path tricks -> 404", b.get("/api/jobs/..%2F..%2Fx").status_code, 404)
check("bob media guess -> 404", b.get("/media/20260101-000000-abcdef1234/clip01.mp4").status_code, 404)
check("bob overview empty", b.get("/api/overview").json()["creators"], [])
check("bob notifications are his own", b.get("/api/notifications").json()["items"], [])
check("bob's AI usage is his own and empty", b.get("/api/usage").json()["calls_total"], 0)
check("new user gets the tour", b.get("/api/status").json()["tour"], True)
b.put("/api/settings", json={"tour_done": True}, headers=ORIGIN)
check("tour shows once", b.get("/api/status").json()["tour"], False)
check("alice still gets her tour", a.get("/api/status").json()["tour"], True)

# ---- signing in: one sign-in page, no sign-up, no second set-up
check("there is no sign-up route", client().post("/api/auth/signup", json={"email": "eve@example.com", "password": "test-pass-123"}, headers=ORIGIN).status_code, 404)
check("set-up cannot be done again", client().post("/api/auth/setup", json={"email": "eve@example.com", "password": "test-pass-123", "code": "x"}, headers=ORIGIN).status_code, lambda s: s in (400, 403))
check("set-up page sends a set-up server to sign-in", anon.get("/setup").status_code, 303)
check("a wrong password is refused", client().post("/api/auth/login", json={"email": "alice@example.com", "password": "not-the-password"}, headers=ORIGIN).status_code, 400)
c2 = client()
check("the owner signs in on another device", c2.post("/api/auth/login", json={"email": "alice@example.com", "password": "test-pass-123"}, headers=ORIGIN).status_code, 200)
check("...and reaches the app", c2.get("/api/status").status_code, 200)
c2.post("/api/auth/logout", headers=ORIGIN)
check("signing out ends that device's session", c2.get("/api/status").status_code, 401)
check("...the first device stays signed in", a.get("/api/status").status_code, 200)

print("\n%d failed" % len(fails) if fails else "\nALL PASSED")
sys.exit(1 if fails else 0)
