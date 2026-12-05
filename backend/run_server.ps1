# Fridiay Bingo — Server Startup Script
# Tries gunicorn first (production, multi-worker), falls back to python server.py (dev)

$PYTHON = "C:\Users\eyobw\AppData\Local\Programs\Python\Python314\python.exe"
$env:PATH = "C:\Users\eyobw\AppData\Local\Programs\Python\Python314;$env:PATH"

Set-Location $PSScriptRoot

# Check if gunicorn is available
$gunicorn = & $PYTHON -m pip show gunicorn 2>&1 | Select-String "^Name:"

if ($gunicorn) {
    Write-Host "[startup] Launching with gunicorn (4 eventlet workers)..."
    & $PYTHON -m gunicorn -c gunicorn_config.py "server:app"
} else {
    Write-Host "[startup] gunicorn not found — install it for production:"
    Write-Host "          python -m pip install gunicorn eventlet"
    Write-Host "[startup] Falling back to single-worker dev mode..."
    & $PYTHON server.py
}
