# Anki web reviewer: syncs with a self-hosted Anki sync server like any other device.
# License: GNU AGPL v3 or later (it uses Anki's own library and reviewer files).
from __future__ import annotations

import base64
import gzip
import hashlib
import html
import json
import logging
import mimetypes
import os
import re
import secrets
import shutil
import signal
import sqlite3
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote, unquote

from anki import scheduler_pb2, sync_pb2
from anki._backend import RustBackend
from anki.collection import Collection
from anki.errors import AnkiException, CustomStudyError, FilteredDeckError, NetworkError, SyncError, SyncErrorKind
from anki.sound import SoundOrVideoTag
from flask import Flask, abort, jsonify, make_response, request, send_file, send_from_directory

HERE = Path(__file__).parent
SYNC_URL = os.environ.get("SYNC_URL", "http://anki:8080/").rstrip("/") + "/"
PUBLIC_URL = os.environ.get("PUBLIC_URL", "http://localhost:8090").rstrip("/")
DATA = Path(os.environ.get("DATA_DIR", "/data"))
# The sync server's data folder, mounted read-only. Only media files are read from it.
MEDIA_ROOT = Path(os.environ.get("MEDIA_ROOT", "/anki-data"))
ANKI_WEB = Path(os.environ.get("ANKI_WEB", HERE / "anki-web"))
IP_HEADER = os.environ.get("IP_HEADER", "")
SOURCE_URL = os.environ.get("SOURCE_URL", "")
SESSION_DAYS = 30
SYNC_AFTER_IDLE = int(os.environ.get("SYNC_AFTER_IDLE", "20"))
SYNC_AFTER_ANSWERS = 20
OFFLINE_CARDS = 300  # per deck
CLOSE_AFTER_IDLE = 600
SECURE = PUBLIC_URL.startswith("https://")
COOKIE = "__Host-review" if SECURE else "review"

log = logging.getLogger("review")
Changes = sync_pb2.SyncCollectionResponse
EMPTY = "There are no cards on the sync server for you yet. Sync from the Anki app first, then come back."


class Problem(Exception):
    def __init__(self, status: int, message: str, code: str = "") -> None:
        self.status, self.message, self.code = status, message, code


# Sessions
# ---------------------------------------------------------------------------


