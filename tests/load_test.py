"""
Friday Bingo — Load, Reliability & Robustness Test Suite
=======================================================
Targets the LIVE server at https://51.20.43.208.sslip.io
(override with --url if needed)

Simulates real-world scenarios:
  • 100+ concurrent players joining rooms via Socket.IO
  • Simultaneous card picks (race condition pressure)
  • Rapid-fire bingo calls (duplicate-call protection)
  • REST API bombardment (/rooms, /user, /pick, /bingo)
  • Malformed / adversarial payloads
  • Sudden disconnect & reconnect mid-round
  • Full game lifecycle from waiting → ended, measured end-to-end

Requirements:
    pip install requests python-socketio[client] websocket-client aiohttp

Usage:
    python tests/load_test.py                        # run all against live server
    python tests/load_test.py --players 200          # scale up
    python tests/load_test.py --scenario rest        # single scenario
    python tests/load_test.py --url http://localhost:3000  # local override
"""

import argparse
import asyncio
import json
import random
import statistics
import sys
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Optional

import requests
import socketio as sio_pkg

# ── Config defaults ──────────────────────────────────────────────────────────
DEFAULT_URL     = "https://51.20.43.208.sslip.io./"
DEFAULT_PLAYERS = 120
DEFAULT_ROOMS   = ["room00"]
CARDS_URL       = "https://51.20.43.208.sslip.io./"   # used only for card list sanity
CONNECT_TIMEOUT = 15   # seconds per socket connect
PICK_TIMEOUT    = 10   # seconds to wait for pick_result
ROUND_TIMEOUT   = 120  # seconds to wait for a full round to finish
REQUEST_TIMEOUT = 12   # seconds for REST requests (live server needs more headroom)

# ── Shared state ─────────────────────────────────────────────────────────────
@dataclass
class PlayerState:
    user_id: str
    room_id: str
    card_id: Optional[str]       = None
    connected: bool              = False
    pick_success: bool           = False
    bingo_called: bool           = False
    bingo_accepted: bool         = False
    disconnected_mid_round: bool = False
    events: list                 = field(default_factory=list)

@dataclass
class Metrics:
    connect_times:      list = field(default_factory=list)
    pick_times:         list = field(default_factory=list)
    bingo_times:        list = field(default_factory=list)
    state_update_times: list = field(default_factory=list)
    errors:             list = field(default_factory=list)
    pick_success:       int  = 0
    pick_fail:          int  = 0
    bingo_success:      int  = 0
    bingo_fail:         int  = 0
    rounds_completed:   int  = 0
    disconnects:        int  = 0
    reconnects:         int  = 0
    _lock: threading.Lock    = field(default_factory=threading.Lock)

    def record_error(self, tag: str, msg: str):
        with self._lock:
            self.errors.append({"tag": tag, "msg": msg, "t": time.time()})

    def record_connect(self, ms: float):
        with self._lock:
            self.connect_times.append(ms)

    def record_pick(self, ms: float, ok: bool):
        with self._lock:
            self.pick_times.append(ms)
            if ok:
                self.pick_success += 1
            else:
                self.pick_fail += 1

    def record_bingo(self, ms: float, ok: bool):
        with self._lock:
            self.bingo_times.append(ms)
            if ok:
                self.bingo_success += 1
            else:
                self.bingo_fail += 1

    def record_state_update(self, ms: float):
        with self._lock:
            self.state_update_times.append(ms)


METRICS = Metrics()
AVAILABLE_CARDS: dict = {}   # loaded once from cards.json on disk

# ── Helpers ──────────────────────────────────────────────────────────────────
def load_cards_from_disk() -> dict:
    """Load cards.json from the backend folder next to this test."""
    import os
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(base, "backend", "cards.json")
    if not os.path.exists(path):
        path = os.path.join(base, "frontend", "cards.json")
    with open(path, "r") as f:
        return json.load(f)


def pick_random_card(exclude: set) -> Optional[str]:
    """Return a random card ID not already in `exclude`."""
    pool = [c for c in AVAILABLE_CARDS if c not in exclude]
    return random.choice(pool) if pool else None


def p(label: str, values: list) -> str:
    if not values:
        return f"{label}: n/a"
    return (
        f"{label}: min={min(values):.0f}ms  "
        f"avg={statistics.mean(values):.0f}ms  "
        f"p95={sorted(values)[int(len(values)*0.95)]:.0f}ms  "
        f"max={max(values):.0f}ms  n={len(values)}"
    )


def separator(title: str = ""):
    line = "─" * 60
    print(f"\n{line}")
    if title:
        print(f"  {title}")
        print(line)


