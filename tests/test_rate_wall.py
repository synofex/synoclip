"""The rate wall in front of every request (studio/server.py _rate_wall): one person may make so many requests a
minute in all and so many changes; signed-out visitors are counted by address; admins get more; files a page loads
and upload pieces are not counted. A limit hit answers 429 with Retry-After, and the wall never blocks a normal page."""
import os
import sys
import tempfile

os.environ["SYNOFEX_DATA"] = tempfile.mkdtemp(prefix="pc-wall-")
os.environ.update(DATABASE_URL="",                   SYNOFEX_PUBLIC_URL="http://127.0.0.1:8765")
sys.path.insert(0, ".")
fails = []


def check(n, got, want=True):
    ok = got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}"))
    ok or fails.append(n)


from fastapi.testclient import TestClient  # noqa: E402

from studio import db, ratelimit, server  # noqa: E402

db.init()
BASE, O = "http://127.0.0.1:8765", {"Origin": "http://127.0.0.1:8765"}
server.WALL_ALL, server.WALL_CHANGES, server.WALL_ANON = 20, 5, 10        # small, so the test is quick

anon = TestClient(server.app, base_url=BASE, follow_redirects=False)
codes = [anon.get("/setup").status_code for _ in range(12)]
check("a signed-out visitor: pages answer until the address's limit, then 429", (codes[:10] == [200] * 10, codes[-1]), (True, 429))
r = anon.get("/setup")
check("...with a Retry-After to say when to come back", (r.status_code, bool(r.headers.get("retry-after"))), (429, True))
check("...the files a page loads are not counted", anon.get("/brand/favicon.svg").status_code, 200)
ratelimit.reset()

__import__("_signup").owner(TestClient(server.app, base_url=BASE), O)   # the owner (an admin, never held back) set up first
ratelimit.reset()
me = TestClient(server.app, base_url=BASE, follow_redirects=False)
r = __import__("_signup").signup(me, {"email": "wall@example.com", "password": "test-pass-123", "name": "Wall"}, O)
check("signing up is fine", r.status_code, 200)
ratelimit.reset()
codes = [me.get("/api/auth/me").status_code for _ in range(22)]
check("a signed-in person: requests answer until their limit, then 429", (codes[:19] == [200] * 19, codes[-1]), (True, 429))
ratelimit.reset()
codes = [me.put("/api/settings", json={}, headers=O).status_code for _ in range(7)]
check("changes have their own, smaller limit", codes[-1], 429)
ratelimit.reset()
other = TestClient(server.app, base_url=BASE, follow_redirects=False)
__import__("_signup").signup(other, {"email": "wall2@example.com", "password": "test-pass-123", "name": "Two"}, O)
ratelimit.reset()
for _ in range(25):
    me.get("/api/auth/me")
check("one person hitting the wall never slows down anyone else", other.get("/api/auth/me").status_code, 200)
ratelimit.reset()
server.RATE_SCALE = 0
check("SYNOFEX_RATE_SCALE=0 switches the wall off", all(me.get("/api/auth/me").status_code == 200 for _ in range(30)), True)
print("ALL PASSED" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