class Sessions:
    def __init__(self, path: Path) -> None:
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, media TEXT UNIQUE,"
            " user TEXT NOT NULL, hkey TEXT NOT NULL, expires INTEGER NOT NULL)"
        )
        os.chmod(path, 0o600)

    @staticmethod
    def _hash(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def add(self, user: str, hkey: str) -> str:
        token = secrets.token_urlsafe(32)
        with self.lock:
            self.db.execute("DELETE FROM sessions WHERE expires < ?", (int(time.time()),))
            self.db.execute(
                "INSERT INTO sessions VALUES (?, ?, ?, ?, ?)",
                (self._hash(token), secrets.token_urlsafe(24), user, hkey, int(time.time()) + SESSION_DAYS * 86400),
            )
        return token

    def _one(self, column: str, value: str):
        with self.lock:
            return self.db.execute(
                f"SELECT user, hkey, media, token FROM sessions WHERE {column} = ? AND expires > ?",
                (value, int(time.time())),
            ).fetchone()

    def by_token(self, token: str):
        return self._one("token", self._hash(token))

    def by_media(self, media: str):
        return self._one("media", media)

    def count(self, user: str) -> int:
        with self.lock:
            return self.db.execute(
                "SELECT count(*) FROM sessions WHERE user = ? AND expires > ?", (user, int(time.time()))
            ).fetchone()[0]

    def drop(self, column: str, value: str) -> None:
        with self.lock:
            self.db.execute(f"DELETE FROM sessions WHERE {column} = ?", (value,))


class LoginLimit:
    """Slows password guessing: 5 misses per address and name, 20 per address, in 15 minutes."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.misses: dict[object, list[float]] = {}

    def _recent(self, key: object) -> int:
        now = time.time()
        kept = [t for t in self.misses.get(key, []) if now - t < 900]
        if kept:
            self.misses[key] = kept
        else:
            self.misses.pop(key, None)
        return len(kept)

    def blocked(self, ip: str, user: str) -> bool:
        with self.lock:
            return self._recent((ip, user)) >= 5 or self._recent(ip) >= 20

    def miss(self, ip: str, user: str) -> None:
        with self.lock:
            if len(self.misses) > 5000:
                self.misses.clear()
            for key in ((ip, user), ip):
                self.misses.setdefault(key, []).append(time.time())


# One person's collection
# ---------------------------------------------------------------------------


class Account:
    """A private copy of one collection. Every use must hold `lock`."""

    def __init__(self, user: str, hkey: str) -> None:
        self.user, self.hkey = user, hkey
        self.lock = threading.RLock()
        # Hashed, so a username can never point outside the data folder.
        self.dir = DATA / "collections" / hashlib.sha256(user.encode()).hexdigest()
        self.col: Collection | None = None
        self.unsynced = 0
        self.undoable = 0
        self.last_used = time.time()
        self.last_sync = 0.0
        self.sync_error = ""
        self.lost = 0
        self.last_nonce = ""
        self.last_try = 0.0

    def auth(self) -> sync_pb2.SyncAuth:
        return sync_pb2.SyncAuth(hkey=self.hkey, endpoint=SYNC_URL)

    @property
    def marker(self) -> Path:
        return self.dir / "unsynced"

    def set_unsynced(self, n: int) -> None:
        self.unsynced = n
        self.marker.write_text(str(n)) if n else self.marker.unlink(missing_ok=True)

    def open(self) -> Collection:
        self.last_used = time.time()
        if self.col is None:
            fresh = not (self.dir / "collection.anki2").exists()
            self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.unsynced = int(self.marker.read_text()) if self.marker.exists() else 0
            self.col = Collection(str(self.dir / "collection.anki2"))
            try:
                self.sync(fresh)
            except Problem:
                if fresh:
                    # Nothing useful was downloaded, so don't leave an empty collection behind.
                    self.delete_copy()
                    raise
        return self.col

    def download(self) -> None:
        self.col.close_for_full_sync()
        try:
            self.col.full_upload_or_download(auth=self.auth(), server_usn=None, upload=False)
        finally:
            self.col.reopen(after_full_sync=True)

    def sync(self, fresh: bool = False) -> None:
        assert self.col
        try:
            if fresh:
                # First use only ever downloads, so it can't change the server's copy.
                self.download()
                if not self.col.card_count():
                    raise Problem(409, EMPTY, "empty")
            else:
                out = self.col.sync_collection(self.auth(), False)
                if out.required in (Changes.FULL_SYNC, Changes.FULL_DOWNLOAD):
                    # Never upload a whole collection: the other devices are always right.
                    self.lost += self.unsynced
                    self.download()
                elif out.required == Changes.FULL_UPLOAD:
                    raise Problem(409, EMPTY, "empty")
        except (SyncError, NetworkError) as err:
            if getattr(err, "kind", None) == SyncErrorKind.AUTH:
                raise Problem(401, "Your sync password has changed. Please log in again.", "login") from err
            log.warning("sync failed for %s: %s", self.user, err)
            self.sync_error = "Can't reach the sync server right now."
            raise Problem(503, self.sync_error, "sync") from err
        except Problem:
            raise
        except Exception as err:
            log.exception("sync failed for %s", self.user)
            self.sync_error = "Syncing didn't work this time."
            raise Problem(503, self.sync_error, "sync") from err
        self.set_unsynced(0)
        self.undoable = 0
        self.sync_error = ""
        self.last_sync = time.time()

    def close(self) -> None:
        if self.col:
            self.col.close()
            self.col = None

    def delete_copy(self) -> None:
        self.close()
        shutil.rmtree(self.dir, ignore_errors=True)


class Accounts:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.by_user: dict[str, Account] = {}

    def get(self, user: str, hkey: str) -> Account:
        with self.lock:
            account = self.by_user.setdefault(user, Account(user, hkey))
        account.hkey = hkey
        return account

    def all(self) -> list[Account]:
        with self.lock:
            return list(self.by_user.values())


def housekeeping(accounts: Accounts) -> None:
    while True:
        time.sleep(3)
        for account in accounts.all():
            if not account.lock.acquire(blocking=False):
                continue
            try:
                idle = time.time() - account.last_used
                if account.col and account.unsynced and (idle > SYNC_AFTER_IDLE or account.unsynced >= SYNC_AFTER_ANSWERS):
                    if account.sync_error and time.time() - account.last_try < 60:
                        continue
                    account.last_try = time.time()
                    account.sync()
                if account.col and idle > CLOSE_AFTER_IDLE and not account.unsynced:
                    account.close()
            except Problem as err:
                log.warning("background sync for %s: %s", account.user, err.message)
            except Exception:
                log.exception("housekeeping for %s", account.user)
            finally:
                account.lock.release()


# Cards
# ---------------------------------------------------------------------------

TYPE_PATTERN = re.compile(r"\[\[type:(.+?)\]\]")
PLAY_PATTERN = re.compile(r"\[anki:play:([qa]):(\d+)\]")
TYPED = "<!--typed-answer-->"
VIDEO = (".mp4", ".webm", ".mov", ".m4v", ".mkv", ".ogv", ".mpg", ".mpeg", ".avi")
PLAY_ICON = '<svg viewBox="0 0 64 64"><circle cx="32" cy="32" r="29"></circle><path d="M56.502,32.301l-37.502,20.101l0.329,-40.804l37.173,20.703Z"></path></svg>'


def add_players(text: str, tags: dict[str, list]) -> str:
    def swap(match: re.Match) -> str:
        side = tags[match[1]]
        index = int(match[2])
        if index >= len(side) or not isinstance(side[index], SoundOrVideoTag):
            return ""  # text-to-speech isn't supported
        name = side[index].filename
        src = html.escape(quote(name))
        if name.lower().endswith(VIDEO):
            return f'<video controls playsinline src="{src}"></video>'
        return f'<a class="replay-button soundLink" href="#" role="button" aria-label="Play audio" data-play="{src}">{PLAY_ICON}</a>'

    return PLAY_PATTERN.sub(swap, text)


def typed_field(col: Collection, card, question: str):
    """What a [[type:Field]] card expects, as (expected or None, combining, ignore_case)."""
    match = TYPE_PATTERN.search(question)
    if not match:
        return None
    modifiers, _, name = match[1].rpartition(":")
    mods = modifiers.split(":")
    note = card.note()
    expected = note[name] if name in note else None
    if expected and "cloze" in mods:
        expected = col.extract_cloze_for_typing(expected, card.ord + 1)
    return expected, "nc" not in mods, "ci" in mods


def now_ms() -> int:
    return int(time.time() * 1000)


def next_card(account: Account) -> dict:
    col = account.open()
    queued = col.sched.get_queued_cards(fetch_limit=1)
    counts = {"new": queued.new_count, "learn": queued.learning_count, "review": queued.review_count}
    deck = col.decks.current()
    base = {"counts": counts, "undo": account.undoable > 0, "unsynced": account.unsynced, "problem": account.sync_error,
            "time": now_ms(), "deck": {"id": str(deck["id"]), "name": deck["name"], "filtered": bool(deck["dyn"])}}
    if not queued.cards:
        info = col.sched.congratulations_info()
        return {**base, "card": None, "buried": info.have_sched_buried or info.have_user_buried,
                "limited": info.new_remaining or info.review_remaining}
    top = queued.cards[0]
    entry = render(account, col.get_card(top.card.id), top.states, QUEUES.get(top.queue, "review"))
    return {**base, "queue": entry["queue"], "card": entry}


QUEUES = {0: "new", 1: "learn", 2: "review"}
# Files a card uses: src="…", data-play="…" and url(…). frame.js has the same pattern.
FILES = re.compile(r"""(?:\bsrc|\bdata-play|\bposter)\s*=\s*(?:"([^"]*)"|'([^']*)')|url\(\s*["']?([^"')]+)["']?\s*\)""", re.I)


