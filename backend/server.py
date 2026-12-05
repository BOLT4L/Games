import eventlet
eventlet.monkey_patch()

from flask import Flask, jsonify, request
from worker import pick_card, unpick_card, bingo_called, get_room_cards_response, load_runtime, get_winners_response
from flask_cors import CORS
from flask_socketio import SocketIO, emit, join_room, leave_room
from datetime import datetime as Datetime
import time
import worker

ROOM_RUNTIME = worker.ROOM_RUNTIME
app = Flask(__name__)
CORS(app)

# ── Use eventlet async_mode explicitly so gunicorn workers each run their own
#    event loop without blocking each other ──
socketio = SocketIO(app, cors_allowed_origins="*", async_mode="eventlet")

# ── Per-user rate limiting for socket events ──────────────────────────────────
# Tracks (user_id → last_event_time). Allows max 1 pick/bingo per user per 0.5s.
_rate_last: dict = {}
_RATE_WINDOW = 0.5   # seconds

def _is_rate_limited(user_id: str) -> bool:
    now = time.time()
    last = _rate_last.get(user_id, 0)
    if now - last < _RATE_WINDOW:
        return True
    _rate_last[user_id] = now
    return False
# ── Socket event handlers ─────────────────────────────────────────────────────
@socketio.on('join_room')
def handle_join(data):
    room_id = data.get("room_id")
    join_room(room_id)
    runtime = ROOM_RUNTIME.get(room_id)
    if runtime:
        emit("state_update", build_room_state(room_id), room=room_id, namespace='/')


@socketio.on("leave_room")
def handle_leave(data):
    room_id = data.get("room_id")
    leave_room(room_id)
    emit("message", f"User left {room_id}", room=room_id)

@socketio.on("pick")
def handle_pick(data):
    room_id    = data.get("room_id")
    user_id    = data.get("user_id")
    card_id    = data.get("card_id")
    bet_amount = data.get("bet_amount")

    # Rate limit: one pick attempt per 0.5s per user
    if _is_rate_limited(str(user_id)):
        emit("pick_result", {"success": False, "card_id": card_id, "reason": "rate_limited"}, room=request.sid)
        return

    success, reason = pick_card(room_id, user_id, card_id, bet_amount)

    if success:
        from worker import broadcast_room
        broadcast_room(socketio, room_id)

    emit("pick_result", {"success": success, "card_id": card_id, "reason": reason}, room=request.sid)
@socketio.on("unpick")
def handle_unpick(data):
    room_id = data.get("room_id")
    user_id = data.get("user_id")
    card_id = data.get("card_id")

    success = unpick_card(room_id, user_id, card_id)

    if success:
        from worker import broadcast_room
        broadcast_room(socketio, room_id)

    emit("unpick_result", {
        "success": success,
        "card_id": card_id
    }, room=request.sid)

@socketio.on("bingo")
def handle_bingo(data):
    room_id = data.get("room_id")
    user_id = data.get("user_id")
    card_id = data.get("card_id")
    pattern = data.get("pattern")

    # Rate limit: one bingo call per 0.5s per user
    if _is_rate_limited(str(user_id)):
        emit("bingo_result", {"success": False, "reason": "rate_limited"}, room=request.sid)
        return

    success = bingo_called(room_id, card_id, pattern, user_id)

    if success:
        from worker import broadcast_room
        broadcast_room(socketio, room_id)

    emit("bingo_result", {"success": success}, room=request.sid)

def build_room_state(room_id):
    runtime = ROOM_RUNTIME.get(room_id)
    if not runtime:
        return {"room_id": room_id, "exists": False}

    return {
        "room_id":       room_id,
        "players":       runtime.get("players", []),
        "bet_amount":    runtime.get("betAmount", 0),
        "cards":         get_room_cards_response(room_id),
        "pot":           runtime.get("pot", 0),
        "drawn_numbers": runtime.get("drawn_numbers", []),
        "countdown":     runtime.get("countdown", 0),
        "state":         runtime.get("state"),
        "winners":       runtime.get("winners", []),
        "bingo_called":  runtime.get("bingo_called", []),
        "winner_cards":  runtime.get("winner_cards", [])
    }

# API endpoint

@app.route('/room/<room_id>/state', methods=['GET'])
def get_room_state(room_id):
    runtime = worker.ROOM_RUNTIME.get(room_id)
    if not runtime:
        return jsonify({"room_id": room_id, "exists": False, "message": "Room not initialized"}), 404
    return jsonify(build_room_state(room_id))
# Root route (optional)
@app.route('/room/<room_id>/pick', methods=['POST'])
def pick(room_id):
    data = request.get_json(silent=True) or {}
    bet_amount = data.get("bet_amount")
    user_id    = data.get("user_id")
    card_id    = data.get("card_id")

    success, reason = pick_card(room_id, user_id, card_id, bet_amount)

    if success:
        from worker import broadcast_room
        broadcast_room(socketio, room_id)

    return jsonify({"success": success, "reason": reason})
@app.route('/room/<room_id>/unpick', methods=['POST'])
def unpick(room_id):
    data    = request.get_json(silent=True) or {}
    user_id = data.get("user_id")
    card_id = data.get("card_id")

    success = unpick_card(room_id, user_id, card_id)

    if success:
        from worker import broadcast_room
        broadcast_room(socketio, room_id)

    return jsonify({"success": success})
@app.route('/room/<room_id>/bingo', methods=['POST'])
def bingo(room_id):
    data    = request.get_json(silent=True) or {}
    user_id = data.get("user_id")
    card_id = data.get("card_id")
    pattern = data.get("pattern")

    success = bingo_called(room_id, card_id, pattern, user_id)

    if success:
        from worker import broadcast_room
        broadcast_room(socketio, room_id)

    return jsonify({"success": success})
from util import get_user

@app.route('/rooms', methods=['GET'])
def list_rooms():
    rooms = []
    for room_id, data in worker.ROOM_RUNTIME.items():
        rooms.append({
            "room_id":    room_id,
            "bet_amount": data.get("betAmount", 0),
            "players":    len(data.get("players", [])),
            "state":      data.get("state", "waiting"),
        })
    return jsonify(rooms)


@app.route('/user/<user_id>', methods=['GET'])
def get_user_api(user_id):

    user = get_user(user_id)

    if not user:
        return jsonify({
            "exists": False,
            "message": "User not found"
        }), 404

    return jsonify({
        "exists": True,
        "user_id": user_id,
        "balance": user.get("balance", 0),
        "username": user.get("username"),
        "phone": user.get("phoneNumber"),
        "gamesPlayed": user.get("gamesPlayed", 0),
        "gamesWon": user.get("gamesWon", 0),
        "totalWinnings": user.get("totalWinnings", 0),
        "lang": user.get("lang", "en")
    })
# ── Worker startup ────────────────────────────────────────────────────────────
import threading
from worker import game_worker

def start_worker():
    socketio.start_background_task(game_worker, socketio)

if __name__ == '__main__':
    load_runtime()
    start_worker()
    # Development: single eventlet worker via socketio.run
    # Production:  use gunicorn (see run_server.ps1 / run_server.sh)
    socketio.run(
        app,
        host="0.0.0.0",
        port=3000,
        debug=False,
        use_reloader=False,
        log_output=True,
    )