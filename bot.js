/**
 * bot.js — Telegram bot via webhook
 * handleUpdate(body) is called by server.js on each incoming webhook POST.
 * No polling, no separate process.
 */

import { getFirebaseToken } from "./firebase_auth.js";
import fs from "fs";
import crypto from "crypto";

const BOT_TOKEN      = process.env.BOT_TOKEN;
const ADMIN_IDS      = (process.env.ADMIN_IDS || "").split(",").filter(Boolean).map(Number);
const WEB_APP_URL    = process.env.WEB_APP_URL || "";
const BOTIM_NUMBER   = process.env.BOTIM_NUMBER || "";
const PUBLIC_GROUP   = process.env.PUBLIC_GROUP_LINK || "";
const PRIVATE_GROUP  = parseInt(process.env.PRIVATE_GROUP_ID || "0", 10) || null;
const DB_URL         = "https://project362-3b8b7-default-rtdb.firebaseio.com";

// ── Telegram API helper ──────────────────────────────────
async function tg(method, body) {
  const res = await fetch(`https://api.telegram.org/bot${BOT_TOKEN}/${method}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return res.json();
}

// ── Firebase REST helpers ────────────────────────────────
async function dbGet(path) {
  const token = await getFirebaseToken();
  const res = await fetch(`${DB_URL}${path}.json?auth=${token}`);
  if (!res.ok) return null;
  return res.json();
}
async function dbSet(path, data) {
  const token = await getFirebaseToken();
  await fetch(`${DB_URL}${path}.json?auth=${token}`, {
    method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
  });
}
async function dbUpdate(path, data) {
  const token = await getFirebaseToken();
  await fetch(`${DB_URL}${path}.json?auth=${token}`, {
    method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
  });
}
async function dbPush(path, data) {
  const token = await getFirebaseToken();
  const res = await fetch(`${DB_URL}${path}.json?auth=${token}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
  });
  return res.json();
}

// ── Helpers ──────────────────────────────────────────────
function isAdmin(uid) { return ADMIN_IDS.includes(Number(uid)); }

async function getUser(uid) { return dbGet(`/users/${uid}`); }

async function sendMenu(chatId) {
  await tg("sendMessage", {
    chat_id: chatId,
    text: `📋 Main Menu\n\n🎮 Play → /playgame\n💰 Deposit → /deposit\n💸 Withdraw → /withdraw`,
    reply_markup: PUBLIC_GROUP ? {
      inline_keyboard: [[{ text: "📢 Join our Channel", url: PUBLIC_GROUP }]],
    } : undefined,
  });
}

// ── Conversation state (in-memory, ephemeral) ────────────
// { chatId: { step, data } }
const convState = {};

function getConv(chatId) { return convState[chatId] || {}; }
function setConv(chatId, state) { convState[chatId] = state; }
function clearConv(chatId) { delete convState[chatId]; }

// ── Admin: pending deposit/withdraw requests ─────────────
function reqKey() { return crypto.randomBytes(6).toString("hex"); }

async function sendToAdmins(text, inlineKeyboard) {
  const msgs = {};
  const targets = PRIVATE_GROUP ? [PRIVATE_GROUP] : ADMIN_IDS;
  for (const id of targets) {
    const r = await tg("sendMessage", {
      chat_id: id,
      text,
      reply_markup: inlineKeyboard ? { inline_keyboard: inlineKeyboard } : undefined,
    });
    if (r.ok) {
      msgs[String(id)] = { chat_id: id, message_id: r.result.message_id };
    } else {
      console.error(`sendToAdmins failed for ${id}:`, JSON.stringify(r));
    }
  }
  return msgs;
}