def files_used(user: str, *texts: str) -> list[list]:
    folder, found = MEDIA_ROOT / user / "media", {}
    for text in texts:
        for match in FILES.finditer(text):
            name = unquote(html.unescape(next(g for g in match.groups() if g is not None))).strip()
            if not name or "/" in name or "\\" in name or name.startswith(".") or name in found:
                continue
            try:
                info = (folder / name).stat()
            except (OSError, ValueError):
                continue
            found[name] = [name, info.st_size, int(info.st_mtime)]
    return list(found.values())


def step(state) -> dict | None:
    """When a card comes back today after an answer, or None if it doesn't."""
    kind = state.WhichOneof("kind")
    if kind == "filtered":
        state = state.filtered
        if state.WhichOneof("kind") == "preview":
            return None if state.preview.finished else {"secs": state.preview.scheduled_secs, "left": 0, "lapse": False}
        state = state.rescheduling.original_state
    else:
        state = state.normal
    kind = state.WhichOneof("kind")
    if kind not in ("learning", "relearning"):
        return None
    learning = state.relearning.learning if kind == "relearning" else state.learning
    if learning.scheduled_secs >= 86400:
        return None
    return {"secs": learning.scheduled_secs, "left": learning.remaining_steps, "lapse": kind == "relearning"}


def render(account: Account, card, states, queue: str) -> dict:
    """A card with everything needed to show it, now or later without a connection."""
    col = card.col
    question, answer = card.question(), card.answer()
    typing = typed_field(col, card, question)
    if typing and typing[0]:
        field = '<center><input type="text" id="typeans" autocomplete="off" autocapitalize="none" autocorrect="off" spellcheck="false"></center>'
        question = TYPE_PATTERN.sub(field, question)
        answer = TYPE_PATTERN.sub(TYPED, answer)
    else:
        typing = None
        question, answer = TYPE_PATTERN.sub("", question), TYPE_PATTERN.sub("", answer)
    tags = {"q": card.question_av_tags(), "a": card.answer_av_tags()}
    escape = col.media.escape_media_filenames

    def sounds(side: str) -> list[str]:
        return [quote(t.filename) for t in tags[side] if isinstance(t, SoundOrVideoTag) and not t.filename.lower().endswith(VIDEO)]

    question, answer = add_players(escape(question), tags), add_players(escape(answer), tags)
    conf = col.decks.config_dict_for_deck_id(card.odid or card.did)
    return {
        "id": str(card.id),
        "note": str(card.nid),
        "reps": card.reps,
        "queue": queue,
        "question": question,
        "answer": answer,
        "class": f"card card{card.ord + 1}",
        "typed": bool(typing),
        "expected": html.unescape(re.sub(r"<[^>]*>", "", typing[0])).strip() if typing else "",
        "ignoreCase": bool(typing and typing[2]),
        "autoplay": card.autoplay(),
        "flag": card.user_flag(),
        "marked": card.note().has_tag("marked"),
        "soundsQuestion": sounds("q"),
        "soundsAnswer": sounds("a"),
        "buttons": [plain(s) for s in col.sched.describe_next_states(states)],
        # Only used to carry on without a connection
        "files": files_used(account.user, question, answer),
        "due": card.due * 1000 if queue == "learn" and card.queue == 1 else 0,
        "next": [step(s) for s in (states.again, states.hard, states.good, states.easy)],
        "steps": {"learn": conf["new"]["delays"], "lapse": conf["lapse"]["delays"]},
        "bury": {"new": bool(conf["new"].get("bury")), "review": bool(conf["rev"].get("bury"))},
        "filtered": bool(card.odid),
        "preview": states.current.WhichOneof("kind") == "filtered" and states.current.filtered.WhichOneof("kind") == "preview",
    }


