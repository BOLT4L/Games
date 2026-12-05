"""
Gunicorn configuration for NDxB Bingo server.

Workers: 4 eventlet workers gives ~4x the concurrent connection capacity
         vs the single-worker socketio.run() default.

To start:
    cd backend
    gunicorn -c gunicorn_config.py server:app
"""

import eventlet
eventlet.monkey_patch()

# ── Worker config ──────────────────────────────────────────────────────────────
worker_class   = "eventlet"
workers        = 4          # 4 workers = handles ~400 concurrent WS connections
worker_connections = 200    # max simultaneous clients per worker

# ── Network ────────────────────────────────────────────────────────────────────
bind           = "0.0.0.0:3000"
backlog        = 512        # queue for incoming connections during bursts

# ── Timeouts ───────────────────────────────────────────────────────────────────
timeout        = 120        # worker killed if silent for 120s (long bingo rounds are fine)
keepalive      = 5          # keep HTTP keep-alive connections alive 5s

# ── Logging ────────────────────────────────────────────────────────────────────
accesslog      = "-"        # stdout
errorlog       = "-"        # stderr
loglevel       = "warning"  # only warnings and above — suppresses per-request noise

# ── Lifecycle hooks ────────────────────────────────────────────────────────────
def on_starting(server):
    print("[gunicorn] Starting NDxB Bingo server...")

def post_fork(server, worker):
    """Each worker must load runtime and start its own game worker loop."""
    from worker import load_runtime, game_worker
    from server import socketio, start_worker
    load_runtime()
    start_worker()
    print(f"[gunicorn] Worker {worker.pid} ready")