# ── Single simulated player ───────────────────────────────────────────────────
class SimPlayer:
    """
    Each SimPlayer owns one Socket.IO connection.
    Lifecycle:
      connect → join_room → pick card → watch state_updates →
      call bingo when win detected → disconnect
    """

    def __init__(self, state: PlayerState, base_url: str, bet_amount: int):
        self.state      = state
        self.base_url   = base_url
        self.bet_amount = bet_amount
        self.sock       = sio_pkg.Client(reconnection=False, logger=False, engineio_logger=False)
        self._pick_event    = threading.Event()
        self._bingo_event   = threading.Event()
        self._round_ended   = threading.Event()
        self._last_state_t  = 0.0
        self._current_state = {}
        self._register_handlers()

    # ── Socket event handlers ─────────────────────────────────────────────────
    def _register_handlers(self):
        sock = self.sock

        @sock.on("state_update")
        def on_state(data):
            now = time.time()
            if self._last_state_t:
                METRICS.record_state_update((now - self._last_state_t) * 1000)
            self._last_state_t = now
            self._current_state = data
            self.state.events.append(("state_update", data.get("state")))

            # Auto-bingo: check win when playing
            if data.get("state") == "playing" and self.state.pick_success and not self.state.bingo_called:
                self._try_bingo(data)

            if data.get("state") == "ended":
                self._round_ended.set()

        @sock.on("pick_result")
        def on_pick(data):
            ok = data.get("success", False)
            self.state.pick_success = ok
            self._pick_event.set()

        @sock.on("bingo_result")
        def on_bingo(data):
            ok = data.get("success", False)
            self.state.bingo_accepted = ok
            self._bingo_event.set()

        @sock.on("disconnect")
        def on_disc():
            self.state.connected = False
            METRICS.disconnects += 1

    def _try_bingo(self, state_data: dict):
        """Check if our card has a winning line given drawn numbers and call bingo."""
        if not self.state.card_id or self.state.card_id not in AVAILABLE_CARDS:
            return
        numbers   = AVAILABLE_CARDS[self.state.card_id]
        drawn_set = set(state_data.get("drawn_numbers", []))
        drawn_set.add(0)   # free space always marked
        pattern   = _find_winning_pattern(numbers, drawn_set)
        if pattern:
            self.state.bingo_called = True
            t0 = time.time()
            self.sock.emit("bingo", {
                "room_id": self.state.room_id,
                "user_id": self.state.user_id,
                "card_id": self.state.card_id,
                "pattern": pattern,
            })
            self._bingo_event.wait(timeout=REQUEST_TIMEOUT)
            METRICS.record_bingo((time.time() - t0) * 1000, self.state.bingo_accepted)

    # ── Public run method ─────────────────────────────────────────────────────
    def run(self, taken_cards: set, taken_lock: threading.Lock):
        uid     = self.state.user_id
        room_id = self.state.room_id

        # 1. Connect
        t0 = time.time()
        try:
            self.sock.connect(self.base_url, transports=["websocket"], wait_timeout=CONNECT_TIMEOUT)
            self.state.connected = True
            METRICS.record_connect((time.time() - t0) * 1000)
        except Exception as e:
            METRICS.record_error("connect", f"{uid}: {e}")
            return

        # 2. Join room
        self.sock.emit("join_room", {"room_id": room_id})
        time.sleep(0.05)   # let server process join

        # 3. Pick a card
        with taken_lock:
            card_id = pick_random_card(taken_cards)
            if card_id:
                taken_cards.add(card_id)
        if not card_id:
            METRICS.record_error("pick", f"{uid}: no free cards")
            self.sock.disconnect()
            return

        self.state.card_id = card_id
        t1 = time.time()
        self.sock.emit("pick", {
            "room_id":    room_id,
            "user_id":    uid,
            "card_id":    card_id,
            "bet_amount": self.bet_amount,
        })
        picked = self._pick_event.wait(timeout=PICK_TIMEOUT)
        pick_ms = (time.time() - t1) * 1000
        METRICS.record_pick(pick_ms, self.state.pick_success)
        if not picked:
            METRICS.record_error("pick_timeout", f"{uid}")

        # 4. Wait for round to end (state = ended)
        self._round_ended.wait(timeout=ROUND_TIMEOUT)

        # 5. Disconnect
        try:
            self.sock.disconnect()
        except Exception:
            pass


# ── Win-pattern detector (mirrors server logic) ───────────────────────────────
def _find_winning_pattern(card: list, drawn_set: set) -> Optional[list]:
    """
    Return the first winning pattern found or None.
    Mirrors check_winning_pattern in worker.py.
    """
    marked = drawn_set  # already includes 0

    rows = [
        [0,1,2,3,4],[5,6,7,8,9],[10,11,12,13,14],
        [15,16,17,18,19],[20,21,22,23,24],
    ]
    for row in rows:
        nums = [card[i] for i in row]
        if all(n in marked for n in nums):
            return nums

    cols = [
        [0,5,10,15,20],[1,6,11,16,21],[2,7,12,17,22],
        [3,8,13,18,23],[4,9,14,19,24],
    ]
    for col in cols:
        nums = [card[i] for i in col]
        if all(n in marked for n in nums):
            return nums

    diag1 = [card[i] for i in [0,6,12,18,24]]
    diag2 = [card[i] for i in [4,8,12,16,20]]
    if all(n in marked for n in diag1):
        return diag1
    if all(n in marked for n in diag2):
        return diag2

    corners = [card[i] for i in [0,4,20,24]]
    if all(n in marked for n in corners):
        return corners

    return None


