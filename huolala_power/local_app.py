from __future__ import annotations

import os
import sys
import threading
import time
import webbrowser
from pathlib import Path


PORT = 8766
LOCAL_URL = f"http://127.0.0.1:{PORT}/"


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    argv = list(sys.argv[1:] if argv is None else argv)
    configure_runtime_root()

    if argv and argv[0] == "--worker-prototype":
        from huolala_power.prototype_real_run import main as worker_main

        return worker_main(argv[1:])

    open_browser_soon()
    print("Huolala Power is starting on this computer.", flush=True)
    print(f"Local page: {LOCAL_URL}", flush=True)
    print("Keep this window open while using the tool.", flush=True)

    from huolala_power.web_server import main as web_main

    return web_main(["--host", "127.0.0.1", "--port", str(PORT)])


def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def configure_runtime_root() -> Path:
    if getattr(sys, "frozen", False):
        root = Path(sys.executable).resolve().parent
    else:
        root = Path(__file__).resolve().parents[1]
    os.environ.setdefault("HUOLALA_POWER_DATA_DIR", str(root))
    root.mkdir(parents=True, exist_ok=True)
    try:
        os.chdir(root)
    except OSError:
        pass
    return root


def open_browser_soon() -> None:
    def opener() -> None:
        time.sleep(1.2)
        webbrowser.open(LOCAL_URL)

    threading.Thread(target=opener, daemon=True).start()


if __name__ == "__main__":
    raise SystemExit(main())