# Web
# ---------------------------------------------------------------------------

app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024
DATA.mkdir(parents=True, exist_ok=True)
sessions = Sessions(DATA / "sessions.db")
accounts = Accounts()
limit = LoginLimit()
login_backend = RustBackend(server=False)

PAGE_CSP = (
    f"default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; manifest-src 'self'; worker-src 'self';"
    f" frame-src 'self'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'"
)
# Cards can hold anyone's code. The sandbox gives them an origin of their own, so they
# can't read the login or call the API, and they can load files only from this site.
FRAME_CSP = (
    f"sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox; default-src 'none';"
    f" script-src 'unsafe-inline' blob: {PUBLIC_URL}; style-src 'unsafe-inline' blob: {PUBLIC_URL};"
    f" img-src {PUBLIC_URL} data: blob:; media-src {PUBLIC_URL} data: blob:; font-src {PUBLIC_URL} data: blob:;"
    f" connect-src 'none'; form-action 'none'; base-uri {PUBLIC_URL}; frame-ancestors {PUBLIC_URL}"
)


@app.after_request
def headers(res):
    res.headers.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
    res.headers["X-Content-Type-Options"] = "nosniff"
    res.headers["Referrer-Policy"] = "no-referrer"
    res.headers.setdefault("Cache-Control", "no-store")
    return res


@app.errorhandler(Problem)
def show_problem(err: Problem):
    return jsonify(error=err.message, code=err.code), err.status


@app.errorhandler(500)
def show_crash(_err):
    return jsonify(error="Something went wrong on the server.", code="crash"), 500


def body() -> dict:
    # SameSite cookies already block other sites; this check is a second lock.
    if request.headers.get("Origin") != PUBLIC_URL:
        raise Problem(403, "This request came from another site.")
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise Problem(400, "Bad request.")
    return data


def current():
    row = sessions.by_token(request.cookies.get(COOKIE, ""))
    if not row:
        raise Problem(401, "Please log in.", "login")
    return row


def with_account(fn):
    row = current()
    account = accounts.get(row[0], row[1])
    with account.lock:
        try:
            return jsonify(fn(account, row))
        except Problem as err:
            if err.code == "login":
                sessions.drop("user", account.user)
            raise


@app.post("/api/login")
def login():
    data = body()
    user, password = str(data.get("username", "")).strip(), str(data.get("password", ""))
    ip = (request.headers.get(IP_HEADER, "") if IP_HEADER else "").split(",")[0].strip() or request.remote_addr or "?"
    if limit.blocked(ip, user):
        raise Problem(429, "Too many tries. Wait 15 minutes, then try again.")
    if not user or not password or len(user) > 100 or re.search(r"[/\\\x00]|^\.", user):
        raise Problem(403, "That username and password didn't work.")
    try:
        auth = login_backend.sync_login(sync_pb2.SyncLoginRequest(username=user, password=password, endpoint=SYNC_URL))
    except SyncError as err:
        if err.kind == SyncErrorKind.AUTH:
            limit.miss(ip, user)
            raise Problem(403, "That username and password didn't work. Use the ones for this sync server, not AnkiWeb.") from err
        raise Problem(503, "Can't reach the sync server right now. Try again in a few minutes.") from err
    except Exception as err:
        log.warning("login error: %s", err)
        raise Problem(503, "Can't reach the sync server right now. Try again in a few minutes.") from err
    res = make_response(jsonify(ok=True))
    res.set_cookie(COOKIE, sessions.add(user, auth.hkey), max_age=SESSION_DAYS * 86400, secure=SECURE, httponly=True, samesite="Strict", path="/")
    return res


@app.post("/api/logout")
def logout():
    body()
    row = current()
    account = accounts.get(row[0], row[1])
    with account.lock:
        if sessions.count(account.user) <= 1:
            if not account.unsynced and account.marker.exists():
                account.open()
            if account.unsynced:
                account.open()
                if account.unsynced:
                    account.sync()  # raises if it fails, which keeps the reviews and the login
            account.delete_copy()
        sessions.drop("token", row[3])
    res = make_response(jsonify(ok=True))
    res.delete_cookie(COOKIE, path="/", secure=SECURE, httponly=True, samesite="Strict")
    return res


def plain(text: str) -> str:
    return re.sub("[\u2066-\u2069]", "", text)


def deck_list(account: Account, row) -> dict:
    col = account.open()
    rows = []

    def walk(node) -> None:
        for child in node.children:
            rows.append({
                "id": str(child.deck_id), "name": child.name, "level": child.level, "filtered": child.filtered,
                "new": child.new_count, "learn": child.learn_count, "review": child.review_count,
            })
            walk(child)

    walk(col.sched.deck_due_tree())
    lost, account.lost = account.lost, 0
    return {"user": account.user, "decks": rows, "unsynced": account.unsynced, "lost": lost, "today": plain(col.studied_today()),
            "problem": account.sync_error, "media": row[2], "source": SOURCE_URL}


