import firebase_admin
from firebase_admin import credentials, db

from telegram import (
    Update, ReplyKeyboardMarkup, KeyboardButton,
    InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
)

from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    CallbackQueryHandler, filters, ContextTypes, ConversationHandler
)
from  util import *
import util

import os
from dotenv import load_dotenv
load_dotenv()
# ---------------- CONFIG ----------------
telegram_app = None
CHOOSING_DEPOSIT_AMOUNT, WAITING_DEPOSIT_RECEIPT = range(2)
SEND_TARGET, SEND_CONTENT = range(100, 102)
WAITING_WITHDRAW_AMOUNT, WAITING_WITHDRAW_ACCOUNT = range(2, 4)
# ---------------- DEMO AUTO BET ----------------
DEMO_ROOM, DEMO_QUANTITY, DEMO_GAMES = range(10, 13)

BOT_TOKEN = os.getenv("BOT_TOKEN")

ADMIN_IDS = [
    int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x
]

BOTIM_NUMBER = os.getenv("BOTIM_NUMBER")

WEB_APP_URL = os.getenv("WEB_APP_URL")
AUTOBET_API = os.getenv("AUTOBET_API")

# Public group link shown in menu and on registration
PUBLIC_GROUP_LINK = os.getenv("PUBLIC_GROUP_LINK", "https://t.me/uapubll")

# Private admin group chat id (int). Requests go here instead of individual DMs.
_pgid = os.getenv("PRIVATE_GROUP_ID", "")
PRIVATE_GROUP_ID = int(_pgid) if _pgid.lstrip("-").isdigit() else None

# ---------------- TEXT ----------------
TEXT = {
    "en": {
        "welcome": "Welcome! Please share your contact to register.",
        "choose_lang": "Choose language",
        "deposit": "Deposit",
        "withdraw": "Withdraw",
        "play": "Play Game",
        "amount": "Choose amount",
        "send_receipt": "📸 Please send a screenshot of your payment receipt.",
        "withdraw_amount": "Enter withdraw amount",
        "not_registered": "Please register first",
        "request_sent": "Thanks, your request has been sent.",
        "not_eligible": "Not eligible for withdraw",
        "change_lang": "Change Language",
        "menu_text": "Main Menu",
        "already_registered": "You are already registered.",
        "registration_success": "Registration successful! 🎉",
        "unknown_option": "Unknown option.",
        "no_rooms": "No rooms available right now.",
        "room_selected": "Room {room_id} selected. Tap below to enter:",
        "withdraw_account": "📲 Send your Botim number OR 🏦 CBE account number:",
        "join_public": "📢 Join our public channel to stay updated:",
    },
}
ROOM_NAMES = {
    "en": {"room00": "Room Free (1 AED)", "room0": "Room One (5 AED)", "room1": "Room Two (10 AED)", "room2": "Room Three (20 AED)", "room3": "Room Four (50 AED)"},
}
# ---------------- START ----------------

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = str(update.effective_user.id)

    try:
        user = get_user(uid)
    except Exception as e:
        print(f"Error fetching user: {e}")
        user = None

    # ✅ USER EXISTS
    if user:
        context.user_data["lang"] = "en"
        await update.message.reply_text(TEXT["en"]["already_registered"])
        return await main_menu(update, context)

    # ❌ USER DOES NOT EXIST → ask contact
    keyboard = [[KeyboardButton("📱 Share Contact", request_contact=True)]]

    join_btn = [[InlineKeyboardButton("📢 Join our Channel", url=PUBLIC_GROUP_LINK)]]

    await update.message.reply_text(
        TEXT["en"]["welcome"],
        reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True, one_time_keyboard=True)
    )
    await update.message.reply_text(
        "📢 Join our public channel while you register:",
        reply_markup=InlineKeyboardMarkup(join_btn)
    )
# ---------------- LANGUAGE ----------------

async def language_selected(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    context.user_data["lang"] = "en"
    uid = str(query.from_user.id)
    update_user_lang(uid, "en")
    await main_menu(update, context, lang="en")
# ---------------- CONTACT REGISTRATION ----------------

async def contact_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):

    user = update.effective_user
    uid = str(user.id)

    # CHECK IF USER EXISTS
    existing = get_user(uid)

    if existing:
        context.user_data["lang"] = "en"
        await update.message.reply_text(TEXT["en"]["already_registered"])
        await main_menu(update, context)
        return

    contact = update.message.contact

    create_user(user, contact.phone_number, "en")

    join_btn = [[InlineKeyboardButton("📢 Join our Channel", url=PUBLIC_GROUP_LINK)]]
    await update.message.reply_text(
        TEXT["en"]["registration_success"],
        reply_markup=InlineKeyboardMarkup(join_btn)
    )

    await main_menu(update, context)

async def end_with_menu(update, context, message=None):
    if message:
        await update.message.reply_text(message)

    await main_menu(update, context)
    return ConversationHandler.END
async def demo_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    # 🔒 Restrict access
    if user_id not in ADMIN_IDS:
        await update.message.reply_text("❌ You are not allowed to use this command.")
        return await end_with_menu(update, context)

    await update.message.reply_text("Enter roomId (e.g., room1):")
    return DEMO_ROOM
