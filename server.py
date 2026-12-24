# Anki web reviewer: syncs with a self-hosted Anki sync server like any other device.
# License: GNU AGPL v3 or later (it uses Anki's own library and reviewer files).
from __future__ import annotations

import base64
import gzip
import hashlib
import html
import io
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
import unicodedata
import urllib.error
import urllib.request
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from itertools import groupby
from pathlib import Path
from urllib.parse import quote, unquote

from anki import deck_config_pb2, scheduler_pb2, sync_pb2
from anki._backend import RustBackend
from anki.collection import Collection, SearchNode
from anki.decks import UpdateDeckConfigs
from anki.errors import AnkiException, CustomStudyError, FilteredDeckError, NetworkError, NotFoundError, SearchError, SyncError, SyncErrorKind
from anki.sound import SoundOrVideoTag, TTSTag
from flask import Flask, abort, jsonify, make_response, request, send_file, send_from_directory

import denkard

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
DAY = 86400
AMOUNTS = ("today", 3, 7, 14, "all")  # how much of a deck can be kept on a device
CLOSE_AFTER_IDLE = 600
# Each person's choices, kept in their collection's own settings so that they sync. Everything extra
# starts off, and the page looks like Anki. app.css has the colours.
SETTINGS = "webReviewer"
CHOICES = {
    "heatmap": (False, True),
    "denkard": (False, True),
    "points": (False, True),
    "background": ("", "plain", "sand", "sage", "sky", "lavender", "rose"),
    "accent": ("", "blue", "teal", "green", "orange", "pink", "purple"),
    "size": (100, 80, 90, 110, 125, 150),
}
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
        self.denkard = denkard.Denkard(self.dir)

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

    def settings(self) -> dict:
        found = self.open().get_config(SETTINGS, {})
        found = found if isinstance(found, dict) else {}
        same = lambda a, b: a == b and type(a) is type(b)
        out = {k: next((c for c in options if same(c, found.get(k))), options[0]) for k, options in CHOICES.items()}
        return {**out, "denkard": out["denkard"] and bool(denkard.URL)}

    def denkard_work(self) -> dict | None:
        """Reviews to send to Denkard Games, if this person turned it on and connected."""
        return self.denkard.read(self.col) if self.denkard.connected and self.settings()["denkard"] else None

    def replay(self, answers: list[dict]) -> tuple[int, int]:
        """Answers made without a connection, each scheduled as on the day it was made.

        Anki always schedules from today. So for answers from earlier days, the collection's first
        day is moved later by as many days, which makes Anki count today as that day, and is moved
        back afterwards. All of it happens in a copy that replaces the collection only once it's
        finished, so a crash can never leave a collection with the wrong first day.
        """
        cutoff = self.col.sched.day_cutoff
        ago = lambda a: max(0, (cutoff - 1 - a["at"] // 1000) // DAY)
        answers = sorted(answers, key=lambda a: a["at"])
        if not answers or not ago(answers[0]):
            return replay_day(self.col, self.user, answers, 0)
        path, work = self.dir / "collection.anki2", self.dir / "replay"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(mode=0o700)
        copy, kept, skipped = work / "collection.anki2", 0, 0
        self.close()
        try:
            shutil.copy(path, copy)
            first, today = 0, []
            for days, group in groupby(answers, ago):
                col = Collection(str(copy))
                try:
                    first = first or col.crt
                    today = today or studied_today(col)
                    if days:
                        col.db.execute("update col set crt = ?", first + days * DAY)
                        col.close()
                        col = Collection(str(copy))
                    done = replay_day(col, self.user, list(group), days)
                    kept, skipped = kept + done[0], skipped + done[1]
                    col.db.execute("update col set crt = ?", first)
                finally:
                    col.close()
            col = Collection(str(copy))
            try:
                assert col.crt == first
                restore_today(col, today)
            finally:
                col.close()
            os.replace(copy, path)
        finally:
            shutil.rmtree(work, ignore_errors=True)
            self.col = Collection(str(path))
        return kept, skipped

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


background = ThreadPoolExecutor(2, "denkard")


def send_later(account: Account) -> None:
    """Sends new reviews to Denkard Games without holding anything up."""
    work = account.denkard_work()
    if work:
        background.submit(account.denkard.send, work)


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
                    send_later(account)
                if account.col and idle > CLOSE_AFTER_IDLE and not account.unsynced:
                    account.close()
            except Problem as err:
                log.warning("background sync for %s: %s", account.user, err.message)
            except Exception:
                log.exception("housekeeping for %s", account.user)
            finally:
                account.lock.release()


# Answers made without a connection
# ---------------------------------------------------------------------------

COUNTS = ("newToday", "revToday", "lrnToday", "timeToday")


def studied_today(col: Collection) -> list[tuple[int, dict]]:
    """What each deck has already counted towards today's limits."""
    decks = [(d["id"], {k: d[k] for k in COUNTS if k in d}) for d in col.decks.all()]
    return [(i, c) for i, c in decks if any(v[0] == col.sched.today and v[1] for v in c.values())]


def restore_today(col: Collection, decks: list[tuple[int, dict]]) -> None:
    """Counting an earlier day in a deck replaces today's counts, so put those back."""
    for deck, counts in decks:
        found = col.decks.get(deck, default=False)
        if found and any(found.get(k) != v for k, v in counts.items()):
            now = {k: found[k][1] if found[k][0] == col.sched.today else 0 for k in counts}
            col.decks.update({**found, **{k: [col.sched.today, max(v[1], now[k])] for k, v in counts.items()}})


def replay_day(col: Collection, user: str, answers: list[dict], days: int) -> tuple[int, int]:
    """Replays one day's answers. The collection must already count that day as today."""
    kept = skipped = 0
    buried = lambda: set(col.db.list("select id from cards where queue = -2"))
    before = buried() if days else set()
    for a in answers:
        cid, at = int(a["card"]), min(a["at"], now_ms())
        if counted(col, cid, at):
            continue  # sent before, but the reply was lost
        found = col.db.first("select queue, odid, data from cards where id = ?", cid)
        newest = col.db.scalar("select max(id) from revlog where cid = ? and ease > 0", cid) or 0
        changed = col.db.scalar("select max(id) from revlog where cid = ?", cid) or 0
        # A newer review elsewhere wins, as in Anki's own syncing. A suspended card stays suspended.
        if not found or found[0] == -1 or bool(found[1]) != bool(a.get("filtered")) or changed > at:
            skipped += 1
            continue
        if days and newest:
            # FSRS counts days from the last review to the real today, so move that review too.
            # Answering sets the right time again.
            data = json.loads(found[2] or "{}")
            data["lrt"] = data.get("lrt", newest // 1000) + days * DAY
            col.db.execute("update cards set data = ? where id = ?", json.dumps(data, separators=(",", ":")), cid)
        try:
            states = col._backend.get_scheduling_states(cid)
            col.sched.answer_card(scheduler_pb2.CardAnswer(
                card_id=cid, current_state=states.current, rating=a["rating"] - 1, answered_at_millis=at,
                new_state=(states.again, states.hard, states.good, states.easy)[a["rating"] - 1],
                milliseconds_taken=min(a["ms"], 3_600_000)))
            kept += 1
        except AnkiException:
            log.exception("late answer for %s", user)
            col.db.execute("update cards set data = ? where id = ?", found[2], cid)
            skipped += 1
    if days:
        # Siblings hidden on an earlier day are back by now.
        over = buried() - before
        if over:
            col.sched.unbury_cards(list(over))
    return kept, skipped


# Cards
# ---------------------------------------------------------------------------

TYPE_PATTERN = re.compile(r"\[\[type:(.+?)\]\]")
PLAY_PATTERN = re.compile(r"\[anki:play:([qa]):(\d+)\]")
TYPED = "<!--typed-answer-->"
VIDEO = (".mp4", ".webm", ".mov", ".m4v", ".mkv", ".ogv", ".mpg", ".mpeg", ".avi")
PLAY_ICON = '<svg viewBox="0 0 64 64"><circle cx="32" cy="32" r="29"></circle><path d="M56.502,32.301l-37.502,20.101l0.329,-40.804l37.173,20.703Z"></path></svg>'
PLAYER = '<a class="replay-button soundLink" href="#" role="button" aria-label="{}" data-{}="{}">' + PLAY_ICON + "</a>"
SOUNDS = re.compile(r"\[sound:([^\]]+)\]")


def spoken(tag) -> dict | None:
    """What a {{tts …}} in a template asks for. The browser does the speaking."""
    text = SOUNDS.sub(" ", tag.field_text).strip() if isinstance(tag, TTSTag) else ""
    return {"text": text, "lang": tag.lang, "voices": list(tag.voices), "speed": round(tag.speed, 2)} if text else None


def add_players(text: str, tags: dict[str, list]) -> str:
    def swap(match: re.Match) -> str:
        side = tags[match[1]]
        index = int(match[2])
        if index >= len(side):
            return ""
        if not isinstance(side[index], SoundOrVideoTag):
            say = spoken(side[index])
            return PLAYER.format("Read aloud", "say", html.escape(json.dumps(say))) if say else ""
        name = side[index].filename
        src = html.escape(quote(name))
        if name.lower().endswith(VIDEO):
            return f'<video controls playsinline src="{src}"></video>'
        return PLAYER.format("Play audio", "play", src)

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


def files_used(user: str, *texts: str) -> tuple[list[list], bool]:
    """The files in some card text, and whether any are missing."""
    folder, found, missing = MEDIA_ROOT / user / "media", {}, False
    for text in texts:
        for match in FILES.finditer(text):
            name = unquote(html.unescape(next(g for g in match.groups() if g is not None))).strip()
            if not name or "/" in name or "\\" in name or name.startswith(".") or name in found:
                continue
            try:
                info = (folder / name).stat()
            except (OSError, ValueError):
                missing = True
                continue
            found[name] = [name, info.st_size, int(info.st_mtime)]
    return list(found.values()), missing


def step(state) -> dict | None:
    """When a card comes back after an answer, or None if it leaves the deck."""
    kind = state.WhichOneof("kind")
    if kind == "filtered":
        state = state.filtered
        if state.WhichOneof("kind") == "preview":
            return None if state.preview.finished else {"secs": state.preview.scheduled_secs, "left": 0, "lapse": False}
        state = state.rescheduling.original_state
    else:
        state = state.normal
    kind = state.WhichOneof("kind")
    if kind == "review":
        return {"days": state.review.scheduled_days}
    if kind not in ("learning", "relearning"):
        return None
    lapse = kind == "relearning"
    learning = state.relearning.learning if lapse else state.learning
    if learning.scheduled_secs >= DAY:
        return {"days": round(learning.scheduled_secs / DAY)}
    return {"secs": learning.scheduled_secs, "left": learning.remaining_steps, "lapse": lapse,
            "ivl": state.relearning.review.scheduled_days if lapse else 0}


# What a device needs to know to put a saved card in its place: see offline.js.
PLACE = "select c.id, c.nid, c.did, c.type, c.queue, c.due, c.ivl, c.mod, n.mod, n.mid, c.odid from cards c join notes n on n.id = c.nid"


class Places:
    """Where cards stand: [id, note, deck, queue, due time or 0, due day, interval, version, buried]."""

    def __init__(self, col: Collection) -> None:
        self.col, self.today = col, col.sched.today
        self.types = dict(col.db.all("select id, mtime_secs from notetypes"))
        self.confs: dict[int, dict] = {}

    def conf(self, deck: int) -> dict:
        if deck not in self.confs:
            self.confs[deck] = self.col.decks.config_dict_for_deck_id(deck)
        return self.confs[deck]

    def row(self, r) -> list:
        cid, nid, did, kind, queue, due, ivl, mod, note_mod, mid, home = r
        name = {0: "new", 1: "learn", 2: "review", 3: "learn"}[kind]
        at = due * 1000 if name == "learn" and due > 1_000_000_000 else 0
        day = 0 if name == "new" or at else due
        if home:
            day = 0  # a study deck's cards are all ready
        # The version changes whenever the card would look or be scheduled differently.
        seen = (VERSION, mod, note_mod, self.types.get(mid), self.conf(home or did).get("mod"),
                self.today if name == "learn" or (name == "review" and day <= self.today) else 0)
        return [str(cid), str(nid), str(did), name, at, day, ivl, f"{zlib.crc32(repr(seen).encode()):x}", queue in (-2, -3)]

    def of(self, ids) -> dict[str, list]:
        rows = {}
        for i in range(0, len(ids), 500):
            for r in self.col.db.all(f"{PLACE} where c.id in ({','.join(str(int(x)) for x in ids[i:i + 500])})"):
                rows[str(r[0])] = self.row(r)
        return {str(i): rows[str(i)] for i in ids if str(i) in rows}  # in the order asked for


def render(account: Account, card, states, queue: str, places: Places | None = None) -> dict:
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

    def sounds(side: str) -> list:
        """What plays by itself, in order: file names, and text to speak."""
        found = (spoken(t) if not isinstance(t, SoundOrVideoTag) else None if t.filename.lower().endswith(VIDEO) else quote(t.filename) for t in tags[side])
        return [x for x in found if x]

    question, answer = add_players(escape(question), tags), add_players(escape(answer), tags)
    places = places or Places(col)
    conf = places.conf(card.odid or card.did)
    files, missing = files_used(account.user, question, answer)
    place = places.of([card.id])[str(card.id)]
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
        "fields": [list(f) for f in card.note().items()],
        "tags": card.note().tags,
        "soundsQuestion": sounds("q"),
        "soundsAnswer": sounds("a"),
        "buttons": [plain(s) for s in col.sched.describe_next_states(states)],
        # Only used to carry on without a connection
        "files": files,
        "missing": missing,
        "place": place,
        "due": card.due * 1000 if queue == "learn" and card.queue == 1 else 0,
        "next": [step(s) for s in (states.again, states.hard, states.good, states.easy)],
        "steps": {"learn": conf["new"]["delays"], "lapse": conf["lapse"]["delays"]},
        "ints": conf["new"]["ints"][:2],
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
    f"default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; manifest-src 'self'; worker-src 'self';"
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
            data = fn(account, row)
        except Problem as err:
            if err.code == "login":
                sessions.drop("user", account.user)
            raise
    # Outside the lock: a whole collection's list is large.
    res = jsonify(data)
    if len(res.data) > 20_000 and "gzip" in request.headers.get("Accept-Encoding", ""):
        res.data = gzip.compress(res.data, 5)
        res.headers["Content-Encoding"] = "gzip"
        res.headers["Vary"] = "Accept-Encoding"
    return res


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
            if account.denkard.connected:
                account.open()
                account.denkard.send(account.denkard_work())
                account.denkard.disconnect()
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
            "problem": account.sync_error, "media": row[2], "source": SOURCE_URL,
            "settings": account.settings(), "denkard": bool(denkard.URL)}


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


def deck_limits(col: Collection, places: Places, root: int) -> list[dict]:
    """A deck and its subdecks in order, with what each allows per day from tomorrow."""
    rows = []
    for name, deck in sorted(col.decks.deck_and_child_name_ids(root), key=lambda d: d[0].split("::")):
        found = col.decks.get(deck)
        if found["dyn"]:
            rows.append({"id": str(deck), "name": name, "new": 0, "review": 0, "mix": 0, "filtered": True})
            continue
        conf = places.conf(deck)
        own = lambda key, preset: preset if found.get(key) is None else found[key]
        rows.append({"id": str(deck), "name": name, "new": own("newLimit", conf["new"]["perDay"]),
                     "review": own("reviewLimit", conf["rev"]["perDay"]), "mix": conf.get("newMix", 0), "filtered": False})
    return rows


def choose(col: Collection, places: Places, root: int, decks: list[dict], amount, today: list[str]) -> dict[str, list]:
    """The cards to keep for this amount: today's queue first, then by day."""
    ids = ",".join(d["id"] for d in decks)
    order = {d["id"]: i for i, d in enumerate(decks)}
    keep, new = places.of(today), []
    # Learning cards for later today aren't in the queue yet.
    last = places.today + (amount - 1 if isinstance(amount, int) else 0)
    rest = "c.queue >= -3 and c.queue != -1" if amount == "all" else \
        f"c.queue = 1 or (c.queue in (2, 3, -2, -3) and c.type != 0 and c.due <= {last}) or c.type = 0 and c.queue != -1" if amount != "today" else "c.queue = 1"
    rows = [places.row(r) for r in col.db.all(f"{PLACE} where c.did in ({ids}) and ({rest}) order by c.due, c.ord") if str(r[0]) not in keep]
    for row in rows:
        if row[3] == "new":
            new.append(row)
        else:
            keep[row[0]] = row
    new.sort(key=lambda r: order[r[2]])  # sorting keeps cards of one deck in order
    if isinstance(amount, int):
        # Enough new cards for the coming days, counting every deck's own limit.
        parents = {d["id"]: [p["id"] for p in decks if d["name"] == p["name"] or d["name"].startswith(p["name"] + "::")] for d in decks}
        left = {d["id"]: d["new"] * (amount - 1) for d in decks}
        some = []
        for row in new:
            if all(left[p] > 0 for p in parents[row[2]]):
                some.append(row)
                for p in parents[row[2]]:
                    left[p] -= 1
        new = some
    keep.update((r[0], r) for r in new)
    return keep


def queue_today(account: Account, col: Collection, deck: int, force: bool) -> list[str]:
    """The cards Anki would show today in a deck, in its order."""
    before = col.decks.get_current_id()
    if deck != before:
        # Choosing a deck ends undo, so that waits until there's nothing to undo.
        if account.undoable and not force:
            raise Problem(409, "Reviews can still be undone.", "later")
        col.decks.set_current(deck)
    try:
        queued = col.sched.get_queued_cards(fetch_limit=1_000_000)
        return [str(c.card.id) for c in queued.cards]
    finally:
        if deck != before:
            col.decks.set_current(before)
            account.undoable = 0


@app.post("/api/plan")
def plan():
    """Which cards to keep on a device for one deck. The cards themselves come from /api/cards."""
    data = body()
    amount = data.get("amount")
    if amount not in AMOUNTS or isinstance(amount, bool):
        raise Problem(400, "Bad request.")

    def run(account: Account, _row) -> dict:
        col = account.open()
        deck = find_deck(col, data)
        found, places = col.decks.get(deck), Places(col)
        decks = deck_limits(col, places, deck)
        today = queue_today(account, col, deck, bool(data.get("force")))
        cards = list(choose(col, places, deck, decks, "today" if found["dyn"] else amount, today).values())
        kept = {"deck": {"id": str(deck), "name": found["name"], "filtered": bool(found["dyn"])}, "decks": decks, "today": today, "cards": cards,
                "day": places.today, "cutoff": col.sched.day_cutoff * 1000, "ahead": int(col.get_config("collapseTime", 1200)) * 1000,
                "ignore": bool(col.get_config("newCardsIgnoreReviewLimit", False))}
        mark = hashlib.sha256(json.dumps(kept, sort_keys=True).encode()).hexdigest()[:16]
        if data.get("mark") == mark:
            return {"same": True, "time": now_ms()}
        return {**kept, "mark": mark, "time": now_ms()}

    return with_account(run)


@app.post("/api/cards")
def saved_cards():
    """Cards with everything needed to show them, up to 100 at a time."""
    data = body()
    ids = data.get("ids")
    if not isinstance(ids, list) or len(ids) > 100 or not all(isinstance(i, str) and i.isdigit() for i in ids):
        raise Problem(400, "Bad request.")

    def run(account: Account, _row) -> dict:
        col = account.open()
        places, cards = Places(col), []
        for cid, place in places.of(ids).items():
            cards.append(render(account, col.get_card(int(cid)), col._backend.get_scheduling_states(int(cid)), place[3], places))
        return {"cards": cards, "time": now_ms()}

    return with_account(run)


@app.post("/api/sizes")
def sizes():
    """Roughly how much space each amount takes, for one deck or for all of them."""
    data = body()

    def run(account: Account, _row) -> dict:
        col = account.open()
        if data.get("deck"):
            roots = [find_deck(col, data)]
        else:
            roots = [d.id for d in col.decks.all_names_and_ids(skip_empty_default=True) if "::" not in d.name]
        places = Places(col)
        folder, files = MEDIA_ROOT / account.user / "media", {}
        try:
            with os.scandir(folder) as found:
                names = {f.name: f for f in found}
        except OSError:
            names = {}

        def size(name: str) -> int:
            if name not in files:
                files[name] = names[name].stat().st_size if name in names else 0
            return files[name]

        picked = {a: {} for a in AMOUNTS}
        for root in roots:
            decks = deck_limits(col, places, root)
            today = queue_today(account, col, root, True)
            for amount in AMOUNTS:
                picked[amount].update(choose(col, places, root, decks, "today" if col.decks.is_filtered(root) else amount, today))
        notes, wanted = {}, list({int(r[1]) for r in picked["all"].values()} | {int(r[1]) for r in picked["today"].values()})
        for i in range(0, len(wanted), 500):
            for nid, fields in col.db.all(f"select id, flds from notes where id in ({','.join(map(str, wanted[i:i + 500]))})"):
                used = {unquote(html.unescape(next((g for g in m.groups() if g), ""))).strip() for m in FILES.finditer(fields)}
                notes[nid] = (len(fields.encode()), used | {html.unescape(n) for n in SOUNDS.findall(fields)})
        out = []
        for amount in AMOUNTS:
            rows, used, text = picked[amount].values(), set(), 0
            for r in rows:
                length, media = notes.get(int(r[1]), (0, set()))
                text += 3 * length + 2500  # both sides with the note type's template, and the fields
                used |= media
            out.append({"amount": amount, "cards": len(rows), "text": text, "media": sum(map(size, used))})
        return {"sizes": out}

    return with_account(run)


@app.post("/api/stats")
def stats():
    """Reviews on each past day and cards due on each coming day, for the heatmap."""
    body()

    def run(account: Account, _row) -> dict:
        col = account.open()
        cutoff, today = col.sched.day_cutoff, col.sched.today
        done = col.db.all(f"select cast((? - 1 - id / 1000) / {DAY} as int) as ago, count(), sum(time) / 1000 from revlog"
                          " where ease between 1 and 4 and id < ? group by ago", cutoff, cutoff * 1000)
        due = col.db.all("select max(0, (case when odid then odue else due end) - ?) as ahead, count() from cards"
                         " where type = 2 and queue != -1 group by ahead having ahead < 3650", today)
        return {"cutoff": cutoff * 1000, "done": done, "due": due, "time": now_ms()}

    return with_account(run)


@app.post("/api/graphs")
def graphs():
    """The numbers behind Anki's statistics screen, for one deck with its subdecks or for all."""
    data = body()

    def run(account: Account, _row) -> dict:
        col = account.open()
        search = col.build_search_string(SearchNode(deck=col.decks.name(find_deck(col, data)))) if data.get("deck") else ""
        g = col._backend.graphs(search=search, days=0)
        pairs = lambda found: sorted([k, v] for k, v in found.items())
        kinds = ("mature", "young", "learn", "relearn", "filtered")
        by_day = lambda found: [[d, *(getattr(found[d], k) for k in kinds)] for d in sorted(found)]
        spans = ("one_month", "three_months", "one_year", "all_time")
        c, t, kept = g.card_counts.excluding_inactive, g.today, g.true_retention
        return {
            "at": now_ms(), "rollover": g.rollover_hour, "fsrs": g.fsrs,
            "decks": [{"id": str(d.id), "name": d.name} for d in col.decks.all_names_and_ids(skip_empty_default=True)],
            "today": {"answers": t.answer_count, "ms": t.answer_millis, "correct": t.correct_count, "mature": t.mature_count, "matureCorrect": t.mature_correct,
                      "learn": t.learn_count, "review": t.review_count, "relearn": t.relearn_count, "early": t.early_review_count},
            "due": pairs(g.future_due.future_due), "added": pairs(g.added.added), "intervals": pairs(g.intervals.intervals),
            "reviews": by_day(g.reviews.count), "times": by_day(g.reviews.time),
            "cards": {"new": c.newCards, "learn": c.learn, "relearn": c.relearn, "young": c.young, "mature": c.mature, "suspended": c.suspended, "buried": c.buried},
            "retention": {k: [getattr(getattr(kept, f), x) for x in ("young_passed", "young_failed", "mature_passed", "mature_failed")]
                          for k, f in (("today", "today"), ("yesterday", "yesterday"), ("week", "week"), ("month", "month"), ("year", "year"), ("all", "all_time"))},
            "buttons": {s: {k: list(getattr(getattr(g.buttons, s), k)) for k in ("learning", "young", "mature")} for s in spans},
            "hours": {s: [[h.total, h.correct] for h in getattr(g.hours, s)] for s in spans},
            "eases": {"rows": pairs(g.eases.eases), "average": g.eases.average}, "difficulty": {"rows": pairs(g.difficulty.eases), "average": g.difficulty.average},
            "recall": {"rows": pairs(g.retrievability.retrievability), "average": g.retrievability.average, "known": g.retrievability.sum_by_card},
        }

    return with_account(run)


@app.post("/api/settings")
def save_settings():
    data = body()
    wanted = data.get("settings")
    if not isinstance(wanted, dict) or not wanted or not all(k in CHOICES and any(v == c and type(v) is type(c) for c in CHOICES[k]) for k, v in wanted.items()):
        raise Problem(400, "Bad request.")

    def run(account: Account, _row) -> dict:
        col, old = account.open(), account.settings()
        new = {**old, **wanted}
        if new != old:
            col.set_config(SETTINGS, new)
            changed(account, undoable=False)
        return {"settings": account.settings()}

    res = with_account(run)
    if wanted.get("denkard") is False:
        row = current()
        accounts.get(row[0], row[1]).denkard.disconnect()  # off means nothing more is sent
    return res


@app.post("/api/denkard")
def denkard_games():
    """The Denkard Games card. Everything that waits for denkard.ca happens outside the collection's lock."""
    data = body()
    action = data.get("action", "show")
    row = current()
    account = accounts.get(row[0], row[1])
    games = account.denkard
    with account.lock:
        account.open()
        if not account.settings()["denkard"]:
            raise Problem(409, "Turn on the Denkard leaderboard in Settings first.", "off")
        work = account.denkard_work() if action == "show" else None
        times = games.times(account.col) if account.settings()["points"] and games.connected else {}
    if not denkard.busy.acquire(timeout=5):
        raise Problem(503, "Denkard Games is busy. Try again in a moment.", "denkard")
    try:
        if action == "connect":
            return jsonify(games.start())
        if action == "poll":
            return jsonify(status=games.poll())
        if action == "disconnect":
            games.disconnect()
        elif action == "seen":
            games.acknowledge(number(data, "id", 0, 2**53))
        elif action != "show":
            raise Problem(400, "Bad request.")
        games.send(work)
        return jsonify({**games.show(), **times})
    except denkard.Refused as err:
        raise Problem(503, "Too many people are connecting right now. Try again in a few minutes." if err.status == 429
                      else "Can't reach denkard.ca right now. Try again in a few minutes.", "denkard") from err
    finally:
        denkard.busy.release()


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
        account.open()
        kept, skipped = account.replay(answers)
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
        place = Places(col).of([card.id])[str(card.id)] if card.queue >= 0 else None
        return {**next_card(account), "back": back, "place": place}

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


# Actions on cards, shared by reviewing, browsing and changes made without a connection
# ---------------------------------------------------------------------------

ON_NOTES = ("mark", "unmark", "bury-note", "suspend-note", "delete", "tags")
WAITS = ("flag", "mark", "unmark", "bury-card", "bury-note", "suspend-card", "suspend-note")  # allowed offline


def card_ids(data: dict) -> list[int]:
    ids = data.get("cards")
    if not isinstance(ids, list) or not 0 < len(ids) <= 20_000 or not all(isinstance(i, str) and i.isdigit() and len(i) < 19 for i in ids):
        raise Problem(400, "Bad request.")
    return [int(i) for i in ids]


def apply(col: Collection, action, ids: list[int], value) -> bool:
    """Runs one action on some cards, or on their notes. Says whether anything changed."""
    ids = [i for n in range(0, len(ids), 500) for i in col.db.list(f"select id from cards where id in ({','.join(map(str, ids[n:n + 500]))})")]
    if not ids:
        raise Problem(404, "That card was deleted on another device.", "gone")
    notes = list({i for n in range(0, len(ids), 500) for i in col.db.list(f"select nid from cards where id in ({','.join(map(str, ids[n:n + 500]))})")}) if action in ON_NOTES else []
    sched, before = col.sched, col.mod
    if action == "flag":
        col.set_user_flag_for_cards(number({"value": value}, "value", 0, 7), ids)
    elif action == "mark":
        col.tags.bulk_add(notes, "marked")
    elif action == "unmark":
        col.tags.bulk_remove(notes, "marked")
    elif action == "bury-card":
        sched.bury_cards(ids)
    elif action == "bury-note":
        sched.bury_notes(notes)
    elif action == "unbury":
        sched.unbury_cards(ids)
    elif action == "suspend-card":
        sched.suspend_cards(ids)
    elif action == "suspend-note":
        sched.suspend_notes(notes)
    elif action == "unsuspend":
        sched.unsuspend_cards(ids)
    elif action == "reset":
        sched.schedule_cards_as_new(ids, restore_position=True, reset_counts=False)
    elif action == "due":
        if not re.fullmatch(r"\d{1,4}(-\d{1,4})?!?", str(value)):
            raise Problem(400, "Enter a number of days like 3, or a range like 3-7.")
        sched.set_due_date(ids, str(value))
    elif action == "move":
        deck = find_deck(col, {"deck": value})
        if col.decks.is_filtered(deck):
            raise Problem(400, "Cards can't be moved into a study deck.")
        col.set_deck(ids, deck)
    elif action == "delete":
        col.remove_notes(notes)
    elif action == "tags":
        add, remove = (str((value or {}).get(k, "")).strip() for k in ("add", "remove")) if isinstance(value, dict) else ("", "")
        if not add and not remove:
            raise Problem(400, "Type at least one tag.")
        # Two steps in Anki, joined so that one undo takes back both.
        step = col.add_custom_undo_entry("Tags")
        if add:
            col.tags.bulk_add(notes, add)
        if remove:
            col.tags.bulk_remove(notes, remove)
        col.merge_undo_entries(step)
        if col.mod == before:
            col.undo()  # unlike Anki's own steps, a joined one is kept even if it's empty
            return False
    else:
        raise Problem(400, "Bad request.")
    # Anki keeps no undo step if nothing changed. Counting one would undo something older.
    return col.mod != before


@app.post("/api/act")
def act():
    """Everything in the More menu that changes the card being studied."""
    data = body()
    action = data.get("action")

    def run(account: Account, _row) -> dict:
        col = account.open()
        card = card_on_screen(col, data)
        if not card:
            return {**next_card(account), "changed": True}
        if apply(col, action, [card.id], data.get("value")):
            changed(account)
        if action in ("flag", "mark", "unmark"):
            card = col.get_card(card.id)
            return {"flag": card.user_flag(), "marked": card.note().has_tag("marked"), "undo": account.undoable > 0}
        return next_card(account)

    return with_account(run)


@app.post("/api/change")
def change():
    """The same actions on any cards, for the browser."""
    request.max_content_length = 1024 * 1024
    data = body()
    ids = card_ids(data)

    def run(account: Account, _row) -> dict:
        done = apply(account.open(), data.get("action"), ids, data.get("value"))
        if done:
            changed(account)
        return {"undo": done}

    return with_account(run)


def merge_edit(col: Collection, data: dict) -> bool:
    """An edit made without a connection. Fields that were also changed elsewhere are never overwritten."""
    fields, tags = data.get("fields"), [data.get(k) for k in ("add", "remove")]
    if not str(data.get("note", "")).isdigit() or not isinstance(fields, dict) or not all(isinstance(t, list) and all(isinstance(x, str) for x in t) for t in tags) \
            or not all(isinstance(v, list) and len(v) == 2 and all(isinstance(x, str) for x in v) for v in fields.values()):
        raise Problem(400, "Bad request.")
    try:
        note = col.get_note(int(data["note"]))
    except NotFoundError as err:
        raise Problem(404, "This note was deleted on another device.") from err
    same = lambda a, b: unicodedata.normalize("NFC", a) == unicodedata.normalize("NFC", b)
    old = (list(note.fields), list(note.tags))
    for name, (was, new) in fields.items():
        if name not in note:
            raise Problem(409, f"The field {name} is no longer there.")
        if not same(note[name], new):
            if not same(note[name], was):
                raise Problem(409, f"{name} was also changed on another device, and that version was kept.")
            note[name] = new
    if not note.fields[0].strip():
        raise Problem(400, "The first field can't be empty.")
    gone = {t.lower() for t in tags[1]}
    kept = [t for t in note.tags if t.lower() not in gone]
    note.tags = kept + [t for t in tags[0] if t.lower() not in {k.lower() for k in kept}]
    if (list(note.fields), list(note.tags)) == old:
        return False
    col.update_note(note)
    return True


@app.post("/api/changes")
def late_changes():
    """Changes made without a connection, in order. Each can be sent twice without harm."""
    request.max_content_length = 8 * 1024 * 1024
    data = body()
    wanted = data.get("changes")
    if not isinstance(wanted, list) or len(wanted) > 100 or not all(isinstance(c, dict) and type(c.get("at")) is int for c in wanted):
        raise Problem(400, "Bad request.")

    def run(account: Account, _row) -> dict:
        col, results, done = account.open(), [], 0
        for c in wanted:
            try:
                if c.get("action") == "edit":
                    done += merge_edit(col, c)
                elif c.get("action") not in WAITS:
                    raise Problem(400, "Bad request.")
                # Burying lasts until the next day, so an older one is over.
                elif not str(c["action"]).startswith("bury") or c["at"] // 1000 >= col.sched.day_cutoff - DAY:
                    done += apply(col, c["action"], card_ids(c), c.get("value"))
                results.append(None)
            except Problem as err:
                results.append(err.message)
            except AnkiException:
                log.exception("late change for %s", account.user)
                results.append("Anki couldn't make this change.")
        if done:
            account.set_unsynced(account.unsynced + done)
            account.undoable = 0
        return {"problems": results}

    return with_account(run)


# Browsing
# ---------------------------------------------------------------------------

STATES = {"": "", "new": "is:new", "learn": "is:learn", "due": "is:due", "review": "is:review -is:learn", "suspended": "is:suspended", "buried": "is:buried",
          "flagged": "-flag:0", "marked": "tag:marked", "added": "added:7", "forgot": "rated:7:1"}
SORTS = {"new": "n.id desc, c.ord", "old": "n.id, c.ord", "text": "n.sfld collate nocase, c.ord", "due": None}
CLOZES = re.compile(r"\{\{c\d+::(.*?)(?:::.*?)?\}\}", re.S)


def card_rows(col: Collection, ids: list[int]) -> list[dict]:
    """What the browser's list shows for some cards, in the order asked for."""
    found, today, types = {}, col.sched.today, {}
    sql = ("select c.id, c.nid, c.did, c.ord, c.type, c.queue, case when c.odid then c.odue else c.due end, c.flags, n.mid, n.sfld, n.tags"
           " from cards c join notes n on n.id = c.nid where c.id in")
    for n in range(0, len(ids), 500):
        for cid, nid, did, ord_, kind, queue, due, flags, mid, text, tags in col.db.all(f"{sql} ({','.join(map(str, ids[n:n + 500]))})"):
            if mid not in types:
                types[mid] = col.models.get(mid)
            model = types[mid]
            name = f"Cloze {ord_ + 1}" if model["type"] == CLOZE else model["tmpls"][ord_]["name"] if len(model["tmpls"]) > 1 else ""
            state = "suspended" if queue == -1 else "buried" if queue in (-2, -3) else ("new", "learn", "review", "learn")[kind]
            found[cid] = {"id": str(cid), "note": str(nid), "text": CLOZES.sub(r"\1", str(text)).strip()[:200], "deck": col.decks.name(did), "kind": name,
                          "state": state, "days": due - today if kind == 2 else None, "flag": flags & 7, "marked": " marked " in tags.lower()}
    return [found[i] for i in ids if i in found]


@app.post("/api/browse")
def browse():
    """Cards that match a search, in Anki's own search language."""
    data = body()
    state, sort = data.get("state", ""), data.get("sort", "new")
    if state not in STATES or sort not in SORTS:
        raise Problem(400, "Bad request.")

    def run(account: Account, _row) -> dict:
        col = account.open()
        parts = [SearchNode(parsable_text=t) for t in (str(data.get("text", "")).strip()[:1000], STATES[state]) if t]
        if data.get("deck"):
            parts.append(SearchNode(deck=col.decks.name(find_deck(col, data))))
        try:
            order = SORTS[sort] or col.get_browser_column("cardDue")
            ids = list(col.find_cards(col.build_search_string(*parts) if parts else "", order=order))
        except SearchError as err:
            raise Problem(400, plain(str(err)).replace("`", "'"), "search") from err
        if data.get("ids"):
            return {"ids": [str(i) for i in ids[:20_000]]}
        start = number({"from": 0, **data}, "from", 0, 10**7)
        return {"total": len(ids), "rows": card_rows(col, ids[start:start + number({"count": 50, **data}, "count", 1, 1000)])}

    return with_account(run)


def chosen_card(col: Collection, data: dict):
    """The card a box is about: any card from the browser, or else the one being studied."""
    if not data.get("browse"):
        return card_on_screen(col, data)
    try:
        return col.get_card(int(str(data.get("card"))))
    except (NotFoundError, ValueError) as err:
        raise Problem(404, "That card was deleted on another device.", "gone") from err


@app.post("/api/note")
def note_fields():
    data = body()

    def run(account: Account, _row) -> dict:
        col = account.open()
        card = chosen_card(col, data)
        if not card:
            return {**next_card(account), "changed": True}
        note = card.note()
        return {"mod": note.mod, "cloze": note.note_type()["type"] == CLOZE, "tags": " ".join(note.tags), "fields": [{"name": k, "value": v} for k, v in note.items()]}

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
        card = chosen_card(col, data)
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
        return {"undo": list(note.fields) != old[0] or list(note.tags) != old[1]} if data.get("browse") else next_card(account)

    return with_account(run)


# Adding notes
# ---------------------------------------------------------------------------

CLOZE, IMAGE_OCCLUSION = 1, 6  # numbers Anki uses in note types
EMPTY_FIRST, SAME_FIRST = 1, 2  # results of Note.fields_check()


@app.post("/api/adding")
def adding():
    """The note types, decks and tags to choose from."""
    body()

    def run(account: Account, _row) -> dict:
        col = account.open()
        types = [col.models.get(t.id) for t in col.models.all_names_and_ids()]
        # Image occlusion needs its own drawing tool, so it isn't offered.
        types = [{"id": str(t["id"]), "name": t["name"], "cloze": t["type"] == CLOZE, "fields": [f["name"] for f in t["flds"]]}
                 for t in types if t.get("originalStockKind") != IMAGE_OCCLUSION]
        usual = col.defaults_for_adding(current_review_card=None)
        kind = str(usual.notetype_id)
        return {"types": types, "decks": [{"id": str(d.id), "name": d.name} for d in col.decks.all_names_and_ids(include_filtered=False)],
                "all": [{"id": str(d.id), "name": d.name, "filtered": col.decks.is_filtered(d.id)} for d in col.decks.all_names_and_ids()],
                "type": kind if any(t["id"] == kind for t in types) else types[0]["id"], "deck": str(usual.deck_id), "tags": col.tags.all()[:5000]}

    return with_account(run)


def find_type(col: Collection, data: dict) -> dict:
    kind = str(data.get("type", ""))
    found = col.models.get(int(kind)) if kind.isdigit() else None
    if not found:
        raise Problem(409, "That note type is no longer there. Choose another.", "add")
    return found


@app.post("/api/add-check")
def add_check():
    """Whether another note of this type already has the same first field."""
    request.max_content_length = 1024 * 1024
    data = body()

    def run(account: Account, _row) -> dict:
        col = account.open()
        note = col.new_note(find_type(col, data))
        note.fields[0] = str(data.get("text", ""))
        return {"same": note.fields_check() == SAME_FIRST}

    return with_account(run)


@app.post("/api/add")
def add_note():
    """Adds a note. The page chooses its id, so a note that's sent again isn't added twice."""
    request.max_content_length = 1024 * 1024
    data = body()
    ident, fields, tags = data.get("id"), data.get("fields"), data.get("tags")
    if not isinstance(ident, str) or not re.fullmatch(r"web[0-9a-f]{24}", ident) or not isinstance(tags, str) \
            or not isinstance(fields, list) or not all(isinstance(f, str) for f in fields):
        raise Problem(400, "Bad request.", "add")

    def run(account: Account, _row) -> dict:
        col = account.open()
        before = col.db.scalar("select id from notes where guid = ?", ident)
        if before:
            return {"cards": col.db.scalar("select count() from cards where nid = ?", before)}
        kind, deck = find_type(col, data), str(data.get("deck", ""))
        found = col.decks.get(int(deck), default=False) if deck.isdigit() else None
        if not found or found["dyn"]:
            raise Problem(409, "That deck is no longer there. Choose another.", "add")
        if len(fields) != len(kind["flds"]):
            raise Problem(409, "This note type's fields have changed. Close this box, open it again, and check your text.", "add")
        note = col.new_note(kind)
        note.guid, note.fields = ident, list(fields)
        note.set_tags_from_str(tags)
        if note.fields_check() == EMPTY_FIRST:
            raise Problem(400, "The first field can't be empty.", "add")
        if kind["type"] == CLOZE and not note.cloze_numbers_in_fields():
            raise Problem(400, "This note type needs at least one cloze deletion.", "add")
        col.add_note(note, int(deck))
        changed(account, undoable=False)
        return {"cards": len(note.card_ids())}

    return with_account(run)


PICTURE = re.compile(r"paste-([0-9a-f]{40})\.(jpg|png|gif)")
STARTS = {"jpg": b"\xff\xd8\xff", "png": b"\x89PNG\r\n\x1a\n", "gif": b"GIF8"}


def zstd_stored(data: bytes) -> bytes:
    """A zstd file without compression, because pictures are compressed already."""
    parts = [data[i:i + 131072] for i in range(0, len(data), 131072)]
    return b"\x28\xb5\x2f\xfd\x00\x58" + b"".join(((len(p) << 3) | (i == len(parts) - 1)).to_bytes(3, "little") + p for i, p in enumerate(parts))


def upload_media(hkey: str, name: str, data: bytes) -> None:
    """Gives the sync server one file, as a syncing device does. This never downloads or changes others."""
    pack = io.BytesIO()
    with zipfile.ZipFile(pack, "w") as z:
        z.writestr("_meta", json.dumps([[name, "0"]]))
        z.writestr("0", data)
    req = urllib.request.Request(SYNC_URL + "msync/uploadChanges", data=zstd_stored(pack.getvalue()), headers={
        "anki-sync": json.dumps({"v": 11, "k": hkey, "c": "anki,web-reviewer", "s": secrets.token_hex(4)}), "Content-Type": "application/octet-stream"})
    try:
        urllib.request.urlopen(req, timeout=60).close()
    except urllib.error.HTTPError as err:
        if err.code == 403:
            raise Problem(401, "Your sync password has changed. Please log in again.", "login") from err
        log.warning("picture upload: %s", err)
        raise Problem(503, "The sync server didn't take the picture. Try again in a few minutes.", "sync") from err
    except OSError as err:
        raise Problem(503, "Can't reach the sync server right now. Try again in a few minutes.", "sync") from err


@app.post("/api/picture")
def picture():
    """Stores a picture for a note. Its name is made from its contents, so it can't replace another."""
    request.max_content_length = 12 * 1024 * 1024
    data = body()
    row = current()
    name = str(data.get("name", ""))
    match = PICTURE.fullmatch(name)
    try:
        content = base64.b64decode(str(data.get("data", "")), validate=True)
    except ValueError as err:
        raise Problem(400, "Bad request.") from err
    if not match or not content.startswith(STARTS[match[2]]) or hashlib.sha1(content).hexdigest() != match[1]:
        raise Problem(400, "That isn't a picture this site can use.")
    path = MEDIA_ROOT / row[0] / "media" / name
    there = lambda: path.is_file() and path.stat().st_size == len(content)
    if not there():
        upload_media(row[1], name, content)
        if not there():
            log.warning("picture uploaded for %s, but it isn't in %s", row[0], path.parent)
            raise Problem(503, "The picture didn't arrive. Try again in a few minutes.", "sync")
    return jsonify(ok=True)


@app.post("/api/info")
def card_info():
    data = body()

    def run(account: Account, _row) -> dict:
        col = account.open()
        card = chosen_card(col, data)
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


# Deck options
# ---------------------------------------------------------------------------

# What the page may change: Anki's name for it, its kind, and the lowest and highest Anki takes.
# Anki doesn't refuse a value outside these. It quietly goes back to its default.
OPTIONS = {
    "newPerDay": ("new_per_day", int, 0, 9999), "reviewsPerDay": ("reviews_per_day", int, 0, 9999),
    "learnSteps": ("learn_steps", "steps", 0, 0), "relearnSteps": ("relearn_steps", "steps", 0, 0),
    "graduating": ("graduating_interval_good", int, 1, 36500), "easyInterval": ("graduating_interval_easy", int, 1, 36500),
    "gather": ("new_card_gather_priority", "NEW_CARD_GATHER_PRIORITY_", 0, 0), "sort": ("new_card_sort_order", "NEW_CARD_SORT_ORDER_", 0, 0),
    "minInterval": ("minimum_lapse_interval", int, 1, 36500), "newInterval": ("lapse_multiplier", float, 0, 1),
    "leeches": ("leech_threshold", int, 1, 9999), "leechAction": ("leech_action", "LEECH_ACTION_", 0, 0),
    "reviewOrder": ("review_order", "REVIEW_CARD_ORDER_", 0, 0), "newMix": ("new_mix", "REVIEW_MIX_", 0, 0), "learnMix": ("interday_learning_mix", "REVIEW_MIX_", 0, 0),
    "buryNew": ("bury_new", bool, 0, 0), "buryReviews": ("bury_reviews", bool, 0, 0), "buryLearning": ("bury_interday_learning", bool, 0, 0),
    "retention": ("desired_retention", float, 0.7, 0.99), "maxInterval": ("maximum_review_interval", int, 1, 36500),
    "ease": ("initial_ease", float, 1.31, 5), "easyBonus": ("easy_multiplier", float, 1, 5),
    "modifier": ("interval_multiplier", float, 0.5, 2), "hardInterval": ("hard_multiplier", float, 0.5, 1.3),
    "noAutoplay": ("disable_autoplay", bool, 0, 0),
}
STEP = {"s": 1 / 60, "m": 1, "h": 60, "d": 1440}
Preset = deck_config_pb2.DeckConfig


def steps_text(steps) -> str:
    """Steps as Anki writes them: 1m 10m 1d."""
    def one(minutes: float) -> str:
        seconds = round(minutes * 60)
        for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
            if seconds and seconds % size == 0:
                return f"{seconds // size}{unit}"
        return f"{seconds}s"
    return " ".join(one(s) for s in steps)


def read_steps(text) -> list[float]:
    found = [re.fullmatch(r"(\d{1,5}(?:\.\d{1,3})?)([smhd]?)", w) for w in str(text).lower().replace(",", " ").split()]
    steps = [float(m[1]) * STEP[m[2] or "m"] for m in found if m]
    if len(steps) != len(found) or len(steps) > 30 or not all(1 / 60 <= s <= 1440 * 9999 for s in steps):
        raise Problem(400, "Write steps like 1m 10m 1d, with s, m, h or d after each number.")
    return steps


def option(config, name: str):
    field, kind, _low, _high = OPTIONS[name]
    value = getattr(config, field)
    if kind == "steps":
        return steps_text(value)
    if isinstance(kind, str):
        return config.DESCRIPTOR.fields_by_name[field].enum_type.values_by_number[value].name.removeprefix(kind)
    return round(value, 4) if kind is float else value


def set_option(config, name: str, value) -> None:
    if name not in OPTIONS:
        raise Problem(400, "Bad request.")
    field, kind, low, high = OPTIONS[name]
    if kind == "steps":
        del getattr(config, field)[:]
        getattr(config, field).extend(read_steps(value))
        return
    if isinstance(kind, str):
        names = config.DESCRIPTOR.fields_by_name[field].enum_type.values_by_name
        if f"{kind}{value}" not in names:
            raise Problem(400, "Bad request.")
        value = names[f"{kind}{value}"].number
    elif kind is bool:
        if not isinstance(value, bool):
            raise Problem(400, "Bad request.")
    elif kind is int:
        value = number({name: value}, name, low, high)
    elif isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise Problem(400, "Enter a percentage from 70 to 99." if name == "retention" else f"Enter a number from {low} to {high}.")
    setattr(config, field, value)


LIMITS = {"new": ("new", None), "review": ("review", None), "newToday": ("new_today", "new_today_active"), "reviewToday": ("review_today", "review_today_active")}


def normal_deck(col: Collection, data: dict) -> int:
    deck = find_deck(col, data)
    if col.decks.is_filtered(deck):
        raise Problem(400, "Study decks don't have these options.")
    return deck


@app.post("/api/options")
def deck_options():
    data = body()

    def run(account: Account, _row) -> dict:
        col = account.open()
        deck = normal_deck(col, data)
        found = col.decks.get_deck_configs_for_update(deck)
        limits = found.current_deck.limits
        return {
            "preset": str(found.current_deck.config_id),
            "presets": [{"id": str(p.config.id), "name": p.config.name, "uses": p.use_count, "values": {k: option(p.config.config, k) for k in OPTIONS}} for p in found.all_config],
            # A limit for today only is over tomorrow, though Anki still remembers its number.
            "limits": {k: getattr(limits, f) if limits.HasField(f) and (not live or getattr(limits, live)) else None for k, (f, live) in LIMITS.items()},
            "ranges": {k: [low, high] for k, (_f, kind, low, high) in OPTIONS.items() if kind in (int, float)},
            "fsrs": found.fsrs, "all": {"ignoreReview": found.new_cards_ignore_review_limit, "fromTop": found.apply_all_parent_limits},
            "children": len(col.decks.deck_and_child_ids(deck)) > 1,
        }

    return with_account(run)


@app.post("/api/save-options")
def save_options():
    """Saves only what was changed, on top of the options as they are now."""
    data = body()
    values, wanted, whole, name = data.get("values"), data.get("limits"), data.get("all"), data.get("name")
    if not all(isinstance(x, dict) for x in (values, wanted, whole)) or not set(wanted) <= set(LIMITS) or not set(whole) <= {"ignoreReview", "fromTop"} \
            or not all(isinstance(v, bool) for v in whole.values()) or not (name is None or isinstance(name, str) and 0 < len(name.strip()) <= 100):
        raise Problem(400, "Bad request.")

    def run(account: Account, row) -> dict:
        col = account.open()
        deck = normal_deck(col, data)
        found = col.decks.get_deck_configs_for_update(deck)
        preset = next((p.config for p in found.all_config if str(p.config.id) == data.get("preset")), None)
        if not preset:
            raise Problem(409, "That preset was deleted on another device. Close this and open the options again.")
        if name is not None:
            if any(p.config.name.lower() == name.strip().lower() for p in found.all_config):
                raise Problem(400, "Another preset already has that name.")
            preset = Preset(name=name.strip(), config=preset.config)
        for key, value in values.items():
            set_option(preset.config, key, value)
        limits = found.current_deck.limits
        for field, live in LIMITS.values():
            if live and not getattr(limits, live):
                limits.ClearField(field)  # sending back an old day's number would start it again
        for key, value in wanted.items():
            field, live = LIMITS[key]
            if value is None:
                limits.ClearField(field)
            else:
                setattr(limits, field, number(wanted, key, 0, 9999))
            if live:
                setattr(limits, live, value is not None)
        children = data.get("children") is True
        col.decks.update_deck_configs(UpdateDeckConfigs(
            target_deck_id=deck, configs=[preset], limits=limits, card_state_customizer=found.card_state_customizer,
            mode=deck_config_pb2.UPDATE_DECK_CONFIGS_MODE_APPLY_TO_CHILDREN if children else deck_config_pb2.UPDATE_DECK_CONFIGS_MODE_NORMAL,
            new_cards_ignore_review_limit=whole.get("ignoreReview", found.new_cards_ignore_review_limit), apply_all_parent_limits=whole.get("fromTop", found.apply_all_parent_limits),
            fsrs=found.fsrs, fsrs_health_check=found.fsrs_health_check, fsrs_reschedule=False))
        changed(account, undoable=False)
        return deck_list(account, row)

    return with_account(run)


@app.post("/api/undo")
def undo():
    data = body()

    def run(account: Account, _row) -> dict:
        col = account.open()
        if account.undoable < 1:
            raise Problem(409, "That has already synced, so it can't be undone here.", "undo")
        col.undo()
        account.undoable -= 1
        account.last_nonce = ""
        account.set_unsynced(max(account.unsynced - 1, 1))
        return {} if data.get("browse") else next_card(account)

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
EDITOR = (HERE / "static" / "editor.html").read_bytes()
# Fields can hold anyone's HTML. In the editor only its own script may run, and nothing can be sent.
EDITOR_CSP = (
    "sandbox allow-scripts; default-src 'none'; script-src 'sha256-" + base64.b64encode(hashlib.sha256(re.search(rb"<script>(.*?)</script>", EDITOR, re.S)[1]).digest()).decode()
    + f"'; style-src 'unsafe-inline'; img-src {PUBLIC_URL} data: blob:; form-action 'none'; base-uri {PUBLIC_URL}; frame-ancestors {PUBLIC_URL}"
)
SHELL = ("app.css", "offline.js", "heatmap.js", "games.js", "settings.js", "app.js", "editor.js", "add.js", "browse.js", "options.js", "stats.js", "speech.js", "points.js", "manifest.webmanifest", "icon.png")
VERSION = hashlib.sha256(FRAME + EDITOR + b"".join((HERE / "static" / n).read_bytes() for n in (*SHELL, "index.html", "sw.js"))).hexdigest()[:12]
INDEX = re.sub(r'(/static/[\w.]+)"', rf'\1?v={VERSION}"', (HERE / "static" / "index.html").read_text("utf-8")).encode()
WORKER = (HERE / "static" / "sw.js").read_text("utf-8").replace("[[VERSION]]", VERSION).replace(
    "[[SHELL]]", json.dumps(["/", f"/frame?v={VERSION}", f"/editor?v={VERSION}", *(f"/static/{n}?v={VERSION}" for n in SHELL)])).encode()
ZIPPED = {id(data): gzip.compress(data, 9) for data in (FRAME, EDITOR, INDEX, WORKER)}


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


@app.get("/editor")
def editor():
    return built(EDITOR, "text/html; charset=utf-8", EDITOR_CSP)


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
