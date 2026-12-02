"""For tests only: make an account and sign it in.

Syno Clips has no sign-up page (one owner, set up on first start). The first account a test asks for becomes that
owner, through the same set-up the Set up page uses. The code still keeps every account's things apart, and many
tests check that with two or three accounts, so any further account is made directly in the database. Each is then
signed in through the normal Sign in route; the answer is the sign-in's answer: {"user": {...}}."""
import sys
from pathlib import Path

ROOT = str(Path(__file__).resolve().parent.parent)
if ROOT not in sys.path:            # tests started as their own process from tests/ still find the studio package
    sys.path.insert(0, ROOT)


def signup(client, body: dict, headers=None):
    from studio import auth   # imported here: the test sets up its data folder before studio is first imported
    email, password = str(body["email"]), str(body["password"])
    name = str(body.get("name") or "")
    try:
        if auth.needs_setup():
            user = auth.setup_owner(email, password, name)
        else:
            user, _first = auth.signup(email, password, name)
        auth.mark_verified(user.id)
    except auth.AuthError:
        pass                    # already made: just sign in
    return client.post("/api/auth/login", json={"email": email, "password": password}, headers=headers or {})


def owner(client, headers=None):
    """Set up the one owner (if not done yet) and sign this client in as them. For tests written for the time when
    Syno Clips had no sign-in at all."""
    r = signup(client, {"email": "owner@example.com", "password": "test-pass-123", "name": "Owner"}, headers)
    assert r.status_code == 200, r.text
    return r.json()["user"]