async function closeAdminRequest(reqId, action, adminId) {
  const req = await dbGet(`/admin_requests/${reqId}`);
  if (!req) {
    console.error(`closeAdminRequest: request ${reqId} not found`);
    return null;
  }
  if (req.status !== "pending") {
    console.log(`closeAdminRequest: request ${reqId} already ${req.status}`);
    return null;
  }
  const status = action === "approve" ? "approved" : "denied";
  await dbUpdate(`/admin_requests/${reqId}`, { status, processed_by: String(adminId) });

  // Edit all admin messages to remove buttons
  const label = status === "approved" ? "✅ Approved" : "❌ Denied";
  for (const [, msg] of Object.entries(req.messages || {})) {
    try {
      if (msg.is_photo) {
        await tg("editMessageCaption", {
          chat_id: msg.chat_id, message_id: msg.message_id,
          caption: `${req.body_text}\n\n────────\n${label} — closed.`,
        });
      } else {
        await tg("editMessageText", {
          chat_id: msg.chat_id, message_id: msg.message_id,
          text: `${req.body_text}\n\n────────\n${label} — closed.`,
        });
      }
    } catch (e) {
      console.error("editMessage failed:", e.message);
    }
  }
  return req;
}

// ── Main update dispatcher ───────────────────────────────
export async function handleUpdate(update) {
  if (update.callback_query) return handleCallbackQuery(update.callback_query);
  const msg = update.message;
  if (!msg) return;

  const chatId = msg.chat.id;
  const userId = String(msg.from.id);
  const text   = msg.text || "";
  const conv   = getConv(chatId);

  // ── Contacts (registration) ──────────────────────────
  if (msg.contact) {
    const existing = await getUser(userId);
    if (existing) {
      await tg("sendMessage", { chat_id: chatId, text: "You are already registered." });
      return sendMenu(chatId);
    }
    const now = new Date().toISOString();
    await dbSet(`/users/${userId}`, {
      balance: 0, created_at: now, createdAt: now,
      gamesPlayed: 0, gamesWon: 0, lang: "en",
      phoneNumber: msg.contact.phone_number,
      telegramId: userId, totalWinnings: 0, updatedAt: now,
      username: msg.from.username || msg.from.first_name,
    });
    await tg("sendMessage", { chat_id: chatId, text: "Registration successful! 🎉" });
    clearConv(chatId);
    return sendMenu(chatId);
  }

  // ── Conversation steps ────────────────────────────────
  if (conv.step === "deposit_receipt") return handleDepositReceipt(msg, userId, chatId, conv);
  if (conv.step === "withdraw_amount") return handleWithdrawAmount(msg, userId, chatId, text);
  if (conv.step === "withdraw_account") return handleWithdrawAccount(msg, userId, chatId, text, conv);
  if (conv.step === "send_target")  return handleSendTarget(msg, chatId, text);
  if (conv.step === "send_content") return handleSendContent(msg, chatId, userId, conv);
  if (conv.step === "demo_room")    return handleDemoRoom(msg, chatId, text);
  if (conv.step === "demo_qty")     return handleDemoQty(msg, chatId, text, conv);
  if (conv.step === "demo_games")   return handleDemoGames(msg, chatId, text, conv);

  // ── Commands ──────────────────────────────────────────
  if (text === "/start") return handleStart(msg, userId, chatId);
  if (text === "/playgame") return handlePlay(chatId, userId);
  if (text === "/deposit")  return handleDepositStart(chatId, userId);
  if (text === "/withdraw") return handleWithdrawStart(chatId, userId);
  if (text === "/changelanguage") {
    await tg("sendMessage", { chat_id: chatId, text: "Only English is supported." });
    return;
  }
  if (text === "/menu") return sendMenu(chatId);
  if (text === "/revenue")   return isAdmin(userId) ? handleRevenue(chatId) : null;
  if (text === "/stats")     return isAdmin(userId) ? handleStats(chatId) : null;
  if (text === "/players")   return isAdmin(userId) ? handlePlayers(chatId) : null;
  if (text.startsWith("/check ")) return isAdmin(userId) ? handleCheck(chatId, text.split(" ")[1]) : null;
  if (text.startsWith("/take "))  return isAdmin(userId) ? handleTake(chatId, parseFloat(text.split(" ")[1])) : null;
  if (text === "/send")  return isAdmin(userId) ? (setConv(chatId, { step: "send_target" }), tg("sendMessage", { chat_id: chatId, text: "Enter username, Telegram ID, or 'all':" })) : null;
  if (text === "/demo")  return isAdmin(userId) ? (setConv(chatId, { step: "demo_room" }), tg("sendMessage", { chat_id: chatId, text: "Enter roomId (e.g. room1):" })) : null;
  if (text === "/getid") return tg("sendMessage", { chat_id: chatId, text: `Chat ID: \`${chatId}\``, parse_mode: "Markdown" });
  if (text === "/testgroup") return isAdmin(Number(userId)) ? handleTestGroup(chatId) : null;
}