@app.post("/api/decks")
def decks():
    data = body()

    def run(account: Account, row) -> dict:
        was_open = account.col is not None
        col = account.open()
        if was_open and (account.unsynced or data.get("sync") or time.time() - account.last_sync > 60):
            try:
                account.sync()
            except Problem as err:
                if err.code != "sync":
                    raise
            col = account.open()
        return deck_list(account, row)

    return with_account(run)


@app.post("/api/study")
def study():
    data = body()

    def run(account: Account, _row) -> dict:
        col = account.open()
        if data.get("deck"):
            deck = int(data["deck"])
            if not col.decks.get(deck, default=False):
                raise Problem(404, "That deck is no longer there.", "deck")
            col.decks.set_current(deck)
            account.undoable = 0  # Undo would otherwise undo the deck choice
        return next_card(account)

    return with_account(run)


@app.post("/api/compare")
def compare():
    data = body()

    def run(account: Account, _row) -> dict:
        col = account.open()
        card = col.get_card(int(data["card"]))
        typing = typed_field(col, card, card.question())
        if not typing or not typing[0]:
            return {"html": ""}
        return {"html": col.compare_answer(typing[0], str(data.get("typed", ""))[:5000], typing[1], typing[2])}

    return with_account(run)


def counted(col: Collection, card, at: int) -> bool:
    return bool(col.db.scalar("select 1 from revlog where id = ? and cid = ?", at, int(card)))


@app.post("/api/save")
def save_deck():
    """The next cards of a deck, for reviewing without a connection."""
    data = body()

    def run(account: Account, _row) -> dict:
        col = account.open()
        deck, before = find_deck(col, data), col.decks.get_current_id()
        if deck != before:
            col.decks.set_current(deck)
        try:
            queued = col.sched.get_queued_cards(fetch_limit=OFFLINE_CARDS)
            cards = [render(account, col.get_card(c.card.id), c.states, QUEUES.get(c.queue, "review")) for c in queued.cards]
        finally:
            if deck != before:
                col.decks.set_current(before)
                account.undoable = 0
        found = col.decks.get(deck)
        return {"deck": {"id": str(deck), "name": found["name"], "filtered": bool(found["dyn"])}, "cards": cards, "time": now_ms(),
                "counts": {"new": queued.new_count, "learn": queued.learning_count, "review": queued.review_count},
                "ahead": int(col.get_config("collapseTime", 1200)) * 1000}

    return with_account(run)


@app.post("/api/late")
def late_answers():
    """Answers made without a connection, replayed in order with the times they were made."""
    data = body()
    answers = data.get("answers")
    if not isinstance(answers, list) or len(answers) > 200:
        raise Problem(400, "Bad request.")
    for a in answers:
        if not isinstance(a, dict) or a.get("rating") not in (1, 2, 3, 4) or not str(a.get("card", "")).isdigit() \
                or not all(type(a.get(k)) is int and a[k] >= 0 for k in ("at", "ms")):
            raise Problem(400, "Bad request.")

    def run(account: Account, _row) -> dict:
        # Reopening gets other devices' reviews first. It also clears the queue, and
        # without a queue Anki accepts answers to any card, not only the next one.
        account.close()
        col = account.open()
        kept = skipped = 0
        for a in sorted(answers, key=lambda a: a["at"]):
            cid, at = int(a["card"]), min(a["at"], now_ms())
            if counted(col, cid, at):
                continue  # sent before, but the reply was lost
            found = col.db.first("select queue, odid from cards where id = ?", cid)
            newest = col.db.scalar("select max(id) from revlog where cid = ?", cid) or 0
            # A newer review elsewhere wins, as in Anki's own syncing. A suspended card stays suspended.
            if not found or found[0] == -1 or bool(found[1]) != bool(a.get("filtered")) or newest > at:
                skipped += 1
                continue
            states = col._backend.get_scheduling_states(cid)
            try:
                col.sched.answer_card(scheduler_pb2.CardAnswer(
                    card_id=cid, current_state=states.current, rating=a["rating"] - 1, answered_at_millis=at,
                    new_state=(states.again, states.hard, states.good, states.easy)[a["rating"] - 1],
                    milliseconds_taken=min(a["ms"], 3_600_000)))
                kept += 1
            except AnkiException:
                log.exception("late answer for %s", account.user)
                skipped += 1
        account.undoable = 0
        account.last_nonce = ""
        if kept:
            account.set_unsynced(account.unsynced + kept)
        return {"kept": kept, "skipped": skipped}

    return with_account(run)