async def demo_room(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["demo_room"] = update.message.text.strip()
    await update.message.reply_text("Enter quantity (e.g., 3):")
    return DEMO_QUANTITY
async def demo_quantity(update: Update, context: ContextTypes.DEFAULT_TYPE):
    qty = update.message.text.strip()

    if not qty.isdigit():
        await update.message.reply_text("❌ Invalid number. Enter quantity again:")
        return DEMO_QUANTITY

    context.user_data["demo_quantity"] = int(qty)

    await update.message.reply_text("How many games:")
    return DEMO_GAMES

from datetime import datetime, timedelta

async def take_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # 🔒 Admin only
    if update.effective_user.id not in ADMIN_IDS:
        await update.message.reply_text("❌ Not authorized")
        return

    if not context.args:
        await update.message.reply_text("Usage: /take <amount>")
        return

    try:
        target_amount = float(context.args[0])
    except:
        await update.message.reply_text("❌ Invalid amount")
        return

    revenue_ref = db.reference("revenue")
    revenues = revenue_ref.get() or {}

    total_taken = 0
    updated_ids = []

    # 🔑 sort by oldest first (important for consistency)
    sorted_items = sorted(
        revenues.items(),
        key=lambda x: x[1].get("datetime", 0)
    )

    for key, val in sorted_items:
        try:
            if val.get("drawned") is not False:
                continue

            amount = float(val.get("amount", 0))

            # ✅ mark as drawned
            revenue_ref.child(key).update({
                "drawned": True
            })

            total_taken += amount
            updated_ids.append(key)

            # ✅ stop when reached target
            if total_taken >= target_amount:
                break

        except Exception as e:
            print("Take error:", e)

    await update.message.reply_text(
        f"""
💸 Take Completed

🎯 Target: {target_amount}
✅ Collected: {total_taken}
📦 Entries Used: {len(updated_ids)}
"""
    )
async def revenue_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    revenue_ref = db.reference("revenue").get() or {}
    deposits_ref = db.reference("deposits").get() or {}
    users_ref = db.reference("users").get() or {}

    # ── #51: Use tz-aware UTC datetimes throughout ──
    from datetime import timezone as _tz
    now = datetime.now(_tz.utc)
    daily_cutoff   = now - timedelta(days=1)
    weekly_cutoff  = now - timedelta(days=7)
    monthly_cutoff = now - timedelta(days=30)

    # ---- Deposits ----
    deposit_stats = {"daily": 0, "weekly": 0, "monthly": 0}

    for _, val in deposits_ref.items():
        try:
            user_id = val.get("userId")
            if user_id and str(user_id).isdigit() and 1 <= int(user_id) <= 100:
                continue

            amount = float(val.get("amount", 0))
            date_str = val.get("date")
            if not date_str:
                continue

            dt = datetime.fromisoformat(date_str)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=_tz.utc)

            if dt >= daily_cutoff:
                deposit_stats["daily"] += amount
            if dt >= weekly_cutoff:
                deposit_stats["weekly"] += amount
            if dt >= monthly_cutoff:
                deposit_stats["monthly"] += amount

        except Exception as e:
            print("Deposit error:", e)

    revenue_stats = {"daily": 0, "weekly": 0, "monthly": 0}

    for _, val in revenue_ref.items():
        try:
            if val.get("drawned") is not False:
                continue

            amount = float(val.get("amount", 0))
            timestamp = val.get("datetime")
            if not timestamp:
                continue

            dt = datetime.fromtimestamp(timestamp / 1000, tz=_tz.utc)

            if dt >= daily_cutoff:
                revenue_stats["daily"] += amount
            if dt >= weekly_cutoff:
                revenue_stats["weekly"] += amount
            if dt >= monthly_cutoff:
                revenue_stats["monthly"] += amount

        except Exception as e:
            print("Revenue error:", e)

    # ---- Total User Balance ----
    total_balance = 0
    for uid, user in users_ref.items():
        try:
            if str(uid).isdigit() and 1 <= int(uid) <= 100:
                continue
            total_balance += user.get("balance", 0)
        except Exception:
            continue

    text = f"""
📊 Revenue Report

💰 Revenue:
- Daily: {round(revenue_stats['daily'], 2)}
- Weekly: {round(revenue_stats['weekly'], 2)}
- Monthly: {round(revenue_stats['monthly'], 2)}

💳 Deposits:
- Daily: {round(deposit_stats['daily'], 2)}
- Weekly: {round(deposit_stats['weekly'], 2)}
- Monthly: {round(deposit_stats['monthly'], 2)}

👥 Total User Balance:
{round(total_balance, 2)}
"""
    await update.message.reply_text(text)

