"""
Gunicorn configuration for Bingo server.
NOTE: Do NOT import or call eventlet here.
      Gunicorn's eventlet worker handles monkey-patching automatically.
"""

# ── Worker config ──────────────────────────────────────────────────────────────
worker_class       = "eventlet"
workers            = 1          # eventlet: 1 worker is enough (async I/O)
worker_connections = 1000

# ── Network ────────────────────────────────────────────────────────────────────
bind               = "0.0.0.0:3000"
backlog            = 512

# ── Timeouts ───────────────────────────────────────────────────────────────────
timeout            = 120
keepalive          = 5

# ── Logging ────────────────────────────────────────────────────────────────────
accesslog          = "-"
errorlog           = "-"
loglevel           = "info"