// ── /start ───────────────────────────────────────────────
async function handleStart(msg, userId, chatId) {
  const existing = await getUser(userId);
  if (existing) {
    await tg("sendMessage", { chat_id: chatId, text: "You are already registered." });
    return sendMenu(chatId);
  }
  await tg("sendMessage", {
    chat_id: chatId,
    text: "Welcome! Share your contact to register.",
    reply_markup: {
      keyboard: [[{ text: "📱 Share Contact", request_contact: true }]],
      resize_keyboard: true, one_time_keyboard: true,
    },
  });
}

// ── /playgame ────────────────────────────────────────────
async function handlePlay(chatId, userId) {
  const user = await getUser(userId);
  if (!user) {
    return tg("sendMessage", { chat_id: chatId, text: "Please register first with /start" });
  }
  if (!WEB_APP_URL) {
    return tg("sendMessage", { chat_id: chatId, text: "Game URL not configured." });
  }
  // Fetch rooms from our own server
  const rooms = await fetch(`http://localhost:${process.env.PORT || 3000}/rooms`).then(r => r.json()).catch(() => []);
  if (!rooms.length) {
    return tg("sendMessage", { chat_id: chatId, text: "No rooms available right now." });
  }
  const keyboard = rooms.map((r) => ([{
    text: `${r.bet_amount} ETB (${r.players} players)`,
    web_app: { url: `${WEB_APP_URL}?room_id=${r.room_id}&user_id=${userId}` },
  }]));
  return tg("sendMessage", {
    chat_id: chatId,
    text: "Choose a room:",
    reply_markup: { inline_keyboard: keyboard },
  });
}

// ── Deposit ───────────────────────────────────────────────
async function handleDepositStart(chatId, userId) {
  const user = await getUser(userId);
  if (!user) return tg("sendMessage", { chat_id: chatId, text: "Register first with /start" });
  const keyboard = [5, 10, 20, 50, 100].map((a) => [{ text: String(a), callback_data: `dep_${a}` }]);
  return tg("sendMessage", { chat_id: chatId, text: "Choose deposit amount (ETB):", reply_markup: { inline_keyboard: keyboard } });
}

async function handleDepositReceipt(msg, userId, chatId, conv) {
  if (!msg.photo) {
    await tg("sendMessage", { chat_id: chatId, text: "Please send a photo screenshot." });
    return;
  }
  const amount   = conv.amount;
  const fileId   = msg.photo[msg.photo.length - 1].file_id;
  const user     = await getUser(userId) || {};
  const username = user.username || "N/A";
  const phone    = user.phoneNumber || "N/A";
  const rid      = reqKey();
  const bodyText = `💰 Deposit Request\n👤 User: ${userId}\n🔖 @${username}\n📱 ${phone}\n💵 ${amount} ETB`;
  const keyboard = [[
    { text: "✅ Approve", callback_data: `approve_dep_${rid}` },
    { text: "❌ Deny",    callback_data: `deny_dep_${rid}` },
  ]];
  const targets = PRIVATE_GROUP ? [PRIVATE_GROUP] : ADMIN_IDS;
  const msgs = {};
  for (const id of targets) {
    const r = await tg("sendPhoto", { chat_id: id, photo: fileId, caption: bodyText, reply_markup: { inline_keyboard: keyboard } });
    if (r.ok) {
      msgs[String(id)] = { chat_id: id, message_id: r.result.message_id, is_photo: true };
    } else {
      console.error(`sendPhoto to admin ${id} failed:`, JSON.stringify(r));
    }
  }
  await dbSet(`/admin_requests/${rid}`, { kind: "dep", uid: userId, amount, body_text: bodyText, status: "pending", messages: msgs });
  clearConv(chatId);
  await tg("sendMessage", { chat_id: chatId, text: "✅ Request sent. You'll be notified." });
  await sendMenu(chatId);
}

