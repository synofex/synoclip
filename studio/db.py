"""The database: accounts, sign-in sessions, notifications and the record of AI use.

PostgreSQL on a server (DATABASE_URL=postgresql+psycopg://...). With no DATABASE_URL it uses a SQLite file,
which is fine for one machine."""
import time

import sqlalchemy as sa

from . import config

_SQLITE = config.DATABASE_URL.startswith("sqlite")
engine = sa.create_engine(config.DATABASE_URL, pool_pre_ping=not _SQLITE, future=True, pool_size=20, max_overflow=40,
                          **({"connect_args": {"timeout": 30}} if _SQLITE else {}))

if _SQLITE:
    @sa.event.listens_for(engine, "connect")
    def _fast_sqlite(conn, _record):
        # WAL: people reading are never held up by someone writing. NORMAL: safe against crashes of the app,
        # without waiting for the disk on every single write.
        cur = conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.close()
meta = sa.MetaData()

users = sa.Table(
    "users", meta,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("email", sa.String(254), nullable=False, unique=True),          # always lower case
    sa.Column("name", sa.String(120), nullable=False, server_default=""),
    sa.Column("password_hash", sa.String(300)),                               # empty for Google-only accounts
    sa.Column("google_sub", sa.String(64), unique=True),
    sa.Column("is_admin", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("disabled", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("last_seen", sa.Float),
)
sessions = sa.Table(
    "sessions", meta,
    sa.Column("token_hash", sa.String(64), primary_key=True),                 # sha256 of the cookie; the cookie itself is never stored
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("expires_at", sa.Float, nullable=False),
    sa.Column("ip", sa.String(64)),
    sa.Column("agent", sa.String(300)),
)
usage = sa.Table(                                                             # one row per AI call
    "usage", meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    sa.Column("t", sa.Float, nullable=False),
    sa.Column("tokens_in", sa.Integer, nullable=False, server_default="0"),   # text sent to the AI
    sa.Column("tokens_out", sa.Integer, nullable=False, server_default="0"),  # text it wrote back
    sa.Column("purpose", sa.String(60), nullable=False),
    sa.Column("creator", sa.String(80)),
    sa.Column("place", sa.String(200)),
    # Added later (_add_columns puts them into an older database). Empty on rows written before they existed.
    sa.Column("job_id", sa.String(80)),                                       # the video or editor project it was for
    sa.Column("model", sa.String(120)),                                       # the model that answered
    sa.Column("provider", sa.String(30)),                                     # the AI service
    sa.Column("own", sa.Boolean),                                             # on the account's own key: costs the business nothing
    sa.Column("cost_usd", sa.Float),                                          # what the AI service charges, at the price list then
    sa.Index("usage_user_t", "user_id", "t"),
)
_USAGE_JOB = sa.Index("usage_job", usage.c.job_id)
media_usage = sa.Table(                                                       # paid services other than the AI: one row per use
    "media_usage", meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    sa.Column("t", sa.Float, nullable=False, index=True),
    sa.Column("job_id", sa.String(80), index=True),                           # the video or editor project it was for
    sa.Column("kind", sa.String(10), nullable=False),                         # dub (ElevenLabs) | tts (fast dub voice) | stt (cloud speech)
    sa.Column("provider", sa.String(30), nullable=False, server_default=""),
    sa.Column("model", sa.String(120), nullable=False, server_default=""),
    sa.Column("own", sa.Boolean, nullable=False, server_default=sa.false()),  # the account's own key: costs the business nothing
    sa.Column("units", sa.Float, nullable=False, server_default="0"),         # minutes (dub), characters (tts) or seconds (stt)
    sa.Column("credits", sa.Float, nullable=False, server_default="0"),       # ElevenLabs credits, worked out from the minutes
    sa.Column("cost_usd", sa.Float, nullable=False, server_default="0"),      # an estimate, at the prices in credits.json
    sa.Column("note", sa.String(200), nullable=False, server_default=""),     # e.g. the language
    sa.Column("place", sa.String(200), nullable=False, server_default=""),    # the video's title
)
caption_fixes = sa.Table(                                                     # caption fixes already paid for, used again
    "caption_fixes", meta,
    sa.Column("key", sa.String(64), primary_key=True),                        # sha256 of the video, spelling style, title and words
    sa.Column("scope", sa.String(32), nullable=False, index=True),            # the video, spelling style and title alone
    sa.Column("t", sa.Float, nullable=False, index=True),
    sa.Column("data", sa.Text, nullable=False),                               # [[start, word heard, caption word], ...]
)


email_ok = sa.Table(                                                          # addresses proven to belong to the account
    "email_ok", meta,
    sa.Column("user_id", sa.String(40), primary_key=True),                    # "_existing" marks that older accounts were counted
    sa.Column("verified_at", sa.Float, nullable=False),
)


clip_votes = sa.Table(                                                        # thumbs up / down on clips (studio/votes.py)
    "clip_votes", meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("user_id", sa.String(40), nullable=False, index=True),   # no link to users: the single-user mode has no row there
    sa.Column("job_id", sa.String(80), nullable=False),
    sa.Column("clip_id", sa.String(60), nullable=False),
    sa.Column("vote", sa.SmallInteger, nullable=False),                       # 1 like, -1 dislike
    sa.Column("reasons", sa.String(300), nullable=False, server_default=""),  # dislike only: keys of votes.REASONS
    sa.Column("note", sa.Text, nullable=False, server_default=""),
    sa.Column("creator", sa.String(80), nullable=False, server_default=""),   # the studio the clip belongs to
    sa.Column("score", sa.Integer),                                           # the clip's viral score when voted on
    sa.Column("title", sa.String(200), nullable=False, server_default=""),
    sa.Column("t", sa.Float, nullable=False, index=True),
    sa.UniqueConstraint("user_id", "job_id", "clip_id", name="uq_clip_vote"),
)
notices = sa.Table(                                                           # the bell: things worth telling someone about
    "notices", meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    sa.Column("t", sa.Float, nullable=False),
    sa.Column("kind", sa.String(20), nullable=False),                         # live | clips | post | account | feedback
    sa.Column("title", sa.String(160), nullable=False),
    sa.Column("body", sa.String(400), nullable=False, server_default=""),
    sa.Column("link", sa.String(200), nullable=False, server_default=""),
    sa.Column("ref", sa.String(80)),                                          # set when it must only be sent once
    sa.Column("read_at", sa.Float),
    sa.Index("notices_user_t", "user_id", "t"),
)


admin_log = sa.Table(                                                         # what admins did, never edited
    "admin_log", meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("t", sa.Float, nullable=False, index=True),
    sa.Column("admin_id", sa.String(40), nullable=False),
    sa.Column("action", sa.String(30), nullable=False),                       # disable | enable | delete | role:admin | role:user
    sa.Column("target_id", sa.String(40)),
    sa.Column("detail", sa.String(300), nullable=False, server_default=""),
)


# ---------------------------------------------------------------- work handed to separate worker processes (studio/workq.py)
# Only used with SYNOFEX_WORKERS=external. With the default (inline) these tables stay empty.
work_queue = sa.Table(                                                        # heavy work waiting for a worker, or being done by one
    "work_queue", meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("lane", sa.String(10), nullable=False),                         # video (whole videos, fair turns) | quick (one clip, a reel, editor work)
    sa.Column("kind", sa.String(10), nullable=False),                         # job | clip | reel | task
    sa.Column("ref", sa.String(80), nullable=False),                          # the video id, or the task's name
    sa.Column("key", sa.String(160), nullable=False, index=True),             # the same piece of work is never waiting twice
    sa.Column("user_id", sa.String(40), nullable=False, server_default=""),
    sa.Column("prio", sa.Integer, nullable=False, server_default="0"),         # 2 admin, 1 paying plan, 0 free: higher first
    sa.Column("dir", sa.String(600), nullable=False, server_default=""),       # the folder the work belongs to
    sa.Column("args", sa.Text, nullable=False, server_default="{}"),
    sa.Column("state", sa.String(10), nullable=False),                        # queued | running | done | error | cancelled
    sa.Column("created", sa.Float, nullable=False),
    sa.Column("started", sa.Float),
    sa.Column("finished", sa.Float),
    sa.Column("worker", sa.String(80)),
    sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),     # times a worker stopped half way through it
    sa.Column("note", sa.String(300), nullable=False, server_default=""),
    sa.Index("work_queue_state_lane", "state", "lane"),
)
work_workers = sa.Table(                                                      # each worker process, and when it last said "still here"
    "work_workers", meta,
    sa.Column("id", sa.String(80), primary_key=True),
    sa.Column("host", sa.String(120), nullable=False, server_default=""),
    sa.Column("pid", sa.Integer, nullable=False, server_default="0"),
    sa.Column("started", sa.Float, nullable=False),
    sa.Column("beat", sa.Float, nullable=False),
    sa.Column("running", sa.Integer, nullable=False, server_default="0"),
    sa.Column("held", sa.Boolean, nullable=False, server_default=sa.false()),  # videos wait because the machine is near full
    sa.Column("stopping", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("current", sa.String(300), nullable=False, server_default=""),
)
work_signals = sa.Table(                                                      # worker -> website: "this changed", "this happened"
    "work_signals", meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("t", sa.Float, nullable=False, index=True),
    sa.Column("kind", sa.String(10), nullable=False),                         # job | bump | event | lost
    sa.Column("user_id", sa.String(40), nullable=False, server_default=""),
    sa.Column("ref", sa.String(80), nullable=False, server_default=""),
    sa.Column("dir", sa.String(600), nullable=False, server_default=""),
    sa.Column("data", sa.Text, nullable=False, server_default="{}"),
    sa.Column("handled_at", sa.Float),                                        # events only: told to the website's listeners
)


def init():
    meta.create_all(engine)
    _add_columns(usage, ("job_id", "model", "provider", "own", "cost_usd"), (_USAGE_JOB,))


def _add_columns(table, names, indexes=()):
    """Columns added to a table after it was first made: an older database gets them here (empty on old rows). Only
    plain nullable columns are added this way, which SQLite and PostgreSQL both allow without rewriting the table.
    Two processes starting at once may both try: the second one's "already there" is ignored."""
    have = {c["name"] for c in sa.inspect(engine).get_columns(table.name)}
    q = engine.dialect.identifier_preparer.quote
    for name in names:
        if name in have:
            continue
        ddl = f"ALTER TABLE {q(table.name)} ADD COLUMN {q(name)} {table.c[name].type.compile(engine.dialect)}"
        try:
            with engine.begin() as c:
                c.exec_driver_sql(ddl)
        except sa.exc.DBAPIError as e:
            if "duplicate" not in str(e).lower() and "already exists" not in str(e).lower():
                raise
    for ix in indexes:
        try:
            ix.create(engine, checkfirst=True)
        except sa.exc.DBAPIError:
            pass                                    # made at the same moment by another process


def now() -> float:
    return time.time()


# ---------------------------------------------------------------- integrations (studio/integrations.py)
api_keys = sa.Table(                                                          # keys that let a script act as one user
    "api_keys", meta,
    sa.Column("id", sa.String(24), primary_key=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("name", sa.String(80), nullable=False, server_default=""),
    sa.Column("key_hash", sa.String(64), nullable=False, unique=True),        # sha256 of the key; the key itself is never stored
    sa.Column("hint", sa.String(8), nullable=False, server_default=""),       # its last four characters, to tell keys apart
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("last_used", sa.Float),
    sa.Column("revoked_at", sa.Float),
)
webhooks = sa.Table(                                                          # addresses told when something happens
    "webhooks", meta,
    sa.Column("id", sa.String(24), primary_key=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("url", sa.String(500), nullable=False),
    sa.Column("secret", sa.String(80), nullable=False),                       # signs each message; shown once, when made
    sa.Column("events", sa.String(300), nullable=False, server_default=""),   # comma separated; empty means every event
    sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column("created_at", sa.Float, nullable=False),
)
webhook_log = sa.Table(                                                       # the last few deliveries of each webhook
    "webhook_log", meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("hook_id", sa.String(24), nullable=False, index=True),
    sa.Column("user_id", sa.String(40), nullable=False),
    sa.Column("t", sa.Float, nullable=False),
    sa.Column("event", sa.String(30), nullable=False),
    sa.Column("ok", sa.Boolean, nullable=False),
    sa.Column("code", sa.Integer),                                            # the answer's HTTP status, if there was one
    sa.Column("tries", sa.Integer, nullable=False, server_default="1"),
    sa.Column("note", sa.String(200), nullable=False, server_default=""),
)


# ---------------------------------------------------------------- AI assistants (studio/oauth.py, studio/assistants.py)
oauth_clients = sa.Table(                                                     # apps that registered themselves (ChatGPT, Claude...)
    "oauth_clients", meta,
    sa.Column("id", sa.String(64), primary_key=True),                         # the client_id the app sends
    sa.Column("name", sa.String(80), nullable=False, server_default=""),      # the name the app gave itself
    sa.Column("redirect_uris", sa.Text, nullable=False, server_default="[]"),  # JSON list, matched exactly
    sa.Column("secret_hash", sa.String(64)),                                  # sha256 of its secret; none for public apps
    sa.Column("auth_method", sa.String(30), nullable=False, server_default="none"),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("ip", sa.String(64), nullable=False, server_default=""),
)
oauth_codes = sa.Table(                                                       # one-time codes, a few minutes each
    "oauth_codes", meta,
    sa.Column("code_hash", sa.String(64), primary_key=True),
    sa.Column("client_id", sa.String(64), nullable=False),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("redirect_uri", sa.String(500), nullable=False),
    sa.Column("challenge", sa.String(128), nullable=False),                   # PKCE S256
    sa.Column("scope", sa.String(200), nullable=False, server_default=""),
    sa.Column("resource", sa.String(300), nullable=False, server_default=""),
    sa.Column("expires_at", sa.Float, nullable=False),
    sa.Column("used_at", sa.Float),
    sa.Column("grant_id", sa.String(24)),                                     # the connection made with it (revoked if the code comes back)
)
oauth_grants = sa.Table(                                                      # a connected app: one per "Allow"
    "oauth_grants", meta,
    sa.Column("id", sa.String(24), primary_key=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("client_id", sa.String(64), nullable=False),
    sa.Column("client_name", sa.String(80), nullable=False, server_default=""),
    sa.Column("scope", sa.String(200), nullable=False, server_default=""),
    sa.Column("resource", sa.String(300), nullable=False, server_default=""),
    sa.Column("access_hash", sa.String(64), index=True),                      # sha256 of the current access token
    sa.Column("access_expires", sa.Float),
    sa.Column("refresh_hash", sa.String(64), index=True),                     # sha256 of the current refresh token
    sa.Column("refresh_old", sa.String(64), index=True),                      # the one before: shown again means stolen
    sa.Column("refresh_expires", sa.Float),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("last_used", sa.Float),
    sa.Column("revoked_at", sa.Float),
)
mcp_log = sa.Table(                                                           # recent assistant activity, per account
    "mcp_log", meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("user_id", sa.String(40), nullable=False, index=True),
    sa.Column("t", sa.Float, nullable=False),
    sa.Column("tool", sa.String(60), nullable=False),
    sa.Column("ok", sa.Boolean, nullable=False),
    sa.Column("client", sa.String(80), nullable=False, server_default=""),    # the app or key name, never a token
    sa.Column("note", sa.String(200), nullable=False, server_default=""),
)


# ---------------------------------------------------------------- credits (not used: kept so older databases still open)
credit_balances = sa.Table(                                                   # what each account has left
    "credit_balances", meta,
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("balance_milli", sa.BigInteger, nullable=False, server_default="0"),   # thousandths of a credit; may go below 0
    sa.Column("updated_at", sa.Float, nullable=False),
)
credit_ledger = sa.Table(                                                     # every charge and top-up, never edited
    "credit_ledger", meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    sa.Column("t", sa.Float, nullable=False, index=True),
    sa.Column("kind", sa.String(16), nullable=False),                         # charge | grant | deduct | signup_bonus | refund
    sa.Column("milli", sa.BigInteger, nullable=False),                        # thousandths of a credit: + added, - taken
    sa.Column("balance_after", sa.BigInteger, nullable=False),
    sa.Column("purpose", sa.String(60), nullable=False, server_default=""),
    sa.Column("job_id", sa.String(60)),
    sa.Column("title", sa.String(200), nullable=False, server_default=""),
    sa.Column("provider", sa.String(30), nullable=False, server_default=""),
    sa.Column("model", sa.String(120), nullable=False, server_default=""),
    sa.Column("tokens_in", sa.Integer, nullable=False, server_default="0"),
    sa.Column("tokens_out", sa.Integer, nullable=False, server_default="0"),
    sa.Column("cost_usd", sa.Float, nullable=False, server_default="0"),      # what the AI service charges for it
    sa.Column("admin_id", sa.String(40)),                                     # who added or took credits by hand
    sa.Column("note", sa.String(300), nullable=False, server_default=""),     # the owner's reason, or minutes of audio
    sa.Index("credit_ledger_user_t", "user_id", "t"),
)
credit_holds = sa.Table(                                                      # money taken up front for one piece of work (a dub)
    "credit_holds", meta,
    sa.Column("id", sa.String(80), primary_key=True),                         # e.g. dub:<project>:<language>:<random>
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("charged_milli", sa.BigInteger, nullable=False),                # what was taken
    sa.Column("refunded_milli", sa.BigInteger, nullable=False, server_default="0"),  # given back so far: never more than taken
    sa.Column("t", sa.Float, nullable=False),
)
once_keys = sa.Table(                                                         # money steps already done, so a retry never repeats them
    "once_keys", meta,
    sa.Column("key", sa.String(160), primary_key=True),                       # e.g. stripe:<payment id>:affiliate, outbox:<id>
    sa.Column("t", sa.Float, nullable=False),
)


# ---------------------------------------------------------------- plans (not used: kept so older databases still open)
user_plans = sa.Table(                                                        # the plan each account is on
    "user_plans", meta,
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("plan_id", sa.String(40), nullable=False, index=True),
    sa.Column("started_at", sa.Float),
    sa.Column("renews_at", sa.Float),                                         # when a monthly plan adds its credits again
)
plan_requests = sa.Table(                                                     # "please put me on this plan", for the owner to answer
    "plan_requests", meta,
    sa.Column("id", sa.String(16), primary_key=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("plan_id", sa.String(40), nullable=False),
    sa.Column("t", sa.Float, nullable=False),
    sa.Column("status", sa.String(10), nullable=False),                       # pending | approved | declined
    sa.Column("note", sa.String(200), nullable=False, server_default=""),
    sa.Column("decided_by", sa.String(40)),
    sa.Column("decided_at", sa.Float),
)


# ---------------------------------------------------------------- the affiliate program (studio/affiliate.py)
affiliates = sa.Table(                                                        # each account's own link, made when first needed
    "affiliates", meta,
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("code", sa.String(24), nullable=False, unique=True),
    sa.Column("clicks", sa.Integer, nullable=False, server_default="0"),       # people who opened the link, once a day each
    sa.Column("method", sa.String(30), nullable=False, server_default=""),    # how they want to be paid
    sa.Column("details", sa.String(200), nullable=False, server_default=""),  # where to send it: only admins see this
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("code_changed_at", sa.Float),
)
referrals = sa.Table(                                                         # who signed up through whose link
    "referrals", meta,
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),   # the new account
    sa.Column("affiliate_id", sa.String(40), nullable=False, index=True),
    sa.Column("t", sa.Float, nullable=False),
    sa.Column("status", sa.String(10), nullable=False),                       # joined | active | held | removed
    sa.Column("active_at", sa.Float),
)
affiliate_earnings = sa.Table(                                                # commission, one row per payment by a referral
    "affiliate_earnings", meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),  # the affiliate
    sa.Column("referred_id", sa.String(40)),
    sa.Column("t", sa.Float, nullable=False),
    sa.Column("amount_usd", sa.Float, nullable=False),
    sa.Column("paid_usd", sa.Float, nullable=False, server_default="0"),       # what the referral paid
    sa.Column("pct", sa.Float, nullable=False, server_default="0"),
    sa.Column("status", sa.String(10), nullable=False),                       # earned | requested | paid | void
    sa.Column("what", sa.String(120), nullable=False, server_default=""),
    sa.Column("payout_id", sa.String(20), index=True),
    sa.Column("admin_id", sa.String(40)),
    sa.Column("note", sa.String(200), nullable=False, server_default=""),
)
affiliate_payouts = sa.Table(                                                 # "please pay me", answered by the owner
    "affiliate_payouts", meta,
    sa.Column("id", sa.String(20), primary_key=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("t", sa.Float, nullable=False),
    sa.Column("amount_usd", sa.Float, nullable=False),
    sa.Column("status", sa.String(10), nullable=False),                       # requested | paid | declined
    sa.Column("method", sa.String(30), nullable=False, server_default=""),
    sa.Column("details", sa.String(200), nullable=False, server_default=""),
    sa.Column("decided_at", sa.Float),
    sa.Column("admin_id", sa.String(40)),
    sa.Column("note", sa.String(200), nullable=False, server_default=""),
)
# ---------------------------------------------------------------- payments through Stripe (studio/billing.py)
subscriptions = sa.Table(                                                     # each account's Stripe customer and subscription
    "subscriptions", meta,
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("customer", sa.String(80), nullable=False, server_default=""),
    sa.Column("subscription", sa.String(80), nullable=False, server_default="", index=True),
    sa.Column("plan_id", sa.String(40), nullable=False, server_default=""),
    sa.Column("status", sa.String(24), nullable=False, server_default=""),    # active | past_due | canceled | unpaid | paid_once
    sa.Column("cancel_at_period_end", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("period_end", sa.Float),
    sa.Column("updated_at", sa.Float, nullable=False),
)
payments = sa.Table(                                                          # money received, one row per Stripe payment
    "payments", meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="SET NULL")),
    sa.Column("t", sa.Float, nullable=False, index=True),
    sa.Column("amount_usd", sa.Float, nullable=False),
    sa.Column("plan_id", sa.String(40), nullable=False, server_default=""),
    sa.Column("kind", sa.String(20), nullable=False, server_default=""),      # first payment | renewal
    sa.Column("stripe_id", sa.String(80), unique=True),                       # the same payment is never recorded twice
    sa.Column("note", sa.String(200), nullable=False, server_default=""),
)
stripe_events = sa.Table(                                                     # Stripe messages already handled
    "stripe_events", meta,
    sa.Column("id", sa.String(80), primary_key=True),
    sa.Column("t", sa.Float, nullable=False),
    sa.Column("kind", sa.String(60), nullable=False, server_default=""),
)
# ---------------------------------------------------------------- signing in safely (studio/security.py)
totp = sa.Table(                                                              # the authenticator app's secret, scrambled
    "totp", meta,
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("secret", sa.String(200), nullable=False),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("enabled_at", sa.Float),                                        # empty until the first code proves it works
    sa.Column("last_step", sa.BigInteger, nullable=False, server_default="0"),  # a code is never accepted twice
)
recovery_codes = sa.Table(                                                    # one-time backup codes, only their keyed hash
    "recovery_codes", meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("code_hash", sa.String(64), nullable=False),
    sa.Column("used_at", sa.Float),
)
login_tickets = sa.Table(                                                     # between the password and the second step
    "login_tickets", meta,
    sa.Column("ticket_hash", sa.String(64), primary_key=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    sa.Column("need", sa.String(10), nullable=False),                         # app | email
    sa.Column("method", sa.String(20), nullable=False, server_default=""),
    sa.Column("code_hash", sa.String(64)),
    sa.Column("tries", sa.Integer, nullable=False, server_default="0"),
    sa.Column("ip", sa.String(64), nullable=False, server_default=""),
    sa.Column("agent", sa.String(300), nullable=False, server_default=""),
    sa.Column("expires_at", sa.Float, nullable=False),
)
login_events = sa.Table(                                                      # every sign-in, kept for 180 days
    "login_events", meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("t", sa.Float, nullable=False, index=True),
    sa.Column("ip", sa.String(64), nullable=False, server_default=""),
    sa.Column("agent", sa.String(300), nullable=False, server_default=""),
    sa.Column("device", sa.String(60), nullable=False, server_default=""),
    sa.Column("method", sa.String(40), nullable=False, server_default=""),
    sa.Column("result", sa.String(20), nullable=False, server_default="ok"),   # ok | wrong password | wrong code
    sa.Column("new_device", sa.Boolean, nullable=False, server_default=sa.false()),
)
