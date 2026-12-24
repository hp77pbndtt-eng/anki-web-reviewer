# Denkard Games for the web reviewer: connects one person to denkard.ca, sends when they
# reviewed, and fetches the leaderboards. The server there works out every point and ignores
# reviews it already has, so this can be used next to the Denkard Games add-on.
# License: GNU AGPL v3 or later.
from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

URL = os.environ.get("DENKARD_URL", "https://denkard.ca").rstrip("/")  # empty turns the feature off
TIMEOUT = 10
HOUR = 3_600_000
RESCAN = 14 * 24 * HOUR  # offline reviews and other devices arrive late, with their original times
BATCH = 5000
HISTORY = 20_000
MOST_HOURS = 50_000
FRESH = 60  # seconds before the leaderboards are fetched again

log = logging.getLogger("review.denkard")
REAL = "ease > 0 and type in (0, 1, 2, 3)"  # not manual changes to a card's schedule
busy = threading.BoundedSemaphore(4)  # so a slow denkard.ca can't use up every web thread


class Refused(Exception):
    """A failed request. status is None if there was no usable reply."""

    def __init__(self, status: int | None, body: object) -> None:
        super().__init__(f"HTTP {status}")
        self.status, self.body = status, body if isinstance(body, dict) else {}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args):
        return None  # following one could hand the token to another site


opener = urllib.request.build_opener(NoRedirect)


def call(method: str, path: str, token: str = "", data: object = None) -> dict:
    headers = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "AnkiWebReviewer/1.0"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = None if data is None else json.dumps(data).encode()
    try:
        with opener.open(urllib.request.Request(f"{URL}/api/games/{path}", body, headers, method=method), timeout=TIMEOUT) as res:
            reply = json.loads(res.read(5_000_000))
    except urllib.error.HTTPError as err:
        try:
            reply = json.loads(err.read(100_000))
        except (ValueError, OSError):
            reply = None
        raise Refused(err.code, reply) from None
    except (OSError, ValueError) as err:
        log.info("no reply from %s: %s", path, err)
        raise Refused(None, None) from None
    if not isinstance(reply, dict):
        raise Refused(None, None)
    return reply