// ── Withdraw ──────────────────────────────────────────────
async function handleWithdrawStart(chatId, userId) {
  const user = await getUser(userId);
  if (!user) return tg("sendMessage", { chat_id: chatId, text: "Register first." });
  if (!user.lastWinDate) return tg("sendMessage", { chat_id: chatId, text: "❌ You must win a game before withdrawing." });
  setConv(chatId, { step: "withdraw_amount" });
  return tg("sendMessage", { chat_id: chatId, text: "Enter withdrawal amount (ETB):" });
}

async function handleWithdrawAmount(msg, userId, chatId, text) {
  const amount = parseFloat(text);
  if (!amount || amount < 5 || amount > 10000) {
    return tg("sendMessage", { chat_id: chatId, text: "Enter a valid amount (5–10000):" });
  }
  const user = await getUser(userId);
  if ((user?.balance || 0) < amount) {
    clearConv(chatId);
    return tg("sendMessage", { chat_id: chatId, text: "❌ Insufficient balance." });
  }
  setConv(chatId, { step: "withdraw_account", amount });
  return tg("sendMessage", { chat_id: chatId, text: "Send your Telebirr number or CBE account:" });
}

async function handleWithdrawAccount(msg, userId, chatId, text, conv) {
  const amount  = conv.amount;
  const account = text.trim();
  const user    = await getUser(userId) || {};
  const rid     = reqKey();
  const bodyText = `💸 Withdraw Request\n👤 User: ${userId}\n🔖 @${user.username || "N/A"}\n💵 ${amount} ETB\n🏦 ${account}`;
  const keyboard = [[
    { text: "✅ Approve", callback_data: `approve_wd_${rid}` },
    { text: "❌ Deny",    callback_data: `deny_wd_${rid}` },
  ]];
  const msgs = await sendToAdmins(bodyText, keyboard);
  await dbSet(`/admin_requests/${rid}`, { kind: "wd", uid: userId, amount, body_text: bodyText, status: "pending", messages: msgs });
  clearConv(chatId);
  await tg("sendMessage", { chat_id: chatId, text: "✅ Withdraw request sent." });
  await sendMenu(chatId);
}

// ── Callback queries ──────────────────────────────────────
async function handleCallbackQuery(query) {
  const chatId  = query.message.chat.id;
  const adminId = query.from.id;
  const data    = query.data;

  await tg("answerCallbackQuery", { callback_query_id: query.id });

  // Deposit amount selection
  if (data.startsWith("dep_") && !data.includes("approve") && !data.includes("deny")) {
    const amount = parseInt(data.split("_")[1], 10);
    const userId = String(query.from.id);
    if (![5, 10, 20, 50, 100].includes(amount)) return;
    setConv(chatId, { step: "deposit_receipt", amount });
    await tg("editMessageText", {
      chat_id: chatId, message_id: query.message.message_id,
      text: `💰 ${amount} ETB\n\nSend a screenshot of your payment.\n to ${BOTIM_NUMBER}`,
    });
    return;
  }

  // Admin approve/deny
  if (data.startsWith("approve_") || data.startsWith("deny_")) {
    if (!isAdmin(adminId)) {
      console.log(`Non-admin ${adminId} tried to approve/deny`);
      return;
    }
    // Format: "approve_dep_<rid>" or "deny_wd_<rid>"
    const firstUnderscore  = data.indexOf("_");
    const secondUnderscore = data.indexOf("_", firstUnderscore + 1);
    const action = data.slice(0, firstUnderscore);           // "approve" or "deny"
    const kind   = data.slice(firstUnderscore + 1, secondUnderscore); // "dep" or "wd"
    const rid    = data.slice(secondUnderscore + 1);         // the full rid

    console.log(`Admin ${adminId} ${action} on ${kind} request ${rid}`);
    const req = await closeAdminRequest(rid, action, adminId);
    if (!req) return;

    if (action === "approve") {
      if (kind === "dep") {
        // Credit balance
        const bal = (await dbGet(`/users/${req.uid}/balance`)) || 0;
        await dbSet(`/users/${req.uid}/balance`, bal + req.amount);
        await dbPush("/deposits", { userId: req.uid, amount: req.amount, status: "approved", date: new Date().toISOString() });
        await tg("sendMessage", { chat_id: parseInt(req.uid, 10), text: `✅ Deposit of ${req.amount} ETB approved!` });
      } else {
        // Deduct balance
        const bal = (await dbGet(`/users/${req.uid}/balance`)) || 0;
        await dbSet(`/users/${req.uid}/balance`, Math.max(0, bal - req.amount));
        await dbPush("/transactions", { user_id: req.uid, amount: req.amount, type: "withdraw", timestamp: Date.now() / 1000 });
        await tg("sendMessage", { chat_id: parseInt(req.uid, 10), text: `✅ Withdraw of ${req.amount} ETB approved!` });
      }
    } else {
      await tg("sendMessage", { chat_id: parseInt(req.uid, 10), text: `❌ Your ${kind === "dep" ? "deposit" : "withdrawal"} request was denied.` });
    }
    return;
  }
}

