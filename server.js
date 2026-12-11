/**
 * server.js — Single web service
 *  - Serves frontend static files (./frontend)
 *  - Socket.IO game events
 *  - REST API (/room/:id/state, /rooms, /user/:id)
 *  - Telegram bot webhook (/webhook)
 */

import "dotenv/config";
import express from "express";
import { createServer } from "http";
import { Server } from "socket.io";
import { fileURLToPath } from "url";
import path from "path";

import {
  loadRuntime, ROOM_RUNTIME, buildRoomState,
  pickCard, unpickCard, bingoCalled, processRooms, getUser,
  generateCard, isValidCardId,
} from "./worker.js";

import { handleUpdate, registerWebhook } from "./bot.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PORT = process.env.PORT || 3000;

const app = express();
const httpServer = createServer(app);
const io = new Server(httpServer, { cors: { origin: "*" } });

app.use(express.json());

// ── Static frontend ──────────────────────────────────────
app.use(express.static(path.join(__dirname, "frontend")));

// ── Telegram Webhook ─────────────────────────────────────
app.post("/webhook", async (req, res) => {
  res.sendStatus(200); // ack immediately
  try { await handleUpdate(req.body); } catch (e) { console.error("webhook error:", e.message); }
});

// ── REST API ─────────────────────────────────────────────
app.get("/rooms", (req, res) => {
  const rooms = Object.entries(ROOM_RUNTIME).map(([id, r]) => ({
    room_id:    id,
    bet_amount: r.betAmount || 0,
    players:    (r.players || []).length,
    state:      r.state || "waiting",
  }));
  res.json(rooms);
});

app.get("/room/:id/state", (req, res) => {
  const state = buildRoomState(req.params.id);
  if (!state.exists && state.exists !== undefined && !ROOM_RUNTIME[req.params.id]) {
    return res.status(404).json(state);
  }
  res.json(state);
});

app.post("/room/:id/pick", async (req, res) => {
  const { user_id, card_id, bet_amount } = req.body || {};
  const [ok, reason] = await pickCard(req.params.id, user_id, card_id, bet_amount);
  if (ok) io.to(req.params.id).emit("state_update", buildRoomState(req.params.id));
  res.json({ success: ok, reason });
});

app.post("/room/:id/unpick", (req, res) => {
  const { user_id, card_id } = req.body || {};
  const ok = unpickCard(req.params.id, user_id, card_id);
  if (ok) io.to(req.params.id).emit("state_update", buildRoomState(req.params.id));
  res.json({ success: ok });
});

app.post("/room/:id/bingo", async (req, res) => {
  const { user_id, card_id, pattern } = req.body || {};
  const ok = await bingoCalled(req.params.id, card_id, pattern, user_id);
  if (ok) io.to(req.params.id).emit("state_update", buildRoomState(req.params.id));
  res.json({ success: ok });
});

app.get("/user/:id", async (req, res) => {
  const user = await getUser(req.params.id);
  if (!user) return res.json({ exists: false });
  res.json({
    exists: true,
    user_id: req.params.id,
    balance: user.balance || 0,
    username: user.username,
    phone: user.phoneNumber,
    gamesPlayed: user.gamesPlayed || 0,
    gamesWon: user.gamesWon || 0,
    totalWinnings: user.totalWinnings || 0,
    lang: user.lang || "en",
  });
});

// All cards in one shot — cached after first build
let _cardsCache = null;
app.get("/cards", (req, res) => {
  if (!_cardsCache) {
    const result = {};
    for (let n = 1; n <= 500; n++) {
      result["card" + String(n).padStart(3, "0")] = generateCard(n);
    }
    _cardsCache = JSON.stringify(result);
  }
  res.setHeader("Content-Type", "application/json");
  res.setHeader("Cache-Control", "public, max-age=86400");
  res.send(_cardsCache);
});

// Single card — kept for ad-hoc use
app.get("/card/:id", (req, res) => {
  const id = req.params.id;
  if (!isValidCardId(id)) return res.status(404).json({ error: "invalid card" });
  res.json(generateCard(parseInt(id.replace("card", ""), 10)));
});

// ── Socket.IO ────────────────────────────────────────────
const _rateLast = {};
function isRateLimited(uid) {
  const now = Date.now();
  if (now - (_rateLast[uid] || 0) < 500) return true;
  _rateLast[uid] = now;
  return false;
}

io.on("connection", (socket) => {
  socket.on("join_room", ({ room_id }) => {
    socket.join(room_id);
    if (ROOM_RUNTIME[room_id]) {
      socket.emit("state_update", buildRoomState(room_id));
    }
  });

  socket.on("leave_room", ({ room_id }) => socket.leave(room_id));

  socket.on("pick", async ({ room_id, user_id, card_id, bet_amount }) => {
    if (isRateLimited(user_id)) {
      socket.emit("pick_result", { success: false, card_id, reason: "rate_limited" });
      return;
    }
    const [ok, reason] = await pickCard(room_id, user_id, card_id, bet_amount);
    if (ok) io.to(room_id).emit("state_update", buildRoomState(room_id));
    socket.emit("pick_result", { success: ok, card_id, reason });
  });

  socket.on("unpick", ({ room_id, user_id, card_id }) => {
    const ok = unpickCard(room_id, user_id, card_id);
    if (ok) io.to(room_id).emit("state_update", buildRoomState(room_id));
    socket.emit("unpick_result", { success: ok, card_id });
  });

  socket.on("bingo", async ({ room_id, user_id, card_id, pattern }) => {
    console.log("bingo called")
    if (isRateLimited(user_id)) {
      socket.emit("bingo_result", { success: false, reason: "rate_limited" });
      return;
    }
    const ok = await bingoCalled(room_id, card_id, pattern, user_id);
    if (ok) io.to(room_id).emit("state_update", buildRoomState(room_id));
    socket.emit("bingo_result", { success: ok });
  });
});

// ── Game loop ─────────────────────────────────────────────
let gameLoopStarted = false;

// ── Start ─────────────────────────────────────────────────
loadRuntime().then(() => {
  // Pre-build cards cache
  if (!_cardsCache) {
    const result = {};
    for (let n = 1; n <= 500; n++) {
      result["card" + String(n).padStart(3, "0")] = generateCard(n);
    }
    _cardsCache = JSON.stringify(result);
    console.log("Cards cache built");
  }
  httpServer.listen(PORT, () => {
    console.log(`Server running on port ${PORT}`);
    if (process.env.WEB_APP_URL && process.env.BOT_TOKEN) {
      registerWebhook(process.env.WEB_APP_URL).catch(console.error);
    }
    // Start game loop only after runtime is loaded
    if (!gameLoopStarted) {
      gameLoopStarted = true;
      setInterval(() => processRooms(io).catch(console.error), 300);
    }
  });
});
