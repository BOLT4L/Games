/**
 * worker.js — Game logic + Firebase helpers
 * No external bingo-card file. Cards are generated deterministically from their number.
 */

import crypto from "crypto";
import fs from "fs";

// ─────────────────────────────────────────────
//  CARD GENERATION
//  generateCard(n) always produces the same 25-number bingo card for card number n.
//  Layout: B(1-15) I(16-30) N(31-45, pos 12 = 0 free) G(46-60) O(61-75)
// ─────────────────────────────────────────────
export function generateCard(cardNumber) {
  // Seed a simple LCG from the card number so the output is deterministic.
  let seed = cardNumber * 2654435761 >>> 0; // Knuth multiplicative hash
  function rand(min, max) {
    seed = (seed * 1664525 + 1013904223) >>> 0;
    return min + (seed % (max - min + 1));
  }
  function pickUnique(min, max, count) {
    const pool = [];
    for (let i = min; i <= max; i++) pool.push(i);
    // Fisher-Yates shuffle (seeded)
    for (let i = pool.length - 1; i > 0; i--) {
      const j = rand(0, i);
      [pool[i], pool[j]] = [pool[j], pool[i]];
    }
    return pool.slice(0, count);
  }
  const cols = [
    pickUnique(1,  15, 5),
    pickUnique(16, 30, 5),
    pickUnique(31, 45, 5),
    pickUnique(46, 60, 5),
    pickUnique(61, 75, 5),
  ];
  // Flatten row-major: B0,I0,N0,G0,O0, B1,I1,N1,G1,O1, ...
  const nums = [];
  for (let row = 0; row < 5; row++) {
    for (let col = 0; col < 5; col++) {
      nums.push(cols[col][row]);
    }
  }
  nums[12] = 0; // free space
  return nums;
}

// Total cards available (card IDs: "card001" … "card500")
export const TOTAL_CARDS = 500;
export function cardIdToNumber(cardId) { return parseInt(cardId.replace("card", ""), 10); }
export function isValidCardId(cardId) {
  const n = cardIdToNumber(cardId);
  return !isNaN(n) && n >= 1 && n <= TOTAL_CARDS;
}
export function getCardNumbers(cardId) { return generateCard(cardIdToNumber(cardId)); }

// ─────────────────────────────────────────────
//  RUNTIME — stored in Firebase /runtime node
//  Falls back to local runtime.json for dev.
// ─────────────────────────────────────────────
const RUNTIME_FILE = "runtime.json";
const FIREBASE_RUNTIME_PATH = "/runtime";

export let ROOM_RUNTIME = {};

// Default room definitions — used only when Firebase has nothing
const DEFAULT_ROOMS = {
  room00: { players: [], cards: {}, pot: 0, betAmount: 1,  state: "waiting", drawn_numbers: [], bingo_locked: false, bingo_called: [], drawing_stopped: false, countdown: 0, winners: [], winner_cards: [] },
  room0:  { players: [], cards: {}, pot: 0, betAmount: 5,  state: "waiting", drawn_numbers: [], bingo_locked: false, bingo_called: [], drawing_stopped: false, countdown: 0, winners: [], winner_cards: [] },
  room1:  { players: [], cards: {}, pot: 0, betAmount: 10, state: "waiting", drawn_numbers: [], bingo_locked: false, bingo_called: [], drawing_stopped: false, countdown: 0, winners: [], winner_cards: [] },
  room2:  { players: [], cards: {}, pot: 0, betAmount: 20, state: "waiting", drawn_numbers: [], bingo_locked: false, bingo_called: [], drawing_stopped: false, countdown: 0, winners: [], winner_cards: [] },
  room3:  { players: [], cards: {}, pot: 0, betAmount: 50, state: "waiting", drawn_numbers: [], bingo_locked: false, bingo_called: [], drawing_stopped: false, countdown: 0, winners: [], winner_cards: [] },
};

export async function loadRuntime() {
  try {
    const data = await dbGet(FIREBASE_RUNTIME_PATH);
    if (data && Object.keys(data).length > 0) {
      ROOM_RUNTIME = data;
      // Reset any mid-game state left from a crash
      for (const r of Object.values(ROOM_RUNTIME)) {
        if (r.state === "playing" || r.state === "countdown") {
          Object.assign(r, { state: "waiting", players: [], cards: {}, pot: 0, drawn_numbers: [], bingo_locked: false, bingo_called: [], drawing_stopped: false, countdown: 0, winners: [], winner_cards: [] });
        }
      }
      console.log("Runtime loaded from Firebase");
      return;
    }
  } catch (e) {
    console.warn("Firebase runtime load failed, trying local file:", e.message);
  }
  // Local fallback for dev
  try {
    ROOM_RUNTIME = JSON.parse(fs.readFileSync(RUNTIME_FILE, "utf8"));
    console.log("Runtime loaded from local file");
  } catch {
    ROOM_RUNTIME = JSON.parse(JSON.stringify(DEFAULT_ROOMS));
    console.log("Runtime initialized with defaults");
  }
}

// Debounced save — at most one Firebase write per second
let _saveTimer = null;
export function saveRuntime() {
  if (_saveTimer) return;
  _saveTimer = setTimeout(async () => {
    _saveTimer = null;
    try {
      await dbSet(FIREBASE_RUNTIME_PATH, ROOM_RUNTIME);
    } catch (e) {
      console.error("saveRuntime error:", e.message);
      // Local fallback
      try { fs.writeFileSync(RUNTIME_FILE, JSON.stringify(ROOM_RUNTIME)); } catch {}
    }
  }, 1000);
}

// ─────────────────────────────────────────────
//  FIREBASE REST HELPERS
// ─────────────────────────────────────────────
import { getFirebaseToken } from "./firebase_auth.js";

const DB_URL = "https://project362-3b8b7-default-rtdb.firebaseio.com";

async function dbGet(path) {
  const token = await getFirebaseToken();
  const res = await fetch(`${DB_URL}${path}.json?auth=${token}`);
  if (!res.ok) return null;
  return res.json();
}

async function dbSet(path, data) {
  const token = await getFirebaseToken();
  await fetch(`${DB_URL}${path}.json?auth=${token}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
}

async function dbUpdate(path, data) {
  const token = await getFirebaseToken();
  await fetch(`${DB_URL}${path}.json?auth=${token}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
}

async function dbPush(path, data) {
  const token = await getFirebaseToken();
  const res = await fetch(`${DB_URL}${path}.json?auth=${token}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
  return res.json(); // { name: "-Nxxx" }
}

// ─────────────────────────────────────────────
//  USER HELPERS
// ─────────────────────────────────────────────
export async function getUser(uid) {
  return dbGet(`/users/${uid}`);
}

export async function deductUserBalance(uid, amount) {
  const user = await dbGet(`/users/${uid}`);
  if (!user) throw new Error("user_not_found");
  const bal = (user.balance || 0) - amount;
  if (bal < 0) throw new Error("insufficient_balance");
  await dbUpdate(`/users/${uid}`, { balance: bal });
  return bal;
}

export async function rewardUser(uid, amount) {
  const user = await dbGet(`/users/${uid}`);
  if (!user) return;
  await dbUpdate(`/users/${uid}`, {
    balance: (user.balance || 0) + amount,
    gamesWon: (user.gamesWon || 0) + 1,
    totalWinnings: (user.totalWinnings || 0) + amount,
    lastWinDate: new Date().toISOString(),
  });
}

export async function incrementGamesPlayed(uid) {
  const val = (await dbGet(`/users/${uid}/gamesPlayed`)) || 0;
  await dbSet(`/users/${uid}/gamesPlayed`, val + 1);
}

// ─────────────────────────────────────────────
//  PICK / UNPICK
// ─────────────────────────────────────────────
export async function pickCard(roomId, userId, cardId, betAmount) {
  if (!isValidCardId(cardId)) return [false, "invalid_card"];

  const user = await dbGet(`/users/${userId}`);
  if (!user) return [false, "user_not_found"];

  const runtime = ROOM_RUNTIME[roomId];
  if (!runtime) return [false, "room_not_found"];

  if (parseFloat(betAmount) !== parseFloat(runtime.betAmount))
    return [false, "invalid_bet_amount"];

  if ((user.balance || 0) < runtime.betAmount)
    return [false, "insufficient_balance"];

  const state = runtime.state || "waiting";
  if (state !== "waiting" && state !== "countdown")
    return [false, "invalid_state"];

  const cards = runtime.cards || {};
  for (const [, c] of Object.entries(cards)) {
    if (c.player_id === userId) return [false, "already_has_card"];
  }
  if (cards[cardId]) return [false, "card_taken"];

  runtime.cards = runtime.cards || {};
  runtime.cards[cardId] = { player_id: userId, numbers: getCardNumbers(cardId) };
  if (!runtime.players.includes(userId)) runtime.players.push(userId);

  return [true, "success"];
}

export function unpickCard(roomId, userId, cardId) {
  const runtime = ROOM_RUNTIME[roomId];
  if (!runtime) return false;
  const cards = runtime.cards || {};
  if (!cards[cardId]) return false;
  if (cards[cardId].player_id !== userId) return false;

  delete cards[cardId];
  const still = Object.values(cards).some((c) => c.player_id === userId);
  if (!still) runtime.players = runtime.players.filter((p) => p !== userId);

  if (runtime.players.length < 2) {
    runtime.state = "waiting";
    runtime.countdown = 0;
    runtime.state_started_at = Date.now() / 1000;
  }
  return true;
}

// ─────────────────────────────────────────────
//  BINGO CHECK
// ─────────────────────────────────────────────
function checkWinningPattern(card, pattern) {
  const marked = new Set(pattern);
  marked.add(0);
  const rows = [
    [0,1,2,3,4],[5,6,7,8,9],[10,11,12,13,14],[15,16,17,18,19],[20,21,22,23,24],
  ];
  for (const r of rows) if (r.every((i) => marked.has(card[i]))) return true;
  const cols = [
    [0,5,10,15,20],[1,6,11,16,21],[2,7,12,17,22],[3,8,13,18,23],[4,9,14,19,24],
  ];
  for (const c of cols) if (c.every((i) => marked.has(card[i]))) return true;
  if ([0,6,12,18,24].every((i) => marked.has(card[i]))) return true;
  if ([4,8,12,16,20].every((i) => marked.has(card[i]))) return true;
  if ([card[0],card[4],card[20],card[24]].every((n) => marked.has(n))) return true;
  return false;
}

export async function bingoCalled(roomId, cardId, patternNumbers, playerId) {
  const runtime = ROOM_RUNTIME[roomId];
  if (!runtime || runtime.state !== "playing") return false;

  const cards = runtime.cards || {};
  const card = cards[cardId];
  if (!card || card.player_id !== playerId) return false;

  runtime.bingo_called = runtime.bingo_called || [];
  runtime.bingo_called.push(playerId);

  const drawnSet = new Set(runtime.drawn_numbers || []);
  for (const n of patternNumbers) {
    if (n === 0) continue;
    if (!card.numbers.includes(n)) return false;
  }
  const validDrawn = patternNumbers.filter((n) => n === 0 || drawnSet.has(n));
  if (validDrawn.length < 5) return false;
  if (!checkWinningPattern(card.numbers, patternNumbers)) return false;

  const user = await getUser(playerId);
  const username = user?.username || "Unknown";
  const now = Date.now() / 1000;

  if (!runtime.bingo_locked) {
    runtime.bingo_locked = true;
    runtime.drawing_stopped = true;
    runtime.bingo_time = now;
    runtime.winners = [playerId];
    runtime.winner_cards = [{ card_id: cardId, user_id: playerId, username, pattern: patternNumbers }];
    return true;
  }
  if (now - runtime.bingo_time <= 1.0) {
    if (!runtime.winners.includes(playerId)) runtime.winners.push(playerId);
    if (!runtime.winner_cards.find((c) => c.card_id === cardId)) {
      runtime.winner_cards.push({ card_id: cardId, user_id: playerId, username, pattern: patternNumbers });
    }
    return true;
  }
  return false;
}

// ─────────────────────────────────────────────
//  ROOM STATE MACHINE
// ─────────────────────────────────────────────
function drawNumber(runtime) {
  const all = new Set(Array.from({ length: 75 }, (_, i) => i + 1));
  const drawn = new Set(runtime.drawn_numbers);
  const remaining = [...all].filter((n) => !drawn.has(n));
  if (!remaining.length) return null;
  return remaining[crypto.randomInt(remaining.length)];
}

function handleWaiting(roomId) {
  const r = ROOM_RUNTIME[roomId];
  if (!r) return false;
  r.players = r.players || [];
  r.cards = r.cards || {};
  r.drawn_numbers = r.drawn_numbers || [];
  r.bingo_called = r.bingo_called || [];
  r.winners = r.winners || [];
  r.winner_cards = r.winner_cards || [];
  if (r.players.length >= 2) {
    r.state = "countdown";
    r.countdown = 30;
    r.state_started_at = Date.now() / 1000;
    return true;
  }
  return false;
}

function handleCountdown(roomId) {
  const r = ROOM_RUNTIME[roomId];
  if (!r) return false;
  r.players = r.players || [];
  r.cards = r.cards || {};
  const prev = r.countdown;
  const remaining = 30 - Math.floor(Date.now() / 1000 - r.state_started_at);
  r.countdown = Math.max(remaining, 0);

  if (r.countdown !== prev) {
    if (remaining <= 0) {
      r.state = "playing";
      r.drawn_numbers = [];
      r.last_draw_time = Date.now() / 1000;

      // Collect bets
      const cards = r.cards || {};
      const bet = r.betAmount || 0;
      const playerCards = {};
      for (const c of Object.values(cards)) {
        playerCards[c.player_id] = (playerCards[c.player_id] || 0) + 1;
      }
      let total = 0;
      for (const uid of Object.keys(playerCards)) {
        total += playerCards[uid];
        // Fire-and-forget balance deductions
        deductUserBalance(uid, bet).catch((e) => console.error("deduct error", e));
        incrementGamesPlayed(uid).catch(() => {});
      }
      r.total_bet_collected = total * bet;
      r.pot = Math.round(total * bet * 0.8 * 100) / 100;
    }
    return true;
  }
  return false;
}

function handlePlaying(roomId) {
  const r = ROOM_RUNTIME[roomId];
  if (!r) return false;
  r.drawn_numbers = r.drawn_numbers || [];
  r.winners = r.winners || [];

  const now = Date.now() / 1000;

  if (r.bingo_locked) {
    const bt = r.bingo_time || now;
    if (now - bt > 1.0) { endGame(roomId); return true; }
    return false;
  }
  if (r.drawing_stopped) return false;
  if (now - (r.last_draw_time || 0) < 3) return false;
  if (now - (r.last_draw_time || 0) > 10) { r.last_draw_time = now; return false; }

  const num = drawNumber(r);
  if (num === null) { endGame(roomId); return true; }
  r.drawn_numbers.push(num);
  r.last_draw_time = now;
  return true;
}

function endGame(roomId) {
  const r = ROOM_RUNTIME[roomId];
  if (!r) return;
  r.state = "ended";
  r.bingo_called = [];
  r.drawing_stopped = true;
  r.state_started_at = Date.now() / 1000;
}

async function handleEnded(roomId) {
  const r = ROOM_RUNTIME[roomId];
  if (!r) return false;
  if (Date.now() / 1000 - r.state_started_at < 5) return false;

  if (r.winners && r.winners.length > 0) {
    await processPayout(roomId);
  } else {
    await processHousePayout(roomId);
  }

  Object.assign(r, {
    state: "waiting",
    players: [],
    cards: {},
    pot: 0,
    drawn_numbers: [],
    bingo_locked: false,
    drawing_stopped: false,
    winners: [],
    winner_cards: [],
    bingo_called: [],
    payout_done: false,
    house_payout_done: false,
    countdown: 0,
  });
  return true;
}

async function processPayout(roomId) {
  const r = ROOM_RUNTIME[roomId];
  if (!r || r.payout_done) return;
  r.payout_done = true;

  const winners = r.winners || [];
  const pot = r.pot || 0;
  const share = Math.round((pot / winners.length) * 100) / 100;
  const houseCut = (r.total_bet_collected || 0) - pot;

  for (const uid of winners) {
    await rewardUser(uid, share);
    await dbPush("/transactions", { user_id: uid, amount: share, type: "bingo_win", room_id: roomId, timestamp: Date.now() / 1000 });
  }
  await dbPush("/revenue", { amount: Math.round(houseCut * 100) / 100, datetime: Date.now(), drawned: false, roomId });
  saveRuntime();
}

async function processHousePayout(roomId) {
  const r = ROOM_RUNTIME[roomId];
  if (!r || r.house_payout_done) return;
  r.house_payout_done = true;
  await dbPush("/transactions", { type: "house_win", room_id: roomId, amount: r.pot || 0, timestamp: Date.now() / 1000 });
  saveRuntime();
}

// ─────────────────────────────────────────────
//  MAIN GAME LOOP
// ─────────────────────────────────────────────
export function buildRoomState(roomId) {
  const r = ROOM_RUNTIME[roomId];
  if (!r) return { room_id: roomId, exists: false };
  const cards = Object.entries(r.cards || {}).map(([id, c]) => [id, c.player_id]);
  return {
    room_id: roomId,
    players: r.players || [],
    bet_amount: r.betAmount || 0,
    cards,
    pot: r.pot || 0,
    drawn_numbers: r.drawn_numbers || [],
    countdown: r.countdown || 0,
    state: r.state || "waiting",
    winners: r.winners || [],
    bingo_called: r.bingo_called || [],
    winner_cards: r.winner_cards || [],
  };
}

export async function processRooms(io) {
  for (const roomId of Object.keys(ROOM_RUNTIME)) {
    const r = ROOM_RUNTIME[roomId];
    let changed = false;
    if (r.state === "waiting")   changed = handleWaiting(roomId);
    else if (r.state === "countdown") changed = handleCountdown(roomId);
    else if (r.state === "playing")   changed = handlePlaying(roomId);
    else if (r.state === "ended")     changed = await handleEnded(roomId);
    if (changed) io.to(roomId).emit("state_update", buildRoomState(roomId));
  }
  saveRuntime();
}
