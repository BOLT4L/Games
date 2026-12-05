import time
import json
import uuid
import os
import secrets as _secrets
from util import *
from datetime import datetime, timezone
RUNTIME_FILE = "runtime.json"
LAST_DEMO_BALANCE_CHECK = 0
def load_runtime():
    global ROOM_RUNTIME
    try:
        with open(RUNTIME_FILE, "r") as f:
            ROOM_RUNTIME = json.load(f)
            print("Runtime loaded")
            return ROOM_RUNTIME
    except Exception as e:
        print(f"No runtime file or parse error ({e}), using default")
        return ROOM_RUNTIME
def save_runtime():
    """Atomically write runtime to disk to prevent corruption on crash."""
    tmp_file = RUNTIME_FILE + ".tmp"
    try:
        with open(tmp_file, "w") as f:
            json.dump(ROOM_RUNTIME, f)
        os.replace(tmp_file, RUNTIME_FILE)
    except Exception as e:
        print(f"save_runtime error: {e}")
ROOM_RUNTIME = load_runtime()
# Load available cards from cards.json
with open("cards.json", "r") as f:
    AVAILABLE_CARDS = json.load(f)
def check_demo_balances():
    print("Running demo balance check...")

    for user_id in range(1, 101):  # 1 to 30
        ref = db.reference(f"/users/{user_id}/balance")
        balance = ref.get()

        if balance is None:
            continue

        if balance > 100:
            ref.set(100)
            print(f"User {user_id} balance reset to 100")
def game_worker(socketio):
    print("Game worker started...")
    global LAST_DEMO_BALANCE_CHECK
    while True:
        try:
            process_rooms(socketio)
            now = time.time()
            if now - LAST_DEMO_BALANCE_CHECK > 7200:
                check_demo_balances()
                LAST_DEMO_BALANCE_CHECK = now
        except Exception as e:
            print("Worker error:", e)

        socketio.sleep(0.3)


def broadcast_room(socketio, room_id):
    from server import build_room_state
    state = build_room_state(room_id)
    print("emitted")
    socketio.emit("state_update", state, room=room_id)
def process_rooms(socketio):
    rooms = ROOM_RUNTIME
    if not rooms:
        return

    for room_id, room in rooms.items():
        state = room.get("state")

        if state == "waiting":
            changed = handle_waiting(room_id)
            if changed:
                broadcast_room(socketio, room_id)

        elif state == "countdown":
            changed = handle_countdown(room_id)
            # ── #29: Only broadcast if countdown value actually changed ──
            if changed:
                broadcast_room(socketio, room_id)

        elif state == "playing":
            changed = handle_playing(room_id)
            if changed:
                broadcast_room(socketio, room_id)

        elif state == "ended":
            changed = handle_ended(room_id)
            if changed:
                broadcast_room(socketio, room_id)

    save_runtime()
         

def handle_waiting(room_id):
    runtime = ROOM_RUNTIME.get(room_id)
    if not runtime:
        return False

    players = runtime.get("players", [])

    if len(players) >= 2:
        runtime["state"] = "countdown"
        runtime["countdown"] = 30
        runtime["state_started_at"] = time.time()
        return True

    return False
def handle_countdown(room_id):
    runtime = ROOM_RUNTIME.get(room_id)
    if not runtime:
        return False

    prev = runtime.get("countdown", 0)

    elapsed = time.time() - runtime["state_started_at"]
    remaining = 30 - int(elapsed)

    runtime["countdown"] = max(remaining, 0)

    # countdown changed
    if runtime["countdown"] != prev:
        return True

    if remaining <= 0:
        runtime["state"] = "playing"
        runtime["drawn_numbers"] = []
        runtime["last_draw_time"] = time.time()

        # pot calculation
        cards = runtime.get("cards", {})
        bet = runtime.get("betAmount", 0)

        player_cards = {}
        for card in cards.values():
            uid = card["player_id"]
            player_cards[uid] = player_cards.get(uid, 0) + 1
        print(player_cards)
        total_cards = 0
        for uid, count in player_cards.items():
            deduct_user_balance(uid, bet)
            increment_games_played(uid)
            total_cards += count

        gross = total_cards * bet
        runtime["total_bet_collected"] = gross   # stored for correct revenue calc
        runtime["pot"] = round(gross * 0.8, 2)
        print(runtime["pot"])

        return True

    return False