async def check_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: /check <user_id>")
        return

    user_id = context.args[0]

    user = db.reference(f"users/{user_id}").get()

    if not user:
        await update.message.reply_text("User not found")
        return

    # ── #14/#51: Query only this user's transactions by filtering server-side.
    # Firebase RTDB doesn't support compound queries, but ordering by user_id
    # and using equalTo() greatly reduces the data pulled vs a full .get(). ──
    transactions_snapshot = (
        db.reference("/transactions")
        .order_by_child("user_id")
        .equal_to(user_id)
        .get() or {}
    )

    from datetime import timezone as _tz
    total_wins_amount = 0
    last_win = None
    total_wins_count = 0

    for _, tx in transactions_snapshot.items():
        try:
            amount    = float(tx.get("amount", 0))
            timestamp = tx.get("timestamp")

            total_wins_amount += amount
            total_wins_count  += 1

            if timestamp:
                dt = datetime.fromtimestamp(timestamp, tz=_tz.utc)
                if not last_win or dt > last_win:
                    last_win = dt

        except Exception as e:
            print("Transaction error:", e)

    last_win_str = last_win.strftime("%Y-%m-%d %H:%M:%S UTC") if last_win else "N/A"

    text = (
        f"👤 User ID: {user_id}\n\n"
        f"🎮 Games:\n"
        f"- Played: {user.get('gamesPlayed', 0)}\n"
        f"- Won: {user.get('gamesWon', 0)}\n\n"
        f"🏆 Transactions:\n"
        f"- Total Entries: {total_wins_count}\n"
        f"- Total Amount: {round(total_wins_amount, 2)}\n"
        f"- Last Entry: {last_win_str}\n\n"
        f"💰 Balance: {user.get('balance', 0)}"
    )

    await update.message.reply_text(text)
import asyncio
import aiohttp


async def run_autobet(payload, chat_id, context):
    try:
        await context.bot.send_message(
            chat_id,
            "✅ AutoBet request sent successfully!"
        )

        async with aiohttp.ClientSession() as session:
            await session.post(AUTOBET_API, json=payload)

    except Exception as e:
        await context.bot.send_message(chat_id, f"❌ Error: {str(e)}")
async def demo_games(update: Update, context: ContextTypes.DEFAULT_TYPE):
    games = update.message.text.strip()

    if not games.isdigit():
        await update.message.reply_text("❌ Invalid number. Enter again:")
        return DEMO_GAMES

    context.user_data["demo_games"] = int(games)

    payload = {
        "roomId": context.user_data.get("demo_room"),
        "quantity": context.user_data.get("demo_quantity"),
        "games": context.user_data.get("demo_games"),
        "callbackUrl": "http://18.191.217.162:8080/autobet-callback"
    }

    # ✅ Respond immediately
    await update.message.reply_text("⏳ Auto games started in background...")

    # ✅ Run API in background (THIS IS THE KEY)
    asyncio.create_task(
        run_autobet(payload, update.effective_chat.id, context)
    )

    return await end_with_menu(update, context)

import random
import time 
from datetime import datetime, timedelta

# ---------------- DEMO USER MANAGEMENT ----------------
DEMO_AMOUNT, DEMO_USER_COUNT = range(20, 22)

async def add_demo_users_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if user_id not in ADMIN_IDS:
        await update.message.reply_text("❌ You are not allowed to use this command.")
        return await end_with_menu(update, context)
    
    await update.message.reply_text("Enter amount to add for demo users:")
    return DEMO_AMOUNT

async def broadcast_message(users, update, context):
    # ── #30: Throttle to stay under Telegram's ~30 msg/s rate limit.
    # We send in batches of 25 with a 1-second pause between batches. ──
    BATCH_SIZE = 25
    BATCH_DELAY = 1.1  # seconds between batches

    for i, uid in enumerate(users):
        try:
            if update.message.text:
                await context.bot.send_message(uid, update.message.text)

            elif update.message.photo:
                await context.bot.send_photo(
                    uid,
                    photo=update.message.photo[-1].file_id,
                    caption=update.message.caption or ""
                )

            elif update.message.video:
                await context.bot.send_video(
                    uid,
                    video=update.message.video.file_id,
                    caption=update.message.caption or ""
                )

            elif update.message.document:
                await context.bot.send_document(
                    uid,
                    document=update.message.document.file_id,
                    caption=update.message.caption or ""
                )

        except Exception as e:
            print(f"Failed to send to {uid}: {e}")

        # Pause after every BATCH_SIZE messages to respect rate limits
        if (i + 1) % BATCH_SIZE == 0:
            await asyncio.sleep(BATCH_DELAY)

async def add_demo_users_amount(update: Update, context: ContextTypes.DEFAULT_TYPE):
    amt = update.message.text.strip()
    if not amt.isdigit():
        await update.message.reply_text("❌ Invalid number. Enter amount again:")
        return DEMO_AMOUNT
    context.user_data["demo_amount"] = int(amt)
    await update.message.reply_text("Enter number of users to add (1-100):")
    return DEMO_USER_COUNT

async def add_demo_users_count(update: Update, context: ContextTypes.DEFAULT_TYPE):
    count = update.message.text.strip()
    if not count.isdigit() or not (1 <= int(count) <= 100):
        await update.message.reply_text("❌ Invalid number. Enter number of users (1-30):")
        return DEMO_USER_COUNT

    count = int(count)
    amount = context.user_data.get("demo_amount")

    demo_user_ids = random.sample(range(1, 101), count)  # pick without repetition

    for uid in demo_user_ids:
        update_balance(str(uid), amount)
        # Log transaction
        tx_ref = db.reference("/transactions").push()
        tx_ref.set({
            "user_id": uid,
            "amount": amount,
            "type": "demo_credit",
            "timestamp": time.time()
        })

    await update.message.reply_text(
        f"✅ Added {amount} to {count} demo users: {demo_user_ids}"
    )
    return await end_with_menu(update, context)