@app.post("/api/answer")
def answer():
    data = body()
    rating, nonce = data.get("rating"), str(data.get("nonce", ""))
    if rating not in (1, 2, 3, 4) or not nonce:
        raise Problem(400, "Bad request.")

    def run(account: Account, _row) -> dict:
        col = account.open()
        at = data.get("at")
        if isinstance(at, bool) or not isinstance(at, int) or abs(at - now_ms()) > 600_000:
            at = now_ms()  # the device's clock is wrong
        if nonce == account.last_nonce or counted(col, data.get("card"), at):
            return next_card(account)  # a repeat of an answer that already counted
        queued = col.sched.get_queued_cards(fetch_limit=1)
        top = queued.cards[0] if queued.cards else None
        if not top or str(top.card.id) != str(data.get("card")) or top.card.reps != data.get("reps"):
            return {**next_card(account), "changed": True}
        card = col.get_card(top.card.id)
        card.timer_started = time.time() - min(max(float(data.get("ms", 0)), 0), 3_600_000) / 1000
        choice = col.sched.build_answer(card=card, states=top.states, rating=rating - 1)
        choice.answered_at_millis = at
        col.sched.answer_card(choice)
        account.last_nonce = nonce
        account.undoable += 1
        account.set_unsynced(account.unsynced + 1)
        card = col.get_card(card.id)
        # If the card comes back today, the page keeps its new state in case the connection drops.
        back = render(account, card, col._backend.get_scheduling_states(card.id), "learn") if card.queue == 1 else None
        return {**next_card(account), "back": back}

    return with_account(run)


def number(data: dict, key: str, low: int, high: int) -> int:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise Problem(400, f"Enter a whole number from {low} to {high}.")
    return value


def find_deck(col: Collection, data: dict) -> int:
    deck = str(data.get("deck", ""))
    if not deck.isdigit() or not col.decks.get(int(deck), default=False):
        raise Problem(404, "That deck is no longer there.", "deck")
    return int(deck)


def card_on_screen(col: Collection, data: dict):
    """The card being studied, or None if this page is out of date."""
    queued = col.sched.get_queued_cards(fetch_limit=1)
    if not queued.cards or str(queued.cards[0].card.id) != str(data.get("card")):
        return None
    return col.get_card(queued.cards[0].card.id)


def changed(account: Account, undoable: bool = True) -> None:
    account.undoable = account.undoable + 1 if undoable else 0
    account.set_unsynced(account.unsynced + 1)


@app.post("/api/act")
def act():
    """Everything in the More menu that changes the card being studied."""
    data = body()
    action, value = data.get("action"), data.get("value")

    def run(account: Account, _row) -> dict:
        col = account.open()
        card = card_on_screen(col, data)
        if not card:
            return {**next_card(account), "changed": True}
        sched, cid, nid = col.sched, [card.id], [card.nid]
        if action == "flag":
            flag = number(data, "value", 0, 7)
            if flag == card.user_flag():
                # Anki records no undo step for this, so counting it would undo something older.
                return {"flag": flag, "marked": card.note().has_tag("marked"), "undo": account.undoable > 0}
            col.set_user_flag_for_cards(flag, cid)
        elif action == "mark":
            (col.tags.bulk_remove if card.note().has_tag("marked") else col.tags.bulk_add)(nid, "marked")
        elif action == "bury-card":
            sched.bury_cards(cid)
        elif action == "bury-note":
            sched.bury_notes(nid)
        elif action == "suspend-card":
            sched.suspend_cards(cid)
        elif action == "suspend-note":
            sched.suspend_notes(nid)
        elif action == "reset":
            sched.schedule_cards_as_new(cid, restore_position=True, reset_counts=False)
        elif action == "due":
            if not re.fullmatch(r"\d{1,4}(-\d{1,4})?!?", str(value)):
                raise Problem(400, "Enter a number of days like 3, or a range like 3-7.")
            sched.set_due_date(cid, str(value))
        else:
            raise Problem(400, "Bad request.")
        changed(account)
        if action in ("flag", "mark"):
            card = col.get_card(card.id)
            return {"flag": card.user_flag(), "marked": card.note().has_tag("marked"), "undo": True}
        return next_card(account)

    return with_account(run)


@app.post("/api/note")
def note_fields():
    data = body()

    def run(account: Account, _row) -> dict:
        col = account.open()
        card = card_on_screen(col, data)
        if not card:
            return {**next_card(account), "changed": True}
        note = card.note()
        return {"mod": note.mod, "tags": " ".join(note.tags), "fields": [{"name": k, "value": v} for k, v in note.items()]}

    return with_account(run)


@app.post("/api/edit")
def edit_note():
    request.max_content_length = 1024 * 1024
    data = body()
    fields, tags = data.get("fields"), data.get("tags")
    if not isinstance(fields, dict) or not all(isinstance(v, str) for v in fields.values()) or not isinstance(tags, str):
        raise Problem(400, "Bad request.")

    def run(account: Account, _row) -> dict:
        col = account.open()
        card = card_on_screen(col, data)
        if not card:
            return {**next_card(account), "changed": True}
        note = card.note()
        old = (list(note.fields), list(note.tags))
        if note.mod != data.get("mod"):
            raise Problem(409, "This card was changed somewhere else while you were editing. Copy your text, then open Edit again.")
        for name, value in fields.items():
            if name not in note:
                raise Problem(400, "Bad request.")
            note[name] = value
        if not note.fields[0].strip():
            raise Problem(400, "The first field can't be empty.")
        note.set_tags_from_str(tags)
        if (list(note.fields), list(note.tags)) != old:
            col.update_note(note)
            changed(account)
        return next_card(account)

    return with_account(run)


