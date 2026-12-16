import subprocess, sys, os, time, webbrowser

root = os.path.dirname(os.path.abspath(__file__))
backend = subprocess.Popen([sys.executable, "run.py"], cwd=os.path.join(root, "backend"))
frontend = subprocess.Popen([sys.executable, "server.py"], cwd=os.path.join(root, "Frontend"))

hosted = os.environ.get("PAYALL_HOSTED") == "1"
port = int(os.environ.get("PORT", "3000"))
browser_opened = False


def stop_process(process):
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


try:
    browser_open_at = time.monotonic() + 3
    while True:
        if backend.poll() is not None or frontend.poll() is not None:
            sys.exit(1)
        if not hosted and not browser_opened and time.monotonic() >= browser_open_at:
            webbrowser.open(f"http://127.0.0.1:{port}")
            browser_opened = True
        time.sleep(1)
except KeyboardInterrupt:
    pass
finally:
    stop_process(backend)
    stop_process(frontend)
