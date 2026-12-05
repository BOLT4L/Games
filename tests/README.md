# Friday Bingo — Load & Reliability Test Suite

## Setup

```bash
pip install -r tests/requirements_test.txt
```

## Start the game server first

```bash
cd backend
python server.py
```

## Run all scenarios (120 players, room00)

```bash
python tests/load_test.py
```

## Common options

| Flag | Default | Description |
|------|---------|-------------|
| `--url` | `http://localhost:3000` | Server base URL |
| `--players` | `120` | Number of simulated concurrent players |
| `--rooms` | `room00` | Space-separated room IDs to test |
| `--scenario` | `all` | Run one specific scenario (see below) |

## Run a single scenario

```bash
# REST API smoke test only
python tests/load_test.py --scenario rest

# Race condition test only
python tests/load_test.py --scenario race

# Concurrent players only (200 players)
python tests/load_test.py --scenario concurrent --players 200

# Multi-room parallel (3 rooms)
python tests/load_test.py --scenario multi_room --rooms room00 room0 room1

# API throughput benchmark
python tests/load_test.py --scenario throughput

# Socket event flood
python tests/load_test.py --scenario flood
```

## Scenarios

| # | Scenario | What it tests |
|---|----------|---------------|
| 1 | `rest` | All REST endpoints return correct status codes and valid JSON |
| 2 | `concurrent` | N players connect, join, pick, and wait for round end simultaneously |
| 3 | `race` | 20 players pick the same card at once — only 1 should succeed |
| 4 | `duplicate_bingo` | Same player spams 50 bingo calls — server must accept only 1 |
| 5 | `adversarial` | SQL injection, path traversal, negative amounts, empty bodies |
| 6 | `throughput` | 20 concurrent threads hammer REST endpoints for 10 seconds |
| 7 | `disconnect` | Players disconnect and reconnect mid-round — state must be re-sent |
| 8 | `multi_room` | Players split across all rooms simultaneously |
| 9 | `bet_after_start` | Late bets during a live round must be rejected |
| 10 | `balance` | 50 concurrent reads of the same user's balance must agree |
| 11 | `flood` | 1000 rapid pick events from one socket — server must stay alive |

## Reading results

The final report prints:
- **Latency percentiles** for connect, pick, bingo, and state update events
- **Error list** grouped by type with sample messages
- **Per-scenario pass/fail** summary

A healthy system should show:
- Pick latency p95 < 200ms under 100+ concurrent players
- Zero race condition duplicates (exactly 1 success per contested card)
- Server remains reachable (HTTP 200) after the socket flood test
- All adversarial payloads return < 500 status codes with valid JSON