@app.post("/api/info")
def card_info():
    data = body()

    def run(account: Account, _row) -> dict:
        col = account.open()
        card = card_on_screen(col, data)
        if not card:
            return {**next_card(account), "changed": True}
        x = col.card_stats_data(card.id)
        opt = lambda name: getattr(x, name) if x.HasField(name) else None
        memory = opt("memory_state")
        return {
            "added": x.added, "first": opt("first_review"), "latest": opt("latest_review"), "due": opt("due_date"),
            "position": opt("due_position"), "interval": x.interval, "ease": x.ease, "reviews": x.reviews, "lapses": x.lapses,
            "average": x.average_secs, "total": x.total_secs, "type": x.card_type, "notetype": x.notetype, "deck": x.deck,
            "preset": x.preset, "fsrs": memory and {"stability": memory.stability, "difficulty": memory.difficulty, "recall": opt("fsrs_retrievability")},
            "log": [{"time": e.time, "button": e.button_chosen, "interval": e.interval, "secs": e.taken_secs} for e in x.revlog[:50]],
        }

    return with_account(run)


@app.post("/api/custom-options")
def custom_options():
    data = body()

    def run(account: Account, _row) -> dict:
        col = account.open()
        x = col.sched.custom_study_defaults(find_deck(col, data))
        return {"new": x.available_new + x.available_new_in_children, "review": x.available_review + x.available_review_in_children,
                "extendNew": x.extend_new, "extendReview": x.extend_review,
                "tags": [{"name": t.name, "include": t.include, "exclude": t.exclude} for t in x.tags]}

    return with_account(run)


@app.post("/api/custom-study")
def custom_study():
    data = body()
    kind = data.get("kind")

    def run(account: Account, _row) -> dict:
        col = account.open()
        deck = find_deck(col, data)
        req = scheduler_pb2.CustomStudyRequest(deck_id=deck)
        if kind in ("new", "review"):
            setattr(req, "new_limit_delta" if kind == "new" else "review_limit_delta", number(data, "amount", -9999, 9999))
        elif kind == "forgot":
            req.forgot_days = number(data, "amount", 1, 30)
        elif kind == "ahead":
            req.review_ahead_days = number(data, "amount", 1, 9999)
        elif kind == "preview":
            req.preview_days = number(data, "amount", 1, 9999)
        elif kind == "cram":
            tags = [data.get(k) or [] for k in ("include", "exclude")]
            if not all(isinstance(t, list) and all(isinstance(x, str) for x in t) for t in tags):
                raise Problem(400, "Bad request.")
            req.cram.kind = number(data, "state", 0, 3)
            req.cram.card_limit = number(data, "amount", 1, 9999)
            req.cram.tags_to_include.extend(tags[0])
            req.cram.tags_to_exclude.extend(tags[1])
        else:
            raise Problem(400, "Bad request.")
        before = {d.id for d in col.decks.all_names_and_ids() if col.decks.is_filtered(d.id)}
        try:
            col.sched.custom_study(req)
        except (CustomStudyError, FilteredDeckError) as err:
            raise Problem(409, plain(str(err)), "custom") from err
        if kind in ("new", "review"):
            col.decks.set_current(deck)
        elif not col.decks.current()["dyn"]:
            made = [d.id for d in col.decks.all_names_and_ids() if col.decks.is_filtered(d.id) and d.id not in before]
            if made:
                col.decks.set_current(made[0])
        changed(account, undoable=False)
        return next_card(account)

    return with_account(run)


@app.post("/api/deck")
def deck_action():
    data = body()
    action = data.get("action")

    def run(account: Account, row) -> dict:
        col = account.open()
        deck = find_deck(col, data)
        if action == "unbury":
            col.sched.unbury_deck(deck)
        elif action in ("rebuild", "empty", "delete") and col.decks.is_filtered(deck):
            # A filtered deck only borrows cards: deleting it puts them back in their own decks.
            try:
                {"rebuild": col.sched.rebuild_filtered_deck, "empty": col.sched.empty_filtered_deck,
                 "delete": lambda d: col.decks.remove([d])}[action](deck)
            except FilteredDeckError as err:
                raise Problem(409, plain(str(err)), "custom") from err
        else:
            raise Problem(400, "Bad request.")
        changed(account, undoable=False)
        return deck_list(account, row)

    return with_account(run)


@app.post("/api/undo")
def undo():
    body()

    def run(account: Account, _row) -> dict:
        col = account.open()
        if account.undoable < 1:
            raise Problem(409, "That has already synced, so it can't be undone here.", "undo")
        col.undo()
        account.undoable -= 1
        account.last_nonce = ""
        account.set_unsynced(max(account.unsynced - 1, 1))
        return next_card(account)

    return with_account(run)


@app.get("/m/<media>/<name>")
def media_file(media: str, name: str):
    row = sessions.by_media(media)
    if not row:
        abort(404)
    folder = (MEDIA_ROOT / row[0] / "media").resolve()
    if folder.parent.parent != MEDIA_ROOT.resolve():
        abort(404)
    res = send_from_directory(folder, name, conditional=True)
    res.headers["Content-Security-Policy"] = "sandbox; default-src 'none'; style-src 'unsafe-inline'"
    res.headers["Cache-Control"] = "private, max-age=3600"
    res.headers["Access-Control-Allow-Origin"] = "*"  # fonts, because card frames have their own origin
    return res