// ── Admin commands ────────────────────────────────────────
async function handleRevenue(chatId) {
  const revenue = await dbGet("/revenue") || {};
  const now = Date.now();
  let daily = 0, weekly = 0, monthly = 0;
  for (const v of Object.values(revenue)) {
    if (v.drawned !== false) continue;
    const a = v.amount || 0;
    const ms = now - v.datetime;
    if (ms < 86400000)  daily += a;
    if (ms < 604800000) weekly += a;
    if (ms < 2592000000) monthly += a;
  }
  await tg("sendMessage", { chat_id: chatId, text: `📊 Revenue (undrawned)\nDaily: ${daily.toFixed(2)}\nWeekly: ${weekly.toFixed(2)}\nMonthly: ${monthly.toFixed(2)}` });
}

async function handleStats(chatId) {
  const users = await dbGet("/users") || {};
  let totalBal = 0;
  for (const [uid, u] of Object.entries(users)) {
    if (!isNaN(uid) && uid >= 1 && uid <= 100) continue;
    totalBal += u.balance || 0;
  }
  const deposits = await dbGet("/deposits") || {};
  let totalDep = 0;
  for (const d of Object.values(deposits)) totalDep += d.amount || 0;
  const txs = await dbGet("/transactions") || {};
  let totalWd = 0;
  for (const t of Object.values(txs)) if (t.type === "withdraw") totalWd += t.amount || 0;
  await tg("sendMessage", { chat_id: chatId, text: `📊 Stats\nTotal Balance: ${totalBal.toFixed(2)}\nTotal Deposits: ${totalDep.toFixed(2)}\nTotal Withdraws: ${totalWd.toFixed(2)}\nRevenue: ${(totalDep - totalWd).toFixed(2)}` });
}

async function handlePlayers(chatId) {
  const users = await dbGet("/users") || {};
  const total = Object.keys(users).length;
  const today = new Date().toDateString();
  let todayCount = 0;
  for (const u of Object.values(users)) {
    if (u.created_at && new Date(u.created_at).toDateString() === today) todayCount++;
  }
  await tg("sendMessage", { chat_id: chatId, text: `👥 Total Players: ${total}\n📅 Joined Today: ${todayCount}` });
}

async function handleCheck(chatId, userId) {
  const user = await dbGet(`/users/${userId}`);
  if (!user) return tg("sendMessage", { chat_id: chatId, text: "User not found." });
  await tg("sendMessage", {
    chat_id: chatId,
    text: `👤 ${userId}\n🎮 Played: ${user.gamesPlayed || 0}\n🏆 Won: ${user.gamesWon || 0}\n💰 Balance: ${user.balance || 0}`,
  });
}

