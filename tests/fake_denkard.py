"""A stand-in for denkard.ca, so tests never touch the real leaderboards."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Fake:
    def __init__(self, port):
        self.reviews, self.hours, self.counts, self.asked = set(), set(), [], []
        self.tokens, self.approved, self.broken, self.banned = {}, False, None, False
        self.last, self.warnings = {}, []
        self.url = f"http://127.0.0.1:{port}"
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def reply(self, status, data):
                body = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def handle_any(self):
                data = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or "{}")
                path = self.path.split("?")[0].removeprefix("/api/games/")
                fake.asked.append((path, data))
                if fake.broken:
                    return self.reply(fake.broken, {"error": "broken"})
                if path == "pair/start":
                    return self.reply(200, {"code": "KQ7M-2XPD", "secret": "s3cret", "verify_url": fake.url + "/games/connect", "expires_at": 0, "interval": 2})
                if path == "pair/poll":
                    if not fake.approved:
                        return self.reply(200, {"status": "pending"})
                    token = f"dkg_{len(fake.tokens)}"
                    fake.tokens[token] = True
                    return self.reply(200, {"status": "approved", "api_token": token, "display_name": "Sam"})
                if not fake.tokens.get(self.headers.get("Authorization", "").removeprefix("Bearer ")):
                    return self.reply(401, {"error": "Invalid or revoked API token"})
                if fake.banned:
                    return self.reply(403, {"error": "banned", "reason": "Testing"})
                if path == "disconnect":
                    fake.tokens[self.headers["Authorization"].removeprefix("Bearer ")] = False
                elif path == "streak-history":
                    fake.hours |= set(data["hours"])
                elif path == "history-counts":
                    fake.counts = data["hours"]
                elif path == "submit":
                    fake.last = data
                    fake.reviews |= {r["timestamp"] for r in data["reviews"]}
                elif path == "me":
                    return self.reply(200, fake.me())
                elif path == "board":
                    return self.reply(200, fake.board())
                elif path.startswith("warnings/"):
                    fake.warnings = [w for w in fake.warnings if w["id"] != int(path.split("/")[1])]
                self.reply(200, {"ok": True})

            do_GET = do_POST = handle_any

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def me(self):
        n, end = len(self.reviews), int(time.time() * 1000) + 5 * 3_600_000
        return {"id": 5, "display_name": "Sam", "avatar_url": "https://example.com/a.png", "study_streak": 12, "study_freezes": 1, "current_streak": 3,
                "daily": {"points": n * 3, "reviews": n, "rank": 6 if n else None, "total_players": 14, "resets_at": end, "multiplier": 1.25},
                "goal": {"reviews": 100, "minutes": 20, "today": {"reviews": n, "minutes": 4, "met": False}},
                "moderation": {"status": "ok"}, "warnings": self.warnings}

    def board(self):
        end, names = int(time.time() * 1000) + 5 * 3_600_000, ["Hal", "Priya", "<b>Bob</b>", "A name that goes on for quite a long while", "Mo"]
        row = lambda i, name: {"rank": i + 1, "id": 100 + i, "display_name": name, "avatar_url": None, "reviews": 400 - 60 * i, "active_minutes": None if i == 1 else 95 - 15 * i,
                               "study_streak": 40 - i, "current_streak": 4, "points": 1213 - 200 * i, "total_points": 4852 - 700 * i, "team_name": ["Gold", "Blue"][i % 2], "team_color": ["#f0c12c", "#3b5fe0"][i % 2]}
        me = {**row(5, "Sam"), "id": 5, "reviews": len(self.reviews), "active_minutes": 4, "points": len(self.reviews) * 3, "study_streak": 12, "ahead": {"display_name": "Mo", "points": 413, "rank": 5, "gap": 35}}
        players = [row(i, n) for i, n in enumerate(names)]
        scoring = {"review_brackets": [{"through": 100, "pct": 200}, {"through": None, "pct": 0}], "run_cap": 10, "run_grace_minutes": 1, "time_brackets": [{"through": 10, "multiplier": 2}, {"through": None, "multiplier": 1}]}
        return {"scoring": scoring, "daily": {"date": "2026-01-01", "starts_at": end - 86_400_000, "multiplier_today": 1.25, "resets_at": end, "total_players": 14, "players": players, "me": me if self.reviews else None},
                "event": {"id": 1, "created_at": "2026-01-01 05:00:00", "multiplier_today": 1.5, "name": "Finals Cram", "phase": "ended", "start_date": "2026-01-01", "end_date": "2026-01-09", "total_players": 14, "team_goal_reviews": 2000, "players": players, "me": me,
                          "teams": [{"name": "Gold", "color": "#f0c12c", "total_points": 11824, "reviews": 1400}, {"name": "Blue", "color": "#3b5fe0", "total_points": 9020, "reviews": 1156}]},
                "bonus_windows": [{"id": 1, "name": "x", "starts_at": end, "ends_at": end + 7_200_000, "multiplier": 2}]}
