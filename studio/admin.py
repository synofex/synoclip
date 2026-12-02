"""The record of settings changes, and the owner's account by hand on the server.

Who is an admin is the `is_admin` value on their row in the users table and nothing else. The owner made on the Set up
page is the admin. From the server's command line:

    python -m studio.admin list
    python -m studio.admin grant someone@example.com
    python -m studio.admin revoke someone@example.com
    python -m studio.admin delete someone@example.com

Every change to the settings of this computer (Settings, Proxies, Dubbing, Sounds, Highlights) is written to the
admin_log table. It never holds a key or a password."""
import os
import sys
import time

import sqlalchemy as sa

from . import db


class Refused(ValueError):
    """Something that is not allowed. `status` is the HTTP status to answer with."""
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


def _day(t):
    return time.strftime("%Y-%m-%d", time.localtime(t))


def _midnight(now=None) -> float:
    return time.mktime(time.localtime(now or time.time())[:3] + (0, 0, 0, 0, 0, -1))


def _log(c, admin_id: str, action: str, target_id: str = None, detail: str = ""):
    c.execute(db.admin_log.insert().values(t=time.time(), admin_id=admin_id, action=action[:30], target_id=target_id,
                                           detail=detail[:300]))


def _people() -> dict:
    """user id -> (email, name)."""
    with db.engine.connect() as c:
        return {r[0]: (r[1], r[2]) for r in c.execute(sa.select(db.users.c.id, db.users.c.email, db.users.c.name))}


def _ram_total_gb() -> float:
    try:
        if os.name == "nt":
            import ctypes

            class M(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong)] + [
                    (n, ctypes.c_ulonglong) for n in ("total", "avail", "tpf", "apf", "tv", "av", "aev")]
            m = M()
            m.dwLength = ctypes.sizeof(M)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return m.total / 1e9
        with open("/proc/meminfo", encoding="ascii") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) / 1e6
    except Exception:  # noqa: BLE001
        pass
    return 0.0


# ---------------------------------------------------------------- the record of changes
ACTIONS = {"delete": "Deleted an account", "role:admin": "Made an admin", "role:user": "Removed the admin role",
           "highlights:settings": "Changed the stream highlights", "youtube:settings": "Changed how the server reaches YouTube",
           "ai:settings": "Changed the AI engine", "stt:settings": "Changed speech to text",
           "editor:settings": "Changed the video editor and dubbing settings"}


def audit(limit=200) -> dict:
    people = _people()
    try:
        limit = max(1, min(200, int(limit)))
    except (TypeError, ValueError):
        limit = 200
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.admin_log).order_by(db.admin_log.c.t.desc(), db.admin_log.c.id.desc())
                         .limit(limit)).all()
    return {"items": [{"t": r._mapping["t"], "admin": people.get(r.admin_id, ("", ""))[0], "action": r.action,
                       "what": ACTIONS.get(r.action, r.action), "target": people.get(r.target_id, ("", ""))[0],
                       "detail": r.detail} for r in rows]}


# ---------------------------------------------------------------- by hand, on the server
def set_admin(email: str, on: bool) -> bool:
    email = email.strip().lower()
    with db.engine.begin() as c:
        r = c.execute(sa.select(db.users).where(db.users.c.email == email)).first()
        if not r:
            return False
        c.execute(db.users.update().where(db.users.c.id == r.id).values(is_admin=on))
        if not on:
            c.execute(db.sessions.delete().where(db.sessions.c.user_id == r.id))
        _log(c, r.id, "role:admin" if on else "role:user", r.id, "set from the server command line")
    return True


def _cli(argv):
    db.init()
    if argv[:1] == ["list"]:
        with db.engine.connect() as c:
            for r in c.execute(sa.select(db.users).order_by(db.users.c.created_at)):
                print(f"{'admin' if r.is_admin else 'user ':5}  {'disabled' if r.disabled else '        '}  {r.email}")
        return 0
    if len(argv) == 2 and argv[0] in ("grant", "revoke"):
        if not set_admin(argv[1], argv[0] == "grant"):
            print(f"No account with the email {argv[1]}.")
            return 1
        print(f"{argv[1]} is now {'an admin' if argv[0] == 'grant' else 'a normal user'}.")
        return 0
    if len(argv) == 2 and argv[0] == "delete":
        from studio import account
        email = argv[1].strip().lower()
        with db.engine.connect() as c:
            r = c.execute(sa.select(db.users).where(db.users.c.email == email)).first()
        if not r:
            print(f"No account with the email {email}.")
            return 1
        if r.is_admin:
            print("That account is an admin. Revoke the admin role first.")
            return 1
        if input(f"Type the email again to delete {email} and everything in it for good: ").strip().lower() != email:
            print("Not deleted.")
            return 1
        account.delete_account(r.id)
        with db.engine.begin() as c:
            _log(c, r.id, "delete", r.id, "account deleted from the server command line")
        print(f"{email} deleted.")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