async function handleTake(chatId, target) {
  if (!target || isNaN(target)) return tg("sendMessage", { chat_id: chatId, text: "Usage: /take <amount>" });
  const revenue = await dbGet("/revenue") || {};
  let total = 0;
  for (const [key, val] of Object.entries(revenue)) {
    if (val.drawned !== false) continue;
    total += val.amount || 0;
    await dbUpdate(`/revenue/${key}`, { drawned: true });
    if (total >= target) break;
  }
  await tg("sendMessage", { chat_id: chatId, text: `💸 Collected: ${total.toFixed(2)} (target: ${target})` });
}

// ── Broadcast ─────────────────────────────────────────────
async function handleSendTarget(msg, chatId, text) {
  setConv(chatId, { step: "send_content", target: text.trim() });
  await tg("sendMessage", { chat_id: chatId, text: "Now send the message:" });
}

async function handleSendContent(msg, chatId, userId, conv) {
  clearConv(chatId);
  let uids = [];
  if (conv.target === "all") {
    const users = await dbGet("/users") || {};
    uids = Object.keys(users);
  } else {
    uids = [conv.target];
  }
  await tg("sendMessage", { chat_id: chatId, text: `⏳ Sending to ${uids.length} user(s)…` });
  let sent = 0;
  for (let i = 0; i < uids.length; i++) {
    try {
      if (msg.text)    await tg("sendMessage",  { chat_id: uids[i], text: msg.text });
      if (msg.photo)   await tg("sendPhoto",    { chat_id: uids[i], photo: msg.photo[msg.photo.length-1].file_id, caption: msg.caption || "" });
      if (msg.video)   await tg("sendVideo",    { chat_id: uids[i], video: msg.video.file_id, caption: msg.caption || "" });
      if (msg.document) await tg("sendDocument", { chat_id: uids[i], document: msg.document.file_id, caption: msg.caption || "" });
      sent++;
    } catch {}
    if ((i + 1) % 25 === 0) await new Promise(r => setTimeout(r, 1100));
  }
  await tg("sendMessage", { chat_id: chatId, text: `✅ Sent to ${sent} users.` });
  await sendMenu(chatId);
}

// ── Demo auto-bet (admin) ─────────────────────────────────
async function handleDemoRoom(msg, chatId, text) {
  setConv(chatId, { step: "demo_qty", room: text.trim() });
  await tg("sendMessage", { chat_id: chatId, text: "Enter quantity:" });
}
async function handleDemoQty(msg, chatId, text, conv) {
  const qty = parseInt(text, 10);
  if (isNaN(qty)) return tg("sendMessage", { chat_id: chatId, text: "Invalid. Enter quantity:" });
  setConv(chatId, { ...conv, step: "demo_games", qty });
  await tg("sendMessage", { chat_id: chatId, text: "How many games:" });
}
async function handleDemoGames(msg, chatId, text, conv) {
  const games = parseInt(text, 10);
  if (isNaN(games)) return tg("sendMessage", { chat_id: chatId, text: "Invalid. Enter games:" });
  clearConv(chatId);
  if (process.env.AUTOBET_API) {
    fetch(process.env.AUTOBET_API, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ roomId: conv.room, quantity: conv.qty, games }),
    }).catch(() => {});
  }
  await tg("sendMessage", { chat_id: chatId, text: "⏳ Demo started!" });
  await sendMenu(chatId);
}

async function handleTestGroup(chatId) {
  const groupId = process.env.PRIVATE_GROUP_ID;
  await tg("sendMessage", { chat_id: chatId, text: `Trying to send to group: ${groupId}` });
  const r = await tg("sendMessage", { chat_id: groupId, text: "✅ Test message from bot" });
  if (r.ok) {
    await tg("sendMessage", { chat_id: chatId, text: `✅ Success! Bot can reach the group.` });
  } else {
    await tg("sendMessage", { chat_id: chatId, text: `❌ Failed: ${r.description}\n\nFix:\n1. Add the bot to the group\n2. Make bot an admin\n3. Send any message in the group first so Telegram registers the chat` });
  }
}

// ── Register webhook on startup ───────────────────────────
export async function registerWebhook(url) {
  const r = await tg("setWebhook", { url: `${url}/webhook` });
  console.log("Webhook set:", r.ok ? "OK" : r.description);
}