def by_hour(ids) -> dict[str, int]:
    counts: dict[str, int] = {}
    for i in ids:
        counts[str(i // HOUR)] = counts.get(str(i // HOUR), 0) + 1
    return counts


def to_send(ids: list[int], mark: int, sent: dict[str, int]) -> list[int]:
    """Everything after the newest review sent, and every hour before it that has grown since."""
    grown = {h for h, n in by_hour(i for i in ids if i <= mark).items() if n > sent.get(h, 0)}
    return [i for i in ids if i > mark or str(i // HOUR) in grown]


class Denkard:
    """One person's connection. It's kept in their folder, so logging out deletes it too."""

    def __init__(self, folder: Path) -> None:
        self.path = folder / "denkard.json"
        self.lock = threading.Lock()  # one conversation with denkard.ca at a time
        self.pairing: dict | None = None
        self.board: dict | None = None
        self.fetched = 0.0
        self.problem = ""

    def load(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}

    def store(self, state: dict) -> None:
        if not self.path.parent.exists():
            return  # logged out meanwhile
        part = self.path.with_suffix(".part")
        with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            json.dump(state, f)
        os.replace(part, self.path)

    @property
    def connected(self) -> bool:
        return bool(self.load().get("token"))

    # Connecting: the person types a code on denkard.ca, and this asks whether they have.

    def start(self) -> dict:
        reply = call("POST", "pair/start", data={"device": "Anki web reviewer"})
        code, secret, url = (str(reply.get(k) or "") for k in ("code", "secret", "verify_url"))
        if not code or not secret:
            raise Refused(None, None)
        if not url.startswith(URL + "/"):
            url = f"{URL}/games/connect"
        wait = reply.get("interval")
        self.pairing = {"code": code, "secret": secret}
        return {"code": code, "url": url, "wait": min(max(wait if isinstance(wait, int) else 3, 2), 10)}

    def poll(self) -> str:
        """'pending', 'connected', 'denied' or 'expired'."""
        pairing = self.pairing
        if not pairing:
            return "connected" if self.connected else "expired"
        with self.lock:
            if self.pairing is not pairing:
                return "connected" if self.connected else "expired"
            reply = call("POST", "pair/poll", data={"secret": pairing["secret"]})
            status, token = reply.get("status"), reply.get("api_token")
            if status == "approved" and isinstance(token, str) and token:
                # Reviews count from now on. Older ones only count as days studied.
                self.store({"token": token, "floor": int(time.time() * 1000), "mark": 0, "sent": {}, "history": False, "counts": False})
                self.board, self.fetched, self.problem, self.pairing = None, 0.0, "", None
                return "connected"
            if status in ("denied", "expired"):
                self.pairing = None
                return status
            return "pending"

    def disconnect(self) -> None:
        self.pairing = None
        with self.lock:
            token = self.load().get("token")
            self.path.unlink(missing_ok=True)
            self.board, self.fetched, self.problem = None, 0.0, ""
        if token:
            try:
                call("POST", "disconnect", token, {})
            except Refused as err:
                log.info("disconnecting: %s", err)  # it can still be removed on denkard.ca

    # Sending reviews

    def read(self, col) -> dict | None:
        """What to send. The caller must hold the collection's lock."""
        state = self.load()
        if not state.get("token") or state.get("paused"):
            return None
        now, floor = int(time.time() * 1000), state["floor"]
        since = max(floor, min(state["mark"], now - RESCAN))
        ids = col.db.list(f"select id from revlog where id > ? and id <= ? and {REAL} order by id", since, now + 300_000)
        past = None
        if not state["history"] or not state["counts"]:
            past = [[int(h) * HOUR, n, m] for h, n, m in col.db.all(
                f"select id / {HOUR}, count(), count(distinct id / 60000) from revlog where id < ? and {REAL} group by 1 order by 1", floor)][-MOST_HOURS:]
        due = sum(d.review_count + d.learn_count for d in col.sched.deck_due_tree().children)
        return {"token": state["token"], "ids": ids, "past": past, "due": due}

    def times(self, col) -> dict:
        """When today's reviews were made, for the points shown while reviewing. The page picks out
        denkard.ca's own day. The caller must hold the collection's lock."""
        now = int(time.time() * 1000)
        since = max(self.load().get("floor", now), now - 25 * HOUR)
        return {"times": col.db.list(f"select id from revlog where id > ? and {REAL} order by id", since), "read": now}

    def send(self, work: dict | None) -> bool:
        """Sends what read() found. Returns whether anything new was sent."""
        if not work:
            return False
        with self.lock:
            state = self.load()
            if state.get("token") != work["token"]:
                return False
            token, sent_any = state["token"], False
            try:
                if work["past"] is not None and not state["history"]:
                    hours = [h[0] for h in work["past"]]
                    for i in range(0, len(hours), HISTORY):
                        call("POST", "streak-history", token, {"hours": hours[i:i + HISTORY]})
                    state["history"] = True
                    self.store(state)
                if work["past"] is not None and not state["counts"]:
                    try:
                        if work["past"]:
                            call("POST", "history-counts", token, {"hours": work["past"]})
                        state["counts"] = True
                    except Refused as err:
                        if err.status in (401, 403):
                            raise
                        state["counts"] = err.status == 400  # only for the year in review, so it never holds up reviews
                ids = to_send(work["ids"], state["mark"], state["sent"])
                for i in range(0, len(ids), BATCH):
                    part = ids[i:i + BATCH]
                    call("POST", "submit", token, {"reviews": [{"timestamp": t} for t in part], "due_left": work["due"], **({"caught_up": True} if not work["due"] else {})})
                    state["mark"], sent_any = max(state["mark"], part[-1]), True
                state["sent"] = by_hour(t for t in work["ids"] if t <= state["mark"])
                self.problem = ""
            except Refused as err:
                self.note(err, state)
            self.store(state)
            if sent_any:
                self.fetched = 0.0
            return sent_any

    def note(self, err: Refused, state: dict) -> None:
        """Remembers why something failed, in words for the person."""
        if err.status == 401:
            state["paused"] = self.problem = "Denkard Games no longer accepts this connection. Connect again."
        elif err.status == 403:
            why = str(err.body.get("reason") or "")
            state["paused"] = self.problem = "This account is banned from Denkard Games." + (f" Reason: {why}" if why else "")
        elif err.status == 400:
            self.problem = "Denkard Games didn't accept these reviews. It will be tried again."
            log.warning("denkard refused: %s", err.body.get("error"))
        else:
            self.problem = "Can't reach denkard.ca right now. Your reviews will be sent later."

    # Leaderboards

    def show(self) -> dict:
        state = self.load()
        if not state.get("token"):
            return {"connected": False}
        if not state.get("paused") and time.time() - self.fetched > FRESH and self.lock.acquire(blocking=False):
            try:
                me, board = call("GET", "me", state["token"]), call("GET", "board?limit=10", state["token"])
                self.board, self.fetched = {**tidy(me, board), "synced": state["mark"]}, time.time()
                if self.load().get("token") != state["token"]:
                    self.board = None
            except Refused as err:
                self.note(err, state)
                if state.get("paused") and self.load().get("token") == state["token"]:
                    self.store(state)
            finally:
                self.lock.release()
        return {"connected": True, "paused": bool(state.get("paused")), "problem": state.get("paused") or self.problem, "site": URL, **(self.board or {})}

    def acknowledge(self, warning: int) -> None:
        call("POST", f"warnings/{warning}/ack", self.load().get("token", ""), {})
        if self.board:
            self.board["warnings"] = [w for w in self.board["warnings"] if w["id"] != warning]


def utc_ms(text: object) -> int:
    """denkard.ca's 'YYYY-MM-DD HH:MM:SS', which is in UTC."""
    try:
        return int(datetime.fromisoformat(str(text).replace(" ", "T")).replace(tzinfo=timezone.utc).timestamp() * 1000)
    except ValueError:
        return 0


def tidy(me: dict, board: dict) -> dict:
    """Only what the page shows. Photos are left out, so opening it contacts nobody else."""
    pick = lambda x, *keys: {k: x.get(k) for k in keys} if isinstance(x, dict) else None
    many = lambda x: [i for i in x if isinstance(i, dict)] if isinstance(x, list) else []
    row = ("rank", "id", "display_name", "points", "total_points", "reviews", "active_minutes", "study_streak", "current_streak", "team_name", "team_color")

    def side(x: object, *keys: str) -> dict | None:
        if not isinstance(x, dict):
            return None
        mine = pick(x.get("me"), *row)
        if mine:
            mine["ahead"] = pick(x["me"].get("ahead"), "display_name", "gap", "rank", "points")
        return {**pick(x, *keys), "multiplier": x.get("multiplier_today"), "players": [pick(p, *row) for p in many(x.get("players"))[:5]], "me": mine}

    event = side(board.get("event"), "name", "phase", "start_date", "end_date", "total_players", "team_goal_reviews")
    if event:
        event["created"] = utc_ms(board["event"].get("created_at"))
        event["teams"] = [pick(t, "name", "color", "total_points", "reviews") for t in many(board["event"].get("teams"))]
    goal = me.get("goal") if isinstance(me.get("goal"), dict) else None
    return {
        "name": str(me.get("display_name") or ""),
        "streak": me.get("study_streak"), "freezes": me.get("study_freezes"), "eventStreak": me.get("current_streak"),
        "today": pick(me.get("daily"), "points", "reviews", "rank", "total_players", "resets_at", "multiplier"),
        "goal": goal and {**pick(goal, "reviews", "minutes"), "today": pick(goal.get("today"), "reviews", "minutes", "met")},
        "moderation": pick(me.get("moderation"), "status", "until", "reason"),
        "warnings": [pick(w, "id", "message") for w in many(me.get("warnings")) if isinstance(w.get("id"), int)],
        "daily": side(board.get("daily"), "date", "starts_at", "resets_at", "total_players"),
        "scoring": pick(board.get("scoring"), "review_brackets", "time_brackets", "run_cap", "run_grace_minutes"),
        "event": event,
        "bonus": [pick(w, "starts_at", "ends_at", "multiplier") for w in many(board.get("bonus_windows"))],
    }