# ── Test scenarios ────────────────────────────────────────────────────────────
class TestRunner:
    def __init__(self, base_url: str, rooms: list, n_players: int):
        self.base_url  = base_url.rstrip("/")
        self.rooms     = rooms
        self.n_players = n_players
        self.results   = {}

    # ─────────────────────────────────────────────────────────────────────────
    # SCENARIO 1: REST API smoke test
    # ─────────────────────────────────────────────────────────────────────────
    def test_rest_api(self):
        separator("SCENARIO 1 — REST API Smoke Test")
        passed = 0
        failed = 0

        def check(label, resp, expected_status=200):
            nonlocal passed, failed
            ok = resp.status_code == expected_status
            mark = "✅" if ok else "❌"
            print(f"  {mark} {label} → HTTP {resp.status_code}")
            if ok:
                passed += 1
            else:
                failed += 1
                METRICS.record_error("rest", f"{label}: HTTP {resp.status_code}")

        base = self.base_url

        # GET /rooms
        check("GET /rooms", requests.get(f"{base}/rooms", timeout=REQUEST_TIMEOUT))

        # GET /room/<id>/state for each room
        for room_id in self.rooms:
            check(f"GET /room/{room_id}/state", requests.get(f"{base}/room/{room_id}/state", timeout=REQUEST_TIMEOUT))

        # GET /user/<id> — valid demo user (ID 1 exists after demo setup)
        r = requests.get(f"{base}/user/1", timeout=REQUEST_TIMEOUT)
        # accept 200 or 404 — both are valid responses
        mark = "✅" if r.status_code in (200, 404) else "❌"
        print(f"  {mark} GET /user/1 → HTTP {r.status_code}")
        if r.status_code in (200, 404):
            passed += 1
        else:
            failed += 1

        # GET /user with invalid ID (path traversal attempt — should not 500)
        r = requests.get(f"{base}/user/nonexistent_id_xyz", timeout=REQUEST_TIMEOUT)
        mark = "✅" if r.status_code in (200, 404) else "❌"
        print(f"  {mark} GET /user/nonexistent_id_xyz (404 expected) → HTTP {r.status_code}")
        if r.status_code in (200, 404):
            passed += 1
        else:
            failed += 1

        # POST /pick with missing fields
        r = requests.post(f"{base}/room/{self.rooms[0]}/pick", json={}, timeout=REQUEST_TIMEOUT)
        mark = "✅" if r.status_code in (200, 400) else "❌"
        print(f"  {mark} POST /pick (empty body) → HTTP {r.status_code}")
        if r.status_code in (200, 400):
            passed += 1
        else:
            failed += 1

        # POST /bingo with garbage pattern
        r = requests.post(f"{base}/room/{self.rooms[0]}/bingo", json={
            "user_id": "attacker",
            "card_id": "card999",
            "pattern": [999, 998, 997, 996, 995]
        }, timeout=REQUEST_TIMEOUT)
        mark = "✅" if r.status_code == 200 and not r.json().get("success") else "❌"
        print(f"  {mark} POST /bingo (invalid card) → {r.status_code} success={r.json().get('success')}")
        if r.status_code == 200 and not r.json().get("success"):
            passed += 1
        else:
            failed += 1

        print(f"\n  REST smoke: {passed} passed, {failed} failed")
        self.results["rest_api"] = {"passed": passed, "failed": failed}

    # ─────────────────────────────────────────────────────────────────────────
    # SCENARIO 2: Concurrent player load — N players join + pick simultaneously
    # ─────────────────────────────────────────────────────────────────────────
    def test_concurrent_players(self):
        separator(f"SCENARIO 2 — {self.n_players} Concurrent Players (Socket.IO)")
        room_id = self.rooms[0]
        try:
            room_state = requests.get(f"{self.base_url}/room/{room_id}/state", timeout=REQUEST_TIMEOUT).json()
        except Exception as e:
            print(f"  ⚠️  Could not fetch room state: {e} — skipping")
            self.results["concurrent_players"] = {"skipped": True}
            return
        bet_amount = room_state.get("bet_amount", 1)

        players       = []
        taken_cards   = set()
        taken_lock    = threading.Lock()
        threads       = []
        t_start = time.time()

        for i in range(self.n_players):
            uid   = str(i + 1000)   # demo user range
            state = PlayerState(user_id=uid, room_id=room_id)
            sim   = SimPlayer(state, self.base_url, bet_amount)
            players.append((sim, state))

            t = threading.Thread(
                target=sim.run,
                args=(taken_cards, taken_lock),
                daemon=True,
            )
            threads.append(t)

        # Stagger connection wave: 10 players every 50ms
        # This simulates a real burst without hammering all at once
        WAVE = 10
        for i, t in enumerate(threads):
            t.start()
            if (i + 1) % WAVE == 0:
                time.sleep(0.05)

        # Wait for all threads (up to ROUND_TIMEOUT + 30s buffer)
        deadline = time.time() + ROUND_TIMEOUT + 30
        for t in threads:
            remaining = max(0, deadline - time.time())
            t.join(timeout=remaining)

        elapsed = time.time() - t_start

        connected_count  = sum(1 for _, s in players if s.connected or s.pick_success)
        picks_ok         = sum(1 for _, s in players if s.pick_success)
        bingos_ok        = sum(1 for _, s in players if s.bingo_accepted)

        print(f"  Players spawned:    {self.n_players}")
        print(f"  Connected:          {connected_count}")
        print(f"  Picks succeeded:    {picks_ok}")
        print(f"  Bingos accepted:    {bingos_ok}")
        print(f"  Total time:         {elapsed:.1f}s")
        print(f"  {p('Connect latency', METRICS.connect_times)}")
        print(f"  {p('Pick latency',    METRICS.pick_times)}")
        print(f"  {p('Bingo latency',   METRICS.bingo_times)}")
        print(f"  {p('State update Δ', METRICS.state_update_times)}")

        self.results["concurrent_players"] = {
            "spawned": self.n_players,
            "connected": connected_count,
            "picks_ok": picks_ok,
            "bingos_ok": bingos_ok,
            "elapsed_s": round(elapsed, 2),
        }

    # ─────────────────────────────────────────────────────────────────────────
    # SCENARIO 3: Race condition — 20 players pick the SAME card simultaneously
    # ─────────────────────────────────────────────────────────────────────────
    def test_race_condition_same_card(self):
        separator("SCENARIO 3 — Race Condition: 20 players pick the same card")
        room_id = self.rooms[0]
        try:
            room_state = requests.get(f"{self.base_url}/room/{room_id}/state", timeout=REQUEST_TIMEOUT).json()
        except Exception as e:
            print(f"  ⚠️  Could not fetch room state: {e} — skipping")
            self.results["race_condition"] = {"skipped": True}
            return
        bet_amount = room_state.get("bet_amount", 1)

        # Find a card not currently taken
        taken = {c[0] for c in room_state.get("cards", [])}
        free_card = next((c for c in AVAILABLE_CARDS if c not in taken), None)
        if not free_card:
            print("  ⚠️  No free cards available — skipping race test")
            return

        results = []
        results_lock = threading.Lock()

        def attempt(uid):
            try:
                r = requests.post(
                    f"{self.base_url}/room/{room_id}/pick",
                    json={"user_id": uid, "card_id": free_card, "bet_amount": bet_amount},
                    timeout=REQUEST_TIMEOUT,
                )
                with results_lock:
                    results.append(r.json().get("success", False))
            except Exception as e:
                with results_lock:
                    results.append(False)
                METRICS.record_error("race_pick", str(e))

        threads = [threading.Thread(target=attempt, args=(f"race_{i}",)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        wins = sum(1 for r in results if r)
        print(f"  Card {free_card}: {wins} success out of 20 simultaneous picks")
        if wins == 1:
            print("  ✅  Exactly 1 winner — race condition correctly handled")
        elif wins == 0:
            print("  ⚠️  0 successes — card may already be taken or room is not in waiting state")
        else:
            print(f"  ❌  {wins} successes — RACE CONDITION BUG: same card assigned twice!")
            METRICS.record_error("race_condition", f"{wins} duplicate picks on {free_card}")

        self.results["race_condition"] = {"successes": wins, "expected": 1}

    # ─────────────────────────────────────────────────────────────────────────
    # SCENARIO 4: Duplicate bingo call — same player spams bingo 50x
    # ─────────────────────────────────────────────────────────────────────────
    def test_duplicate_bingo_spam(self):
        separator("SCENARIO 4 — Duplicate Bingo Spam (50 rapid calls, same player)")
        room_id = self.rooms[0]
        # Try to find a room currently in playing state
        state   = requests.get(f"{self.base_url}/room/{room_id}/state", timeout=REQUEST_TIMEOUT).json()
        if state.get("state") != "playing":
            print(f"  ⚠️  Room {room_id} not in 'playing' state — skipping (current: {state.get('state')})")
            print("      Start a real game or run scenario 2 first, then re-run this scenario.")
            self.results["duplicate_bingo"] = {"skipped": True}
            return

        cards = state.get("cards", [])
        if not cards:
            print("  ⚠️  No cards in room — skipping")
            self.results["duplicate_bingo"] = {"skipped": True}
            return

        card_id, user_id = cards[0][0], cards[0][1]
        card_numbers     = AVAILABLE_CARDS.get(card_id, [])
        drawn            = set(state.get("drawn_numbers", []))
        drawn.add(0)
        pattern = _find_winning_pattern(card_numbers, drawn)
        if not pattern:
            print("  ⚠️  No winning pattern yet for first card — skipping")
            self.results["duplicate_bingo"] = {"skipped": True}
            return

        successes = []
        for _ in range(50):
            r = requests.post(
                f"{self.base_url}/room/{room_id}/bingo",
                json={"user_id": user_id, "card_id": card_id, "pattern": pattern},
                timeout=5,
            )
            successes.append(r.json().get("success", False))

        first_hit  = successes.count(True)
        print(f"  50 rapid bingo calls: {first_hit} accepted")
        if first_hit <= 1:
            print("  ✅  Duplicate bingo correctly rejected after first hit")
        else:
            print(f"  ❌  {first_hit} bingos accepted — possible double-payout risk!")
            METRICS.record_error("duplicate_bingo", f"{first_hit} accepted")

        self.results["duplicate_bingo"] = {"accepted": first_hit}

    # ─────────────────────────────────────────────────────────────────────────
    # SCENARIO 5: Adversarial / malformed payloads
    # ─────────────────────────────────────────────────────────────────────────
    def test_adversarial_payloads(self):
        separator("SCENARIO 5 — Adversarial & Malformed Payloads")
        room_id = self.rooms[0]
        passed = 0
        failed = 0

        def chk(label, resp):
            nonlocal passed, failed
            # Server must not crash (5xx) and must return a structured response
            no_crash  = resp.status_code < 500
            has_json  = False
            try:
                resp.json()
                has_json = True
            except Exception:
                pass
            ok = no_crash and has_json
            mark = "✅" if ok else "❌"
            print(f"  {mark} {label} → HTTP {resp.status_code}")
            if ok:
                passed += 1
            else:
                failed += 1
                METRICS.record_error("adversarial", f"{label}: {resp.status_code}")

        base = self.base_url

        # SQL / NoSQL injection in user_id
        chk("pick: user_id='; DROP TABLE--",
            requests.post(f"{base}/room/{room_id}/pick",
                          json={"user_id": "'; DROP TABLE--", "card_id": "card1", "bet_amount": 1}, timeout=REQUEST_TIMEOUT))

        # Negative bet amount
        chk("pick: bet_amount=-999",
            requests.post(f"{base}/room/{room_id}/pick",
                          json={"user_id": "1001", "card_id": "card1", "bet_amount": -999}, timeout=REQUEST_TIMEOUT))

        # Extremely large bet amount
        chk("pick: bet_amount=999999999",
            requests.post(f"{base}/room/{room_id}/pick",
                          json={"user_id": "1001", "card_id": "card1", "bet_amount": 999999999}, timeout=REQUEST_TIMEOUT))

        # Missing all fields
        chk("pick: empty body",
            requests.post(f"{base}/room/{room_id}/pick", json={}, timeout=REQUEST_TIMEOUT))

        # Non-existent room
        chk("pick: non-existent room",
            requests.post(f"{base}/room/room_FAKE_999/pick",
                          json={"user_id": "1001", "card_id": "card1", "bet_amount": 1}, timeout=REQUEST_TIMEOUT))

        # Bingo with 0-length pattern
        chk("bingo: empty pattern",
            requests.post(f"{base}/room/{room_id}/bingo",
                          json={"user_id": "1001", "card_id": "card1", "pattern": []}, timeout=REQUEST_TIMEOUT))

        # Bingo with pattern containing non-integers
        chk("bingo: string values in pattern",
            requests.post(f"{base}/room/{room_id}/bingo",
                          json={"user_id": "1001", "card_id": "card1",
                                "pattern": ["a", "b", "c", "d", "e"]}, timeout=REQUEST_TIMEOUT))

        # Path traversal in user_id via GET
        chk("GET /user/../rooms (path traversal)",
            requests.get(f"{base}/user/..%2Frooms", timeout=REQUEST_TIMEOUT))

        print(f"\n  Adversarial: {passed} safe, {failed} unsafe (5xx or no JSON)")
        self.results["adversarial"] = {"safe": passed, "unsafe": failed}

    # ─────────────────────────────────────────────────────────────────────────
    # SCENARIO 6: Rapid REST API throughput — hammer /rooms and /user
    # ─────────────────────────────────────────────────────────────────────────
    def test_api_throughput(self, duration_s: int = 10, concurrency: int = 20):
        separator(f"SCENARIO 6 — API Throughput ({concurrency} threads, {duration_s}s)")
        base    = self.base_url
        stop    = threading.Event()
        counts  = defaultdict(int)
        latencies = []
        lock    = threading.Lock()

        def worker():
            endpoints = [
                f"{base}/rooms",
                f"{base}/room/{self.rooms[0]}/state",
                f"{base}/user/1",
            ]
            while not stop.is_set():
                url = random.choice(endpoints)
                t0  = time.time()
                try:
                    r = requests.get(url, timeout=REQUEST_TIMEOUT)
                    ms = (time.time() - t0) * 1000
                    with lock:
                        counts["ok" if r.status_code == 200 else "err"] += 1
                        latencies.append(ms)
                except Exception:
                    with lock:
                        counts["err"] += 1

        threads = [threading.Thread(target=worker, daemon=True) for _ in range(concurrency)]
        for t in threads:
            t.start()
        time.sleep(duration_s)
        stop.set()
        for t in threads:
            t.join(timeout=REQUEST_TIMEOUT)

        total = counts["ok"] + counts["err"]
        rps   = total / duration_s
        print(f"  Requests total:  {total}")
        print(f"  Successes (2xx): {counts['ok']}")
        print(f"  Errors:          {counts['err']}")
        print(f"  Throughput:      {rps:.1f} req/s")
        print(f"  {p('REST latency', latencies)}")

        self.results["api_throughput"] = {
            "total": total, "ok": counts["ok"], "errors": counts["err"],
            "rps": round(rps, 1),
        }

    # ─────────────────────────────────────────────────────────────────────────
    # SCENARIO 7: Disconnect & reconnect mid-round
    # ─────────────────────────────────────────────────────────────────────────
    def test_disconnect_reconnect(self):
        separator("SCENARIO 7 — Disconnect & Reconnect Mid-Round")
        room_id    = self.rooms[0]
        room_state = requests.get(f"{self.base_url}/room/{room_id}/state", timeout=REQUEST_TIMEOUT).json()
        bet_amount = room_state.get("bet_amount", 1)

        results = []

        def run_player(uid):
            sock = sio_pkg.Client(reconnection=False, logger=False, engineio_logger=False)
            got_first_state = threading.Event()
            got_second_state = threading.Event()
            state_count = {"n": 0}

            @sock.on("state_update")
            def on_state(data):
                state_count["n"] += 1
                if state_count["n"] == 1:
                    got_first_state.set()
                elif state_count["n"] >= 2:
                    got_second_state.set()

            try:
                sock.connect(self.base_url, transports=["websocket"], wait_timeout=CONNECT_TIMEOUT)
                sock.emit("join_room", {"room_id": room_id})
                got_first_state.wait(timeout=REQUEST_TIMEOUT)

                # Disconnect mid-session
                sock.disconnect()
                METRICS.disconnects += 1
                time.sleep(0.5)

                # Reconnect with fresh socket
                sock2 = sio_pkg.Client(reconnection=False, logger=False, engineio_logger=False)
                reconnect_got_state = threading.Event()

                @sock2.on("state_update")
                def on_state2(data):
                    reconnect_got_state.set()

                sock2.connect(self.base_url, transports=["websocket"], wait_timeout=CONNECT_TIMEOUT)
                sock2.emit("join_room", {"room_id": room_id})
                ok = reconnect_got_state.wait(timeout=REQUEST_TIMEOUT)
                sock2.disconnect()
                METRICS.reconnects += 1
                results.append(ok)
            except Exception as e:
                METRICS.record_error("disconnect_reconnect", str(e))
                results.append(False)

        threads = [threading.Thread(target=run_player, args=(f"dc_{i}",)) for i in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=20)

        ok_count = sum(1 for r in results if r)
        print(f"  5 disconnect+reconnect cycles: {ok_count}/5 received state on reconnect")
        if ok_count == 5:
            print("  ✅  All reconnections received fresh state")
        else:
            print(f"  ❌  {5 - ok_count} reconnections did NOT receive state_update")
            METRICS.record_error("reconnect_state", f"{5 - ok_count} missed")

        self.results["disconnect_reconnect"] = {"ok": ok_count, "total": 5}

    # ─────────────────────────────────────────────────────────────────────────
    # SCENARIO 8: Multi-room parallel load
    # ─────────────────────────────────────────────────────────────────────────
    def test_multi_room_parallel(self):
        separator(f"SCENARIO 8 — Multi-Room Parallel Load ({len(self.rooms)} rooms)")
        if len(self.rooms) < 2:
            print("  ⚠️  Only 1 room configured — pass --rooms room00 room0 room1 to enable")
            self.results["multi_room"] = {"skipped": True}
            return

        players_per_room = max(10, self.n_players // len(self.rooms))
        all_threads = []
        room_results = {}

        for room_id in self.rooms:
            try:
                room_state  = requests.get(f"{self.base_url}/room/{room_id}/state", timeout=REQUEST_TIMEOUT).json()
            except Exception as e:
                print(f"  ⚠️  Could not fetch state for {room_id}: {e} — skipping this room")
                continue
            bet_amount  = room_state.get("bet_amount", 1)
            taken_cards = set()
            taken_lock  = threading.Lock()
            ok_count    = {"n": 0}
            ok_lock     = threading.Lock()

            def player_thread(uid, rid, bet, tc, tl, oc, ol):
                state = PlayerState(user_id=uid, room_id=rid)
                sim   = SimPlayer(state, self.base_url, bet)
                sim.run(tc, tl)
                if state.pick_success:
                    with ol:
                        oc["n"] += 1

            threads = []
            for i in range(players_per_room):
                uid = f"mr_{room_id}_{i}"
                t = threading.Thread(
                    target=player_thread,
                    args=(uid, room_id, bet_amount, taken_cards, taken_lock, ok_count, ok_lock),
                    daemon=True,
                )
                threads.append(t)
                all_threads.append((t, room_id, ok_count))

            for t in threads:
                t.start()
                time.sleep(0.01)   # slight stagger

            room_results[room_id] = (threads, ok_count)

        # Wait for all
        deadline = time.time() + ROUND_TIMEOUT + 30
        for t, _, _ in all_threads:
            remaining = max(0, deadline - time.time())
            t.join(timeout=remaining)

        for room_id, (threads, ok_count) in room_results.items():
            print(f"  Room {room_id}: {ok_count['n']}/{players_per_room} picks succeeded")

        self.results["multi_room"] = {
            room_id: ok_count["n"] for room_id, (_, ok_count) in room_results.items()
        }

    # ─────────────────────────────────────────────────────────────────────────
    # SCENARIO 9: Bet-after-game-starts (should be blocked)
    # ─────────────────────────────────────────────────────────────────────────
    def test_bet_after_start(self):
        separator("SCENARIO 9 — Bet After Game Starts (must be rejected)")
        for room_id in self.rooms:
            state = requests.get(f"{self.base_url}/room/{room_id}/state", timeout=REQUEST_TIMEOUT).json()
            if state.get("state") != "playing":
                print(f"  ⚠️  {room_id} not in 'playing' state ({state.get('state')}) — skipping")
                continue

            bet_amount = state.get("bet_amount", 1)
            taken = {c[0] for c in state.get("cards", [])}
            free  = next((c for c in AVAILABLE_CARDS if c not in taken), None)
            if not free:
                print(f"  ⚠️  No free cards in {room_id} — skipping")
                continue

            r = requests.post(
                f"{self.base_url}/room/{room_id}/pick",
                json={"user_id": "late_bettor_99999", "card_id": free, "bet_amount": bet_amount},
                timeout=5,
            )
            data    = r.json()
            blocked = not data.get("success", True)
            mark    = "✅" if blocked else "❌"
            print(f"  {mark} {room_id}: late bet {'blocked' if blocked else 'ACCEPTED (BUG!)'} — reason: {data.get('reason')}")
            if not blocked:
                METRICS.record_error("late_bet", f"{room_id}: late bet accepted")

        self.results["bet_after_start"] = "checked"

    # ─────────────────────────────────────────────────────────────────────────
    # SCENARIO 10: Balance consistency check across rapid balance reads
    # ─────────────────────────────────────────────────────────────────────────
    def test_balance_consistency(self):
        separator("SCENARIO 10 — Balance Consistency (50 concurrent reads for same user)")
        # Read user 1's balance 50 times concurrently — all reads must agree
        balances = []
        lock = threading.Lock()

        def fetch():
            try:
                r = requests.get(f"{self.base_url}/user/1", timeout=REQUEST_TIMEOUT)
                if r.status_code == 200:
                    with lock:
                        balances.append(r.json().get("balance"))
            except Exception:
                pass

        threads = [threading.Thread(target=fetch, daemon=True) for _ in range(50)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        unique_vals = set(b for b in balances if b is not None)
        print(f"  Reads returned: {len(balances)}")
        print(f"  Unique balance values seen: {unique_vals}")
        if len(unique_vals) <= 1:
            print("  ✅  All reads agree — balance is consistent")
        else:
            print("  ⚠️  Different balance values seen mid-flight (may be OK if a game ended during reads)")

        self.results["balance_consistency"] = {"unique_values": len(unique_vals)}

    # ─────────────────────────────────────────────────────────────────────────
    # SCENARIO 11: Socket event flood (rate-limit / server stability)
    # ─────────────────────────────────────────────────────────────────────────
    def test_socket_event_flood(self):
        separator("SCENARIO 11 — Socket Event Flood (1000 rapid pick events from 1 client)")
        room_id    = self.rooms[0]
        try:
            room_state = requests.get(f"{self.base_url}/room/{room_id}/state", timeout=REQUEST_TIMEOUT).json()
        except Exception as e:
            print(f"  ⚠️  Could not fetch room state: {e} — skipping")
            self.results["socket_flood"] = {"skipped": True}
            return
        bet_amount = room_state.get("bet_amount", 1)

        sock = sio_pkg.Client(reconnection=False, logger=False, engineio_logger=False)
        results = {"ok": 0, "fail": 0}
        lock    = threading.Lock()
        done    = threading.Event()
        total   = 1000

        @sock.on("pick_result")
        def on_pick(data):
            with lock:
                if data.get("success"):
                    results["ok"] += 1
                else:
                    results["fail"] += 1
                if results["ok"] + results["fail"] >= total:
                    done.set()

        try:
            sock.connect(self.base_url, transports=["websocket"], wait_timeout=CONNECT_TIMEOUT)
            sock.emit("join_room", {"room_id": room_id})
            time.sleep(0.1)

            t0 = time.time()
            for i in range(total):
                sock.emit("pick", {
                    "room_id":    room_id,
                    "user_id":    "flood_user",
                    "card_id":    f"card{(i % 500) + 1}",
                    "bet_amount": bet_amount,
                })
            done.wait(timeout=15)
            elapsed = time.time() - t0

            print(f"  {total} events sent in {elapsed:.2f}s")
            print(f"  Responses: ok={results['ok']} fail={results['fail']}")
            # Server must still respond — it shouldn't crash
            alive = requests.get(f"{self.base_url}/rooms", timeout=REQUEST_TIMEOUT)
            if alive.status_code == 200:
                print("  ✅  Server still alive after event flood")
            else:
                print(f"  ❌  Server returned {alive.status_code} after flood!")
                METRICS.record_error("flood", f"server returned {alive.status_code}")

        except Exception as e:
            METRICS.record_error("flood", str(e))
            print(f"  ❌  Exception during flood: {e}")
        finally:
            try:
                sock.disconnect()
            except Exception:
                pass

        # ── Give the server a moment to recover before next scenario ──
        print("  Pausing 5s for server recovery after flood...")
        time.sleep(5)

        self.results["socket_flood"] = results

    # ─────────────────────────────────────────────────────────────────────────
    # Run all scenarios & print final report
    # ─────────────────────────────────────────────────────────────────────────
    def run_all(self):
        separator("Friday Bingo — Load & Reliability Test Suite")
        print(f"  Target:  {self.base_url}")
        print(f"  Players: {self.n_players}")
        print(f"  Rooms:   {self.rooms}")

        # Verify server is reachable before starting
        try:
            r = requests.get(f"{self.base_url}/rooms", timeout=REQUEST_TIMEOUT)
            r.raise_for_status()
            print(f"  ✅  Server reachable — {len(r.json())} rooms found")
        except Exception as e:
            print(f"\n  ❌  Cannot reach server at {self.base_url}: {e}")
            print("      Start the backend with:  python backend/server.py")
            sys.exit(1)

        self.test_rest_api()
        self.test_race_condition_same_card()
        self.test_adversarial_payloads()
        self.test_api_throughput()
        self.test_disconnect_reconnect()
        self.test_bet_after_start()
        self.test_balance_consistency()
        self.test_socket_event_flood()
        self.test_multi_room_parallel()
        # Run concurrent players last — it takes the longest
        self.test_concurrent_players()

        self._print_final_report()

    def _print_final_report(self):
        separator("FINAL REPORT")

        print("\n📊 Latency Summary:")
        print(f"  {p('Connect',      METRICS.connect_times)}")
        print(f"  {p('Pick',         METRICS.pick_times)}")
        print(f"  {p('Bingo',        METRICS.bingo_times)}")
        print(f"  {p('State Δ',      METRICS.state_update_times)}")

        print(f"\n📈 Counts:")
        print(f"  Pick success:   {METRICS.pick_success}")
        print(f"  Pick fail:      {METRICS.pick_fail}")
        print(f"  Bingo success:  {METRICS.bingo_success}")
        print(f"  Bingo fail:     {METRICS.bingo_fail}")
        print(f"  Disconnects:    {METRICS.disconnects}")
        print(f"  Reconnects:     {METRICS.reconnects}")

        if METRICS.errors:
            print(f"\n⚠️  Errors ({len(METRICS.errors)} total):")
            # Group by tag
            by_tag = defaultdict(list)
            for e in METRICS.errors:
                by_tag[e["tag"]].append(e["msg"])
            for tag, msgs in by_tag.items():
                print(f"  [{tag}] × {len(msgs)}")
                for m in msgs[:3]:   # show at most 3 per tag
                    print(f"    • {m}")
                if len(msgs) > 3:
                    print(f"    … and {len(msgs) - 3} more")
        else:
            print("\n  ✅  No errors recorded")

        print(f"\n🏁 Scenario Results:")
        for key, val in self.results.items():
            print(f"  {key}: {val}")

        separator()


# ── Entry point ───────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(
        description="Friday Bingo — Load, Reliability & Robustness Test Suite"
    )
    parser.add_argument(
        "--url",
        default=DEFAULT_URL,
        help=f"Base URL of the game server (default: {DEFAULT_URL})",
    )
    parser.add_argument(
        "--players",
        type=int,
        default=DEFAULT_PLAYERS,
        help=f"Number of simulated concurrent players (default: {DEFAULT_PLAYERS})",
    )
    parser.add_argument(
        "--rooms",
        nargs="+",
        default=DEFAULT_ROOMS,
        help=f"Room IDs to test (default: {DEFAULT_ROOMS})",
    )
    parser.add_argument(
        "--scenario",
        choices=[
            "all", "rest", "race", "adversarial", "throughput",
            "disconnect", "concurrent", "flood", "multi_room",
            "bet_after_start", "balance",
        ],
        default="all",
        help="Run a specific scenario instead of all (default: all)",
    )
    args = parser.parse_args()

    global AVAILABLE_CARDS
    AVAILABLE_CARDS = load_cards_from_disk()
    print(f"Loaded {len(AVAILABLE_CARDS)} cards from disk.")

    runner = TestRunner(args.url, args.rooms, args.players)

    scenario_map = {
        "rest":          runner.test_rest_api,
        "race":          runner.test_race_condition_same_card,
        "adversarial":   runner.test_adversarial_payloads,
        "throughput":    runner.test_api_throughput,
        "disconnect":    runner.test_disconnect_reconnect,
        "concurrent":    runner.test_concurrent_players,
        "flood":         runner.test_socket_event_flood,
        "multi_room":    runner.test_multi_room_parallel,
        "bet_after_start": runner.test_bet_after_start,
        "balance":       runner.test_balance_consistency,
    }

    if args.scenario == "all":
        runner.run_all()
    else:
        # Verify server first
        try:
            requests.get(f"{args.url}/rooms", timeout=REQUEST_TIMEOUT).raise_for_status()
        except Exception as e:
            print(f"❌ Cannot reach server: {e}")
            sys.exit(1)
        scenario_map[args.scenario]()
        runner._print_final_report()


if __name__ == "__main__":
    main()