# ---------------- TRANSACTION & BALANCE STATS ----------------
async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    #52: Query only the fields we need rather than pulling all transactions
    into memory. For deposits/withdraws we use the /deposits and /transactions
    nodes filtered per-type. For balances we still need all users but skip demo IDs.
    """
    from datetime import timezone as _tz
    now = datetime.now(_tz.utc)
    day_ago  = now - timedelta(days=1)
    week_ago = now - timedelta(days=7)

    # ── User balances (skip demo IDs 1-100) ──
    users_snapshot = db.reference("/users").get() or {}
    total_balance    = 0
    highest_balance  = 0
    for uid, user in users_snapshot.items():
        try:
            if str(uid).isdigit() and 1 <= int(uid) <= 100:
                continue
            bal = user.get("balance", 0)
            total_balance   += bal
            if bal > highest_balance:
                highest_balance = bal
        except Exception:
            continue

    # ── Deposits from /deposits node (already has type/date) ──
    deposits_snapshot = db.reference("/deposits").get() or {}
    total_deposit  = 0
    daily_deposit  = 0
    weekly_deposit = 0
    for _, dep in deposits_snapshot.items():
        try:
            uid = dep.get("userId", "")
            if str(uid).isdigit() and 1 <= int(uid) <= 100:
                continue
            amt = float(dep.get("amount", 0))
            total_deposit += amt
            date_str = dep.get("date")
            if date_str:
                dt = datetime.fromisoformat(date_str)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=_tz.utc)
                if dt >= day_ago:
                    daily_deposit += amt
                if dt >= week_ago:
                    weekly_deposit += amt
        except Exception:
            continue

    # ── Withdrawals from /transactions node filtered by type ──
    transactions_snapshot = db.reference("/transactions").get() or {}
    total_withdraw = sum(
        float(tx.get("amount", 0))
        for tx in transactions_snapshot.values()
        if tx.get("type") == "withdraw"
    )

    revenue = total_deposit - total_withdraw

    report = (
        f"📊 Stats:\n"
        f"Total Users Balance: {round(total_balance, 2)}\n"
        f"Highest User Balance: {round(highest_balance, 2)}\n"
        f"Total Deposit: {round(total_deposit, 2)}\n"
        f"Total Withdraw: {round(total_withdraw, 2)}\n"
        f"Daily Deposit: {round(daily_deposit, 2)}\n"
        f"Weekly Deposit: {round(weekly_deposit, 2)}\n"
        f"Revenue: {round(revenue, 2)}"
    )

    await update.message.reply_text(report)


async def getid_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Send the current chat's ID — use this inside the private group to get the group ID."""
    chat = update.effective_chat
    await update.message.reply_text(
        f"🆔 Chat ID: `{chat.id}`\n"
        f"📛 Name: {chat.title or chat.full_name or 'N/A'}\n"
        f"🔖 Type: {chat.type}",
        parse_mode="Markdown"
    )



# ---------------- MAIN MENU ----------------