def build_frame() -> bytes:
    """The card frame with Anki's scripts and maths fonts inside it.

    The sealed frame can't use the page's saved copies of files, so to work without a
    connection it has to be a single file.
    """
    read = lambda name: (ANKI_WEB / name).read_text("utf-8")
    fonts = ANKI_WEB / "js/vendor/mathjax/output/chtml/fonts/woff-v2"

    def font(match: re.Match) -> str:
        return "data:font/woff;base64," + base64.b64encode((fonts / match[1]).read_bytes()).decode()

    maths = re.sub(r"%%URL%%/([\w-]+\.woff)", font, read("js/vendor/mathjax/tex-chtml-full.js"))
    reviewer = read("js/reviewer.js")
    for url, name in (("/_anki/js/mathjax.js", "maths-setup"), ("/_anki/js/vendor/mathjax/tex-chtml-full.js", "maths")):
        if f'"{url}"' not in reviewer:
            log.warning("Anki's reviewer.js has changed: maths may not show without a connection")
        reviewer = reviewer.replace(f'"{url}"', f'inlineScript("{name}")')
    parts = {
        "CSS": f"<style>{read('css/webview.css')}\n{read('css/reviewer.css')}</style>",
        "FRAME": (HERE / "static" / "frame.js").read_text("utf-8"),
        "JQUERY": read("js/vendor/jquery.min.js"), "REVIEWER": reviewer,
        "SETUP": read("js/mathjax.js"), "MATHS": maths,
    }
    page = (HERE / "static" / "frame.html").read_text("utf-8")
    for name, text in parts.items():
        if name != "CSS":
            text = re.sub(r"</(script)", r"<\\/\1", text, flags=re.I).replace("<!--", "<\\!--")
        page = page.replace(f"[[{name}]]", text)
    return page.encode()


FRAME = build_frame()
SHELL = ("app.css", "offline.js", "app.js", "manifest.webmanifest", "icon.png")
VERSION = hashlib.sha256(FRAME + b"".join((HERE / "static" / n).read_bytes() for n in (*SHELL, "index.html", "sw.js"))).hexdigest()[:12]
INDEX = re.sub(r'(/static/[\w.]+)"', rf'\1?v={VERSION}"', (HERE / "static" / "index.html").read_text("utf-8")).encode()
WORKER = (HERE / "static" / "sw.js").read_text("utf-8").replace("[[VERSION]]", VERSION).replace(
    "[[SHELL]]", json.dumps(["/", f"/frame?v={VERSION}", *(f"/static/{n}?v={VERSION}" for n in SHELL)])).encode()
ZIPPED = {id(data): gzip.compress(data, 9) for data in (FRAME, INDEX, WORKER)}


def built(data: bytes, kind: str, csp: str):
    zipped = "gzip" in request.headers.get("Accept-Encoding", "")
    res = make_response(ZIPPED[id(data)] if zipped else data)
    if zipped:
        res.headers["Content-Encoding"] = "gzip"
    res.headers["Vary"] = "Accept-Encoding"
    res.headers["Content-Type"] = kind
    res.headers["Content-Security-Policy"] = csp
    res.headers["Cache-Control"] = "no-cache"
    return res


@app.get("/frame")
def frame():
    return built(FRAME, "text/html; charset=utf-8", FRAME_CSP)


@app.get("/sw.js")
def worker():
    return built(WORKER, "text/javascript; charset=utf-8", "default-src 'none'; connect-src 'self'")


@app.get("/_anki/<path:name>")
def anki_file(name: str):
    res = send_from_directory(ANKI_WEB, name, conditional=True)
    res.headers["Cache-Control"] = "public, max-age=86400"
    res.headers["Access-Control-Allow-Origin"] = "*"
    return res


@app.get("/")
def index():
    return built(INDEX, "text/html; charset=utf-8", PAGE_CSP)


@app.get("/static/<name>")
def static_file(name: str):
    res = send_from_directory(HERE / "static", name, conditional=True)
    res.headers["Cache-Control"] = "no-cache"
    res.headers["Access-Control-Allow-Origin"] = "*"
    return res


@app.get("/health")
def health():
    return "ok"


def shutdown(*_args) -> None:
    for account in accounts.all():
        with account.lock:
            try:
                if account.col and account.unsynced:
                    account.sync()
            except Problem:
                pass  # kept on disk and synced next time
            account.close()
    os._exit(0)


def main() -> None:
    from waitress import serve

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    mimetypes.add_type("text/javascript", ".js")
    mimetypes.add_type("application/manifest+json", ".webmanifest")
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    threading.Thread(target=housekeeping, args=(accounts,), daemon=True).start()
    host, port = os.environ.get("HOST", "0.0.0.0"), int(os.environ.get("PORT", "8090"))
    log.info("listening on %s:%s for %s", host, port, PUBLIC_URL)
    serve(app, host=host, port=port, threads=8, ident=None)


if __name__ == "__main__":
    main()