def handle_playing(room_id):
    runtime = ROOM_RUNTIME.get(room_id)
    if not runtime:
        return False

    # ── #48: If last_draw_time is stale (e.g. after a server restart), reset it
    # so we don't immediately fire multiple draws to "catch up" ──
    now = time.time()
    last_draw = runtime.get("last_draw_time", 0)
    if now - last_draw > 10:
        runtime["last_draw_time"] = now
        return False

    if runtime.get("bingo_locked"):
        # ── #49: Also guard bingo_time staleness after restart ──
        bingo_time = runtime.get("bingo_time", 0)
        if bingo_time and now - bingo_time > 10:
            # bingo_time is from a previous server run; re-anchor it
            runtime["bingo_time"] = now
            return False
        if now - bingo_time > 1.0:
            end_game(room_id)
            return True

    if runtime.get("drawing_stopped"):
        return False

    if now - runtime["last_draw_time"] < 3:
        return False

    number = draw_number(runtime)

    if number is None:
        end_game(room_id)
        return True

    runtime["drawn_numbers"].append(number)
    runtime["last_draw_time"] = now

    return True
def handle_ended(room_id):
    runtime = ROOM_RUNTIME.get(room_id)
    if not runtime:
        return False

    elapsed = time.time() - runtime["state_started_at"]

    if elapsed < 5:
        return False

    winners = runtime.get("winners", [])

    if winners:
        process_payout(room_id)
    else:
        process_house_payout(room_id, runtime)

    runtime.update({
        "state": "waiting",
        "players": [],
        "cards": {},
        "pot": 0,
        "drawn_numbers": [],
        "bingo_locked": False,
        "drawing_stopped": False,
        "winners": [],
        "winner_cards": [],
        "payout_done": False,
        "house_payout_done": False,
        "countdown": 0
    })

    return True
#----------------------------------------------------------------------------------------------
def draw_number(runtime):
    all_numbers = set(range(1, 76))
    drawn = set(runtime["drawn_numbers"])

    remaining = list(all_numbers - drawn)

    if not remaining:
        return None

    # Use cryptographically secure random for fairness
    return _secrets.choice(remaining)
def bingo_called(room_id, card_id, pattern_numbers, player_id):
    
    runtime = ROOM_RUNTIME.get(room_id)
    if not runtime:
        print("no room")
        return False

    # game must be playing
    if runtime.get("state") != "playing":
        print("state not on playing")
        return False

    cards = runtime.get("cards", {})
    if card_id not in cards:
        print("card not found")
        return False

    card = cards[card_id]

    # ── #18: Verify the calling player actually owns this card ──
    if card["player_id"] != player_id:
        print(f"card {card_id} does not belong to player {player_id}")
        return False

    card_numbers = card["numbers"]
    print(card_numbers)
    runtime["bingo_called"].append(player_id)

    drawn = runtime.get("drawn_numbers", [])
    drawn_set = set(drawn)

    # ── #15/#16: Treat 0 (free space) as always valid — never needs to be drawn ──
    for n in pattern_numbers:
        if n == 0:
            continue  # free space is always valid
        if n not in card_numbers:
            print("pattern number not in card")
            return False

    # check non-free-space numbers were drawn
    valid_drawn_pattern = [n for n in pattern_numbers if n == 0 or n in drawn_set]

    # ── #17: Require full line of 5 (free space counts as drawn) ──
    if len(valid_drawn_pattern) < 5:
        print("not enough drawn numbers for bingo")
        return False

    # check pattern validity (pass 0-inclusive card and pattern)
    if not check_winning_pattern(card_numbers, pattern_numbers):
        print("card does not win")
        return False

    now = time.time()
    user = get_user(player_id)
    username = user.get("username", "Unknown") if user else "no username"

    # first winner
    if not runtime.get("bingo_locked"):
        runtime["bingo_locked"] = True
        runtime["drawing_stopped"] = True
        runtime["bingo_time"] = time.time()
        runtime["winners"] = [player_id]
        runtime["winner_cards"] = [
            {
                "card_id": card_id,
                "user_id": player_id,
                "username": username,
                "pattern": pattern_numbers,
            }
        ]
        print("bingoed")
        return True

    # additional winners within window
    if now - runtime["bingo_time"] <= 1.0:
        if player_id not in runtime.get("winners", []):
            runtime["winners"].append(player_id)
        existing_cards = [c["card_id"] for c in runtime.get("winner_cards", [])]
        if card_id not in existing_cards:
            runtime["winner_cards"].append({
                "card_id": card_id,
                "user_id": player_id,
                "username": username,
                "pattern": pattern_numbers,
            })
        return True

    return False
def check_winning_pattern(card, pattern):
    """
    card: list of 25 numbers (0 = free space)
    pattern: numbers the player claims for bingo
    The free space (0) is always treated as marked.
    """
    marked = set(pattern)
    marked.add(0)  # free space is always marked

    # ROWS
    rows = [
        [card[0], card[1], card[2], card[3], card[4]],
        [card[5], card[6], card[7], card[8], card[9]],
        [card[10], card[11], card[12], card[13], card[14]],
        [card[15], card[16], card[17], card[18], card[19]],
        [card[20], card[21], card[22], card[23], card[24]],
    ]
    for row in rows:
        if all(num in marked for num in row):
            return True

    # COLUMNS
    columns = [
        [card[0], card[5], card[10], card[15], card[20]],
        [card[1], card[6], card[11], card[16], card[21]],
        [card[2], card[7], card[12], card[17], card[22]],
        [card[3], card[8], card[13], card[18], card[23]],
        [card[4], card[9], card[14], card[19], card[24]],
    ]
    for col in columns:
        if all(num in marked for num in col):
            return True

    # DIAGONALS
    diag1 = [card[0], card[6], card[12], card[18], card[24]]
    diag2 = [card[4], card[8], card[12], card[16], card[20]]
    if all(num in marked for num in diag1):
        return True
    if all(num in marked for num in diag2):
        return True

    # FOUR CORNERS
    corners = [card[0], card[4], card[20], card[24]]
    if all(num in marked for num in corners):
        return True

    return False

def end_game(room_id):
    
    runtime = ROOM_RUNTIME.get(room_id)
    if not runtime:
        return
    runtime["state"] = "ended"
    runtime["bingo_called"] = []
    runtime["drawing_stopped"] = True
    runtime["state_started_at"] = time.time()


def process_payout(room_id):
    runtime = ROOM_RUNTIME.get(room_id)
    
    if not runtime:
        return
    if runtime.get("payout_done"):
        return

    winners = runtime.get("winners", [])

    if not winners:
        print("No winners")
        runtime["payout_done"] = True
        return

    pot = runtime["pot"]
    total_bet = runtime.get("total_bet_collected", pot / 0.8)  # recover gross if available
    house_cut = total_bet - pot  # correct 20% house edge amount

    share = round(pot / len(winners), 2)
    for uid in winners:
        reward_user(uid, share)
        tx_ref = db.reference("/transactions").push()
        tx_ref.set({
            "user_id": uid,
            "amount": share,
            "type": "bingo_win",
            "room_id": room_id,
            "timestamp": time.time()
        })

    # ── #23: Revenue = the actual house cut (20% of gross bets), not pot/4 ──
    revenue_ref = db.reference("/revenue").push()
    revenue_ref.set({
        "amount": round(house_cut, 2),
        "datetime": int(time.time() * 1000),
        "drawned": False,
        "gameId": str(uuid.uuid4()),
        "roomId": room_id
    })

    # ── #24: Persist payout_done immediately so a restart doesn't re-pay ──
    runtime["payout_done"] = True
    save_runtime()

    print("Payout complete")
def process_house_payout(room_id, runtime):
    if runtime.get("house_payout_done"):
        return

    pot = runtime["pot"]

    # Save transaction to company account
    tx_ref = db.reference("/transactions").push()
    tx_ref.set({
        "type": "house_win",
        "room_id": room_id,
        "amount": pot,
        "timestamp": time.time()
    })

    # Track company balance
    company_ref = db.reference("/company")

    def update_company(data):
        if not data:
            data = {}
        data["balance"] = data.get("balance", 0) + pot
        data["totalEarnings"] = data.get("totalEarnings", 0) + pot
        return data

    company_ref.transaction(update_company)

    # ── #24: Persist flag immediately before reset so a restart won't re-pay ──
    runtime["house_payout_done"] = True
    save_runtime()

    print(f"House collected {pot} from room {room_id}")
def deduct_user_balance(user_id, amount):
    ref = db.reference(f"/users/{user_id}/balance")

    def update_balance(current):
        if current is None:
            current = 0

        if current < amount:
            return None  # ✅ abort transaction safely

        return current - amount

    result = ref.transaction(update_balance)

    # 🔥 check if transaction succeeded
    if result is None:
        raise Exception("Insufficient balance")

    return result

def increment_games_played(user_id):

    ref = db.reference(f"/users/{user_id}/gamesPlayed")

    def update(val):
        return (val or 0) + 1

    ref.transaction(update)

def reward_user(user_id, amount):

    user_ref = db.reference(f"/users/{user_id}")

    def transaction(user):

        if not user:
            return user

        user["balance"] = user.get("balance",0) + amount
        user["gamesWon"] = user.get("gamesWon",0) + 1
        user["lastWinDate"] = datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
        user["totalWinnings"] = user.get("totalWinnings",0) + amount

        return user

    user_ref.transaction(transaction)

import json

  # assumed format: { "card_id": [25 numbers], ... }

def pick_card(room_id, user_id, card_id, bet_amount):

    if card_id not in AVAILABLE_CARDS:
        return False, "invalid_card"

    user_ref = db.reference(f"/users/{user_id}").get()
    if not user_ref:
        return False, "user_not_found"

    user_balance = user_ref.get("balance", 0)

    runtime = ROOM_RUNTIME.get(room_id)
    if not runtime:
        return False, "room_not_found"

    # ── #21: Validate bet_amount against the room's actual configured amount ──
    room_bet = runtime.get("betAmount", 0)
    try:
        if float(bet_amount) != float(room_bet):
            return False, "invalid_bet_amount"
    except (TypeError, ValueError):
        return False, "invalid_bet_amount"

    if user_balance < room_bet:
        return False, "insufficient_balance"

    room_state = runtime.get("state", "waiting")
    if room_state not in ["waiting", "countdown"]:
        return False, "invalid_state"

    for c_id, c_data in runtime["cards"].items():
        if c_data["player_id"] == user_id:
            return False, "already_has_card"

    if card_id in runtime["cards"]:
        return False, "card_taken"

    runtime["cards"][card_id] = {
        "player_id": user_id,
        "numbers": AVAILABLE_CARDS[card_id]
    }

    if user_id not in runtime["players"]:
        runtime["players"].append(user_id)

    return True, "success"
def unpick_card(room_id, user_id, card_id):
    """
    Remove a card from a room runtime.
    
    room_id: str, the room ID
    user_id: str, the player ID
    card_id: str, the card ID to remove
    """
    
    runtime = ROOM_RUNTIME.get(room_id)

    if not runtime:
        print(f"Room {room_id} does not exist in runtime")
        return False

    cards = runtime.get("cards", {})

    # Check if card exists
    if card_id not in cards:
        print(f"Card {card_id} does not exist in room {room_id}")
        return False

    # Check if card belongs to the user
    if cards[card_id]["player_id"] != user_id:
        print(f"Card {card_id} does not belong to user {user_id}")
        return False

    # Remove the card
    del cards[card_id]

    # Remove player from players list if they have no more cards
    user_has_other_cards = any(c["player_id"] == user_id for c in cards.values())
    if not user_has_other_cards and user_id in runtime["players"]:
        runtime["players"].remove(user_id)
    
    if len(runtime["players"]) < 2:
        runtime["state"] = "waiting"
        runtime["countdown"] = 0
        # ── #22: Reset the timer so a new countdown starts fresh ──
        runtime["state_started_at"] = time.time()
        print(f"Room {room_id} has fewer than 2 players, set to waiting state")

    print(f"User {user_id} unpicked card {card_id} from room {room_id}")
    return True

def get_room_cards_response(room_id):
    if room_id not in ROOM_RUNTIME:
        return []
 
    runtime = ROOM_RUNTIME[room_id]

    result = []

    for card_id, card_data in runtime["cards"].items():
        result.append([card_id, card_data["player_id"]])

    return result

def get_winners_response(runtime):
    winners = runtime.get("winners", [])

    result = []
    for w in winners:
        result.append({
            "user_id": w.get("user_id"),
            "amount": w.get("amount", 0)
        })

    return result