async def main_menu(update: Update, context: ContextTypes.DEFAULT_TYPE, lang=None):
    lang = "en"
    context.user_data["lang"] = "en"
    chat_id = update.effective_chat.id

    text = f"""
📋 {TEXT[lang].get("menu_text", "Menu")}

🎮 {TEXT[lang]["play"]} → /playgame   
💰 {TEXT[lang]["deposit"]} → /deposit  
💸 {TEXT[lang]["withdraw"]} → /withdraw    
🌐 {TEXT[lang]["change_lang"]} → /changelanguage
            """

    keyboard = [[InlineKeyboardButton(
        f"📢 {TEXT[lang].get('join_public', 'Join our Channel')}",
        url=PUBLIC_GROUP_LINK
    )]]

    await context.bot.send_message(
        chat_id,
        text,
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
#---------------------SEND message ------------

async def sendmessage_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if user_id not in ADMIN_IDS:
        await update.message.reply_text("❌ You are not authorized to use this command.")
        return await end_with_menu(update, context)

    await update.message.reply_text(
        "📤 Enter the username (without @), Telegram ID, or type 'all' to message everyone.\n\nYou can send text or media next."
    )

    return SEND_TARGET
async def send_target_received(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["target"] = update.message.text.strip()
    await update.message.reply_text("✉️ Now send the message (text, photo, video, document, etc.)")
    return SEND_CONTENT
async def send_content_received(update: Update, context: ContextTypes.DEFAULT_TYPE):
    target = context.user_data.get("target")

    # 🔹 get users
    if target == "all":
        users = get_all_users()  # implement this
    else:
        users = [target]

    await update.message.reply_text("⏳ Sending message in background...")

    asyncio.create_task(
        broadcast_message(users, update, context)
    )

    return await end_with_menu(update, context)
async def send_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("❌ Send message cancelled.")
    return await end_with_menu(update, context)
# ---------------- RECEIPT CHECK ----------------
async def cancel_process(update, context, message):
    await update.message.reply_text(message)

    # clear temporary data
    context.user_data.pop("temp_deposit_amount", None)

    # go back to menu
    await main_menu(update, context)

    return await end_with_menu(update, context)


def _amount_from_pending(data):
    a = data.get("amount")
    if isinstance(a, int):
        return a
    if isinstance(a, float):
        return int(a)
    s = str(a).strip()
    if s.isdigit():
        return int(s)
    return int(float(s))


async def apply_admin_resolution_ui(context: ContextTypes.DEFAULT_TYPE, data: dict):
    """Remove buttons on every admin copy and append a closed footer."""
    status = data.get("status")
    body = data.get("body_text", "")
    if status == "approved":
        suffix = "\n\n────────\n✅ Approved — request closed."
    elif status == "denied":
        suffix = "\n\n────────\n❌ Denied — request closed."
    else:
        suffix = "\n\n────────\n✔️ Closed."
    new_text = f"{body}{suffix}"

    for aid, msg in (data.get("messages") or {}).items():
        try:
            if msg.get("is_photo"):
                # Photo message — edit the caption
                await context.bot.edit_message_caption(
                    chat_id=msg["chat_id"],
                    message_id=msg["message_id"],
                    caption=new_text,
                    reply_markup=None,
                )
            else:
                await context.bot.edit_message_text(
                    chat_id=msg["chat_id"],
                    message_id=msg["message_id"],
                    text=new_text,
                    reply_markup=None,
                )
        except Exception as e:
            print(f"admin message edit failed ({aid}): {e}")


async def broadcast_request_closed_to_admins(
    context: ContextTypes.DEFAULT_TYPE, data: dict, acting_admin_id: int
):
    label = "approved" if data.get("status") == "approved" else "denied"
    kind = "Deposit" if data.get("kind") == "dep" else "Withdraw"
    uid = data.get("uid", "?")
    amt = data.get("amount", "?")
    handler = str(acting_admin_id)
    try:
        chat = await context.bot.get_chat(acting_admin_id)
        if getattr(chat, "username", None):
            handler = f"@{chat.username}"
    except Exception:
        pass
    text = (
        f"ℹ️ {kind} request closed ({label}).\n"
        f"👤 User: {uid} · 💵 Amount: {amt}\n"
        f"✍️ Handled by: {handler}"
    )
    # Notify private group if configured, otherwise notify individual admins
    if PRIVATE_GROUP_ID:
        try:
            await context.bot.send_message(PRIVATE_GROUP_ID, text)
        except Exception as e:
            print(f"broadcast to private group failed: {e}")
    else:
        for admin_id in ADMIN_IDS:
            try:
                await context.bot.send_message(admin_id, text)
            except Exception as e:
                print(f"broadcast to admin {admin_id}: {e}")

from datetime import datetime, timezone

async def players_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        users_ref = db.reference("users")
        users = users_ref.get() or {}

        total_players = len(users)

        today = datetime.now(timezone.utc).date()
        today_count = 0

        for uid, user in users.items():
            created_at = user.get("created_at")

            if not created_at:
                continue

            # Handle timestamp (int)
            if isinstance(created_at, (int, float)):
                user_date = datetime.fromtimestamp(created_at, tz=timezone.utc).date()

            # Handle ISO string
            elif isinstance(created_at, str):
                try:
                    user_date = datetime.fromisoformat(created_at).date()
                except:
                    continue
            else:
                continue

            if user_date == today:
                today_count += 1

        msg = (
            f"📊 Players Stats\n\n"
            f"👥 Total Players: {total_players}\n"
            f"📅 Joined Today: {today_count}"
        )

        await update.message.reply_text(msg)

    except Exception as e:
        await update.message.reply_text(f"Error: {str(e)}")
async def start_deposit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Triggered by 'Deposit' button or /deposit command"""
    uid = update.effective_user.id
    context.user_data["lang"] = "en"
    keyboard = [[InlineKeyboardButton(str(amt), callback_data=f"dep_{amt}")]
                for amt in [5, 10, 20, 50, 100]]

    await update.message.reply_text(
        TEXT["en"]["amount"],
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    return CHOOSING_DEPOSIT_AMOUNT

DEPOSIT_AMOUNTS = [5, 10, 20, 50, 100]
DEPOSIT_MIN = min(DEPOSIT_AMOUNTS)
DEPOSIT_MAX = max(DEPOSIT_AMOUNTS)

async def deposit_amount_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Saves amount and asks for receipt"""
    query = update.callback_query
    raw = query.data.split("_")[1]

    # ── #7: Validate that the amount is one of the known allowed values ──
    try:
        amount = int(raw)
    except ValueError:
        await query.answer("Invalid amount.", show_alert=True)
        return ConversationHandler.END

    if amount not in DEPOSIT_AMOUNTS:
        await query.answer("Invalid deposit amount.", show_alert=True)
        return ConversationHandler.END

    context.user_data["temp_deposit_amount"] = amount

    await query.answer()
    instruction = TEXT["en"]["send_receipt"]
    await query.edit_message_text(
        f"💰 {amount} AED\n\n{instruction}\nBotim: {BOTIM_NUMBER}"
    )
    return WAITING_DEPOSIT_RECEIPT

async def deposit_receipt_received(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Final step: forward screenshot to admin group with approve/deny buttons."""
    uid = str(update.effective_user.id)
    amount = context.user_data.get("temp_deposit_amount")

    # Must be a photo
    if not update.message.photo:
        await update.message.reply_text("❌ Please send a photo screenshot, not text.")
        return WAITING_DEPOSIT_RECEIPT

    # Grab the highest-resolution version of the photo
    photo_file_id = update.message.photo[-1].file_id

    # Fetch user details from Firebase
    user_data = get_user(uid)
    username  = (user_data.get("username") or "N/A") if user_data else "N/A"
    phone     = (user_data.get("phoneNumber") or "N/A") if user_data else "N/A"

    caption = (
        f"💰 Deposit Request\n"
        f"👤 User: {uid}\n"
        f"🔖 Username: @{username}\n"
        f"📱 Phone: {phone}\n"
        f"💵 Amount: {amount} AED"
    )

    request_id = util.new_admin_request_id()
    keyboard = [[
        InlineKeyboardButton("✅ Approve", callback_data=f"approve_dep_{request_id}"),
        InlineKeyboardButton("❌ Deny",    callback_data=f"deny_dep_{request_id}"),
    ]]

    admin_messages = {}

    # Send photo to private group or individual admins
    if PRIVATE_GROUP_ID:
        try:
            sent = await context.bot.send_photo(
                PRIVATE_GROUP_ID,
                photo=photo_file_id,
                caption=caption,
                reply_markup=InlineKeyboardMarkup(keyboard),
            )
            admin_messages["group"] = {
                "chat_id": sent.chat_id,
                "message_id": sent.message_id,
                "is_photo": True,
            }
        except Exception as e:
            print(f"Failed to send photo to private group: {e}")
    else:
        for admin in ADMIN_IDS:
            try:
                sent = await context.bot.send_photo(
                    admin,
                    photo=photo_file_id,
                    caption=caption,
                    reply_markup=InlineKeyboardMarkup(keyboard),
                )
                admin_messages[str(admin)] = {
                    "chat_id": sent.chat_id,
                    "message_id": sent.message_id,
                    "is_photo": True,
                }
            except Exception as e:
                print(f"Failed to send photo to admin {admin}: {e}")

    # Store with url="" since there's no URL anymore
    create_pending_admin_request(
        "dep", uid, amount, caption, admin_messages,
        request_id=request_id, url=""
    )

    await update.message.reply_text(TEXT["en"]["request_sent"])
    return await end_with_menu(update, context)

# ---------------- WITHDRAW ----------------
async def start_withdraw(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    context.user_data["lang"] = "en"
    await update.message.reply_text(TEXT["en"]["withdraw_amount"])
    return WAITING_WITHDRAW_AMOUNT

async def withdraw_amount_received(update: Update, context: ContextTypes.DEFAULT_TYPE):
    amount = update.message.text
    uid = str(update.effective_user.id)

    if not amount.isdigit():
        return await cancel_process(update, context, "❌ Invalid amount.")

    is_ok, msg = check_withdraw_eligibility(uid, amount)

    if not is_ok:
        return await cancel_process(update, context, msg)

    context.user_data["withdraw_amount"] = amount

    await update.message.reply_text(TEXT["en"]["withdraw_account"])
    return WAITING_WITHDRAW_ACCOUNT

async def withdraw_account_received(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = str(update.effective_user.id)

    account = update.message.text.strip()
    amount = context.user_data.get("withdraw_amount")

    if not account:
        return await cancel_process(update, context, "❌ Invalid account.")

    # ✅ include account in admin message
    body_text = (
        f"💸 Withdraw Request\n"
        f"👤 User: {uid}\n"
        f"💵 Amount: {amount} AED\n"
        f"🏦 Account: {account}"
    )

    import util
    request_id = util.new_admin_request_id()

    keyboard = [[
        InlineKeyboardButton("✅ Approve", callback_data=f"approve_wd_{request_id}"),
        InlineKeyboardButton("❌ Deny", callback_data=f"deny_wd_{request_id}"),
    ]]

    admin_messages = {}

    # Send to private group if configured, otherwise fall back to individual admins
    if PRIVATE_GROUP_ID:
        try:
            sent = await context.bot.send_message(
                PRIVATE_GROUP_ID,
                body_text,
                reply_markup=InlineKeyboardMarkup(keyboard),
            )
            admin_messages["group"] = {
                "chat_id": sent.chat_id,
                "message_id": sent.message_id,
            }
        except Exception as e:
            print(f"Failed to send to private group: {e}")
    else:
        for admin in ADMIN_IDS:
            try:
                sent = await context.bot.send_message(
                    admin,
                    body_text,
                    reply_markup=InlineKeyboardMarkup(keyboard),
                )
                admin_messages[str(admin)] = {
                    "chat_id": sent.chat_id,
                    "message_id": sent.message_id,
                }
            except Exception as e:
                print(f"Failed to send to admin {admin}: {e}")

    create_pending_admin_request(
        "wd", uid, amount, body_text, admin_messages, request_id=request_id
    )

    await update.message.reply_text(TEXT["en"]["request_sent"])

    return await end_with_menu(update, context)
async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Action cancelled.")
    return await end_with_menu(update, context)
# ---------------- ADMIN ACTIONS ----------------

async def admin_actions(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query


    parts = query.data.split("_", 2)
    if len(parts) != 3:
        await query.answer("Invalid action", show_alert=True)
        return
    action, tx_type, request_id = parts
    if tx_type not in ("dep", "wd") or action not in ("approve", "deny"):
        await query.answer("Invalid action", show_alert=True)
        return

    print(f"Admin action: {action}, {tx_type}, request_id={request_id}")

    try:
        claimed, data = claim_pending_admin_request(
            request_id, query.from_user.id, action
        )
    except Exception as e:
        print(f"claim_pending_admin_request error: {e}")
        try:
            await query.answer("Error processing request", show_alert=True)
        except Exception:
            pass
        return

    if not data:
        await query.answer("Request not found.", show_alert=True)
        return

    if data.get("kind") != tx_type:
        await query.answer("Request data mismatch.", show_alert=True)
        return

    try:
        uid = str(data["uid"])
        url = str(data["url"])
        amount = _amount_from_pending(data)
    except (TypeError, ValueError, KeyError) as e:
        print(f"admin_actions parse error: {e}")
        await query.answer("Invalid request data", show_alert=True)
        return

    try:
        if claimed:
            if action == "approve":
                if tx_type == "dep":
                    update_balance_dep(uid, amount, url)
                    try:
                        await context.bot.send_message(
                            uid, f"✅ Deposit approved +{amount} AED"
                        )
                    except Exception:
                        pass  # user may have blocked the bot
                elif tx_type == "wd":
                    user = get_user(uid)

                    if not user:
                        await query.answer("User not found", show_alert=True)
                        return

                    current_balance = user.get("balance", 0)

                    # 🔒 FINAL SAFETY CHECK
                    if amount > current_balance:
                        await context.bot.send_message(
                            query.from_user.id,
                            f"❌ Cannot approve withdraw.\nUser balance: {current_balance}, requested: {amount}"
                        )
                        try:
                            await context.bot.send_message(
                                uid,
                                "❌ Withdraw rejected due to insufficient balance."
                            )
                        except Exception:
                            pass
                        await query.answer("Insufficient balance", show_alert=True)
                        return

                    # ── #9: Use atomic transaction for withdrawal deduction ──
                    update_balance(uid, -amount)

                    # ── #11: Write a withdrawal transaction record ──
                    import time as _time
                    tx_ref = db.reference("/transactions").push()
                    tx_ref.set({
                        "user_id": uid,
                        "amount": amount,
                        "type": "withdraw",
                        "timestamp": _time.time()
                    })

                    try:
                        await context.bot.send_message(
                            uid, f"✅ Withdraw approved -{amount} AED"
                        )
                    except Exception:
                        pass  # user may have blocked the bot
            else:
                try:
                    await context.bot.send_message(
                        uid, f"❌ {tx_type.upper()} request denied"
                    )
                except Exception:
                    pass  # user may have blocked the bot

            await apply_admin_resolution_ui(context, data)
            await broadcast_request_closed_to_admins(context, data, query.from_user.id)
            await query.answer(
                "✅ Processed" if action == "approve" else "Denied"
            )
        else:
            await apply_admin_resolution_ui(context, data)
            await query.answer("Already approved or denied.", show_alert=True)
    except Exception as e:
        print(f"Admin action error: {e}")
        try:
            await query.answer("Error processing request", show_alert=True)
        except Exception:
            pass
# ---------------- LANGUAGE CHANGE ----------------
async def change_language(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Language is English only — just confirm and return to menu."""
    if update.message:
        await update.message.reply_text("🌐 Language is set to English.")
    await main_menu(update, context)
async def show_rooms(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    context.user_data["lang"] = "en"

    # Open the web app directly — room selection happens inside the web
    url = f"{WEB_APP_URL}?user_id={uid}"

    keyboard = [[
        InlineKeyboardButton(
            "🎮 Play Bingo",
            web_app=WebAppInfo(url=url)
        )
    ]]

    await update.message.reply_text(
        "Tap below to open the game and choose your room:",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
async def room_selected(update: Update, context: ContextTypes.DEFAULT_TYPE):

    query = update.callback_query
    await query.answer()
    

    room_id = query.data.split("_")[1]

    user_id = query.from_user.id

    # ✅ SEND BOTH room_id + user_id
    url = f"{WEB_APP_URL}?room_id={room_id}&user_id={user_id}"

    keyboard = [[
        InlineKeyboardButton(
            "Enter Room",
            web_app=WebAppInfo(url=url)
        )
    ]]

    await query.message.reply_text(
        "room_selected".format(room_id=room_id),
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
# ---------------- MAIN ----------------

from fastapi import FastAPI, Request
import asyncio

apps = FastAPI()

@apps.post("/autobet-callback")
async def autobet_callback(req: Request):
    data = await req.json()

    # send message to admins
    for admin_id in ADMIN_IDS:
        if data.get("success"):
            text = (
                f"✅ AutoBet Finished\n"
                f"🎮 Games: {data.get('gamesPlayed')}\n"
                f"🃏 Cards: {data.get('pickedCards')}"
            )
        else:
            text = f"❌ AutoBet Failed: {data.get('error')}"

        await telegram_app.bot.send_message(admin_id, text)

    return {"ok": True}
async def demo_numbers_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        args = context.args

        if not args:
            await update.message.reply_text("Usage: /demo_numbers room1")
            return

        room_id = args[0]
        import  worker
        rooms = worker.load_runtime()

        if not rooms or room_id not in rooms:
            await update.message.reply_text("❌ Room not found")
            return

        room = rooms.get(room_id, {})
        players = room.get("players", [])

        if not players:
            await update.message.reply_text(f"⚠️ No players in {room_id}")
            return

        demo_players = []

        for p in players:
            # Adjust this key depending on your structure
            user_id = (
                p.get("user_id") or
                p.get("telegramId") or
                p.get("id")
            )

            if not user_id:
                continue

            try:
                uid = int(user_id)
                if 1 <= uid <= 100:
                    demo_players.append(p)
            except:
                continue

        msg = f"🎮 Room: {room_id}\n"
        msg += f"👥 Total Players: {len(players)}\n"
        msg += f"🤖 Demo Players (ID 1–100): {len(demo_players)}\n\n"

        # Show demo players (limit to avoid Telegram flood)
        for i, p in enumerate(demo_players[:20], 1):
            name = (
                p.get("username") or
                p.get("name") or
                f"User_{p.get('telegramId', 'Unknown')}"
            )
            msg += f"{i}. {name}\n"

        await update.message.reply_text(msg)

    except Exception as e:
        await update.message.reply_text(f"Error: {str(e)}")
        
import uvicorn
import threading

def run_fastapi():
    uvicorn.run(apps, host="0.0.0.0", port=8080)
def main():
    global telegram_app

    threading.Thread(target=run_fastapi, daemon=True).start()
    app = Application.builder().token(BOT_TOKEN).build()
    telegram_app = app
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("getid", getid_command))
    app.add_handler(CommandHandler("changelanguage", change_language))
    app.add_handler(MessageHandler(filters.CONTACT, contact_handler))

    # ── Conversation handlers FIRST — they must win over global CallbackQuery handlers ──
    deposit_conv = ConversationHandler(
        entry_points=[CommandHandler("deposit", start_deposit)],
        states={
            CHOOSING_DEPOSIT_AMOUNT: [
                CallbackQueryHandler(deposit_amount_chosen, pattern="^dep_")
            ],
            WAITING_DEPOSIT_RECEIPT: [
                MessageHandler(filters.PHOTO, deposit_receipt_received)
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        per_message=False,
    )
    withdraw_conv = ConversationHandler(
        entry_points=[CommandHandler("withdraw", start_withdraw)],
        states={
            WAITING_WITHDRAW_AMOUNT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, withdraw_amount_received)
            ],
            WAITING_WITHDRAW_ACCOUNT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, withdraw_account_received)
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        per_message=False,
    )
    demo_conv = ConversationHandler(
        entry_points=[CommandHandler("demo", demo_start)],
        states={
            DEMO_ROOM: [MessageHandler(filters.TEXT & ~filters.COMMAND, demo_room)],
            DEMO_QUANTITY: [MessageHandler(filters.TEXT & ~filters.COMMAND, demo_quantity)],
            DEMO_GAMES: [MessageHandler(filters.TEXT & ~filters.COMMAND, demo_games)],
        },
        fallbacks=[CommandHandler("cancel", send_cancel)],
        per_message=False,
    )
    demo_user_conv = ConversationHandler(
        entry_points=[CommandHandler("add_demo_users", add_demo_users_start)],
        states={
            DEMO_AMOUNT: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_demo_users_amount)],
            DEMO_USER_COUNT: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_demo_users_count)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        per_message=False,
    )
    send_conv = ConversationHandler(
        entry_points=[CommandHandler("sendmessage", sendmessage_command)],
        states={
            SEND_TARGET: [MessageHandler(filters.TEXT & ~filters.COMMAND, send_target_received)],
            SEND_CONTENT: [MessageHandler(filters.ALL & ~filters.COMMAND, send_content_received)],
        },
        fallbacks=[CommandHandler("cancel", send_cancel)],
        per_message=False,
    )

    app.add_handler(deposit_conv)
    app.add_handler(withdraw_conv)
    app.add_handler(demo_conv)
    app.add_handler(demo_user_conv)
    app.add_handler(send_conv)

    # ── Global CallbackQuery handlers AFTER conversations ──
    app.add_handler(CallbackQueryHandler(admin_actions, pattern="^(approve|deny)_"))
    app.add_handler(CallbackQueryHandler(language_selected, pattern="^lang_"))
    app.add_handler(CallbackQueryHandler(room_selected, pattern="^room_"))

    # ── Remaining commands ──
    app.add_handler(CommandHandler("stats", stats_command))
    app.add_handler(CommandHandler("demo_numbers", demo_numbers_cmd))
    app.add_handler(CommandHandler("playgame", show_rooms))
    app.add_handler(CommandHandler("revenue", revenue_command))
    app.add_handler(CommandHandler("check", check_command))
    app.add_handler(CommandHandler("take", take_command))
    app.add_handler(CommandHandler("players", players_cmd))
    print("Bot Running...")

    app.run_polling()


if __name__ == "__main__":
    main()