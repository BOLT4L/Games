import express from "express";
import bodyParser from "body-parser";
import fs from "fs";
import { io } from "socket.io-client";
import path from "path";
import { fileURLToPath } from "url";

const app = express();
const PORT = process.env.PORT || 4000;
const API_BASE =
  process.env.API_BASE || "https://friday-games.onrender.com";

app.use(bodyParser.json());

function sleep(ms) {
  return new Promise(resolve => setTimeout(resolve, ms));
}
function getDrawnNumbersFromCard(cardNumbers, drawnNumbers) {
  const drawnSet = new Set(drawnNumbers);
  return cardNumbers.filter(n => drawnSet.has(n));
}
function generateCard(cardNumber) {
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
async function waitForNextGame(getRoomState) {
  console.log("⏳ Waiting for game to end (socket)...");

  // Wait for "ended"
  while (true) {
    const state = getRoomState();

    if (state && state.state === "ended") {
      console.log("✅ Game ended");
      break;
    }

    await sleep(200);
  }

  console.log("⏳ Waiting for next game (waiting state)...");

  // Wait for "waiting"
  while (true) {
    const state = getRoomState();

    if (state && state.state === "waiting") {
      console.log("🚀 New game started");
      break;
    }

    await sleep(200);
  }
}
function checkWinningPattern(card, drawnNumbers) {
  const marked = new Set(drawnNumbers);

  const rows = [
    [card[0], card[1], card[2], card[3], card[4]],
    [card[5], card[6], card[7], card[8], card[9]],
    [card[10], card[11], card[12], card[13], card[14]],
    [card[15], card[16], card[17], card[18], card[19]],
    [card[20], card[21], card[22], card[23], card[24]],
  ];

  for (let row of rows) {
    if (row.every(n => marked.has(n))) return row;
  }

  const cols = [
    [card[0], card[5], card[10], card[15], card[20]],
    [card[1], card[6], card[11], card[16], card[21]],
    [card[2], card[7], card[12], card[17], card[22]],
    [card[3], card[8], card[13], card[18], card[23]],
    [card[4], card[9], card[14], card[19], card[24]],
  ];

  for (let col of cols) {
    if (col.every(n => marked.has(n))) return col;
  }

  const diag1 = [card[0], card[6], card[12], card[18], card[24]];
  const diag2 = [card[4], card[8], card[12], card[16], card[20]];

  if (diag1.every(n => marked.has(n))) return diag1;
  if (diag2.every(n => marked.has(n))) return diag2;

  const corners = [card[0], card[4], card[20], card[24]];
  if (corners.every(n => marked.has(n))) return corners;

  return null;
}
// 🔥 UPDATED FUNCTION
async function playGames(roomId, quantity, games) {
  const demoUsers = [
  "1","2","3","4","5","6","7","8","9","10",
  "11","12","13","14","15","16","17","18","19","20",
  "21","22","23","24","25","26","27","28","29","30",
  "31","32","33","34","35","36","37","38","39","40",
  "41","42","43","44","45","46","47","48","49","50",
  "51","52","53","54","55","56","57","58","59","60",
  "61","62","63","64","65","66","67","68","69","70",
  "71","72","73","74","75","76","77","78","79","80",
  "81","82","83","84","85","86","87","88","89","90",
  "91","92","93","94","95","96","97","98","99","100"
];
  // userId -> [{cardId, numbers}]
  let roomState = null;
    let stateReady = false;
    let socket;
   function initSocket() {
        console.log("🔌 Connecting to socket for room:", roomId) ;
        socket = io("https://friday-games.onrender.com", {
          transports: ["websocket"],
        });

     socket.on("connect_error", (err) => {
        console.log("🚫 Connect error:", err.message, err.description?.message ?? "");
      });
        socket.on("connect", () => {
          console.log("✅ Connected:", socket.id);
          socket.emit("join_room", { room_id: roomId });
        });

        socket.on("state_update", (state) => {
          roomState = state;
          stateReady = true;
          console.log("📡 STATE UPDATED");
        });

        socket.on("disconnect", (reason) => {
          console.log("❌ Disconnected:", reason);
        });
      }
  initSocket();
  function getRoomState() {
  return roomState;
}
 async function waitForStateReady() {
  while (!stateReady || !roomState) {
    console.log("⏳ Waiting for socket state...");
    await sleep(500);
  }
}
  async function pickCard(userId, cardId, betAmount = 0) {
    const res = await fetch(`${API_BASE}/room/${roomId}/pick`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        user_id: userId,
        card_id: cardId,
        bet_amount: betAmount
      })
    });

    return await res.json(); // return full response
  }


const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const allCards = {};
for (let n = 1; n <= 500; n++) {
  allCards["card" + String(n).padStart(3, "0")] = generateCard(n);
}
const allCardIds = Object.keys(allCards);

  let resultSummary = {};

  // 🔥 MAIN LOOP (games)
  for (let game = 0; game < games; game++) {
    console.log(`🎮 Game ${game + 1}/${games}`);
    // Per-game picked cards (don't leak state across rounds)
    const userPickedCards = {};
  
    

   await waitForStateReady();
   const roomState = getRoomState();
    if (!roomState || !roomState.cards) {
      console.log("Invalid room state");
      break;
    }

    if (!["waiting", "countdown"].includes(roomState.state)) {
      console.log("Room not in valid state, stopping...");
      break;
    }
    const gameBetAmount = Number(roomState.bet_amount ?? roomState.bet ?? 0) || 0;
let successfulPicks = 0;
const shuffledUsers = [...demoUsers].sort(() => Math.random() - 0.5);

for (let userId of shuffledUsers) {
  if (successfulPicks >= quantity) break;

  const latestState = getRoomState();

if (!latestState) {
  console.log("No socket state yet");
  continue;
}


  if (!latestState || !["waiting", "countdown"].includes(latestState.state)) {
    console.log("Room stopped mid-game");
    console.log("⚠️ Game started during picking, proceeding with current cards...");
    break;
  }

  const userCards = latestState.cards
    .filter(c => c[1] === userId)
    .map(c => c[0]);

  if (userCards.length > 0) continue;

  const takenCards = new Set(latestState.cards.map(c => c[0]));
  let availableCards = allCardIds.filter(c => !takenCards.has(c));

  if (availableCards.length === 0) {
    console.log("No cards left");
    break;
  }

  // 🎯 Try picking until success OR cards exhausted
  let picked = false;

  while (availableCards.length > 0 && !picked) {
    const idx = Math.floor(Math.random() * availableCards.length);
    const cardId = availableCards[idx];

    const result = await pickCard(userId, cardId, gameBetAmount);

if (result.success) {
  const cardNumbers = allCards[cardId];
  if (!userPickedCards[userId]) userPickedCards[userId] = [];
  userPickedCards[userId].push({ cardId, numbers: cardNumbers });

  if (!resultSummary[userId]) resultSummary[userId] = [];
  resultSummary[userId].push(cardId);

  picked = true;
  successfulPicks++;
} else {
  if (result.reason === "insufficient_balance") {
    console.log(`⛔ ${userId} has low balance → skip user`);
    break; // ❗ stop trying this user
  }

  if (result.reason === "card_taken") {
    // ✅ try another card
    continue;
  }

  if (result.reason === "already_has_card") {
    break;
  }

  if (result.reason === "invalid_state") {
    break;
  }
}

    availableCards.splice(idx, 1);
    await sleep(100);
  }
}

    // 🔥 delay between games
    console.log("⏳ Waiting before next game...");
    await sleep(2000);

    // After all demo users have picked their cards, monitor bingo until bingo is called or game ends.
    if (Object.keys(userPickedCards).length > 0) {
      console.log("🚀 Starting bingo monitoring for this round...");
    await monitorBingo(roomId, userPickedCards, allCards, getRoomState, socket);
    } else {
      console.log("ℹ️ No demo users picked cards this round; skipping bingo monitoring.");
    }

    // ✅ wait only if NOT the last game
    if (game < games - 1) {
      await waitForNextGame(getRoomState);
    }
  
  }

  return resultSummary;
}
async function callBingo(socket, roomId, userId, cardId, pattern) {
  console.log(roomId,userId,cardId,pattern)
  return new Promise((resolve) => {
    socket.emit("bingo", {
      room_id: roomId,
      user_id: userId,
      card_id: cardId,
      pattern: pattern
    });

    socket.once("bingo_result", (res) => {
      resolve(res.success);
    });
  });
}
async function monitorBingo(roomId, userPickedCards, allCards, getRoomState, socket) {
  console.log("👀 Monitoring bingo (SOCKET MODE)...");

  let lastProcessedLength = 0;

  while (true) {
    const roomState = getRoomState();   // ✅ FIX: always fresh

    if (!roomState) {
      console.log("No socket state yet");
      await sleep(200);
      continue;
    }

    const state = roomState.state;

    if (state === "ended") {
      console.log("🛑 Game ended before bingo");
      return false;
    }

    const drawnNumbers = roomState.drawn_numbers || [];

    if (drawnNumbers.length === lastProcessedLength) {
      await sleep(100);
      continue;
    }

    lastProcessedLength = drawnNumbers.length;

    console.log("🎯 New number:", drawnNumbers.at(-1));

    for (let userId in userPickedCards) {
      for (let entry of userPickedCards[userId]) {
        const { cardId, numbers } = entry;

        let pattern = checkWinningPattern(numbers, drawnNumbers);

        if (pattern) {
          const matchedNumbers = getDrawnNumbersFromCard(numbers, drawnNumbers);
          pattern = [...new Set([...pattern, ...matchedNumbers])];

          console.log(`🏆 BINGO FOUND! User ${userId}`);

          const success = await callBingo(socket,roomId, userId, cardId, pattern);

          if (success) {
            console.log("🎉 BINGO CALLED SUCCESSFULLY");
            return true;
          }
        }
      }
    }
  }
}
// ---------------- POST /play ----------------
app.post("/play", async (req, res) => {
  const { roomId, quantity, games, callbackUrl } = req.body;

  // ✅ respond immediately
  res.json({ success: true, message: "Job started" });

  // ✅ run in background
  (async () => {
    try {
      const result = await playGames(roomId, quantity, games);
      
      // ✅ notify bot when done
      if (callbackUrl) {
        await fetch(callbackUrl, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            success: true,
            gamesPlayed: games,
            pickedCards: result
          })
        });
      }

    } catch (err) {
      if (callbackUrl) {
        await fetch(callbackUrl, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            success: false,
            error: err.message
          })
        });
      }
    }
  })();
});

app.listen(PORT, () => {
  console.log(`🚀 Game bot server running on port ${PORT}`);
});
