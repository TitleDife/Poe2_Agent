"""`python -m poe2_advisor`: start the analysis service and the dashboard server."""
from __future__ import annotations

import argparse
import logging
import os
import socket
import threading
import time
import webbrowser

import uvicorn

from .analysis.service import AnalysisService
from .config import AppConfig
from .engine.client import EngineClient
from .explainer import Explainer
from .server import HOST, create_app

NO_BROWSER_ENV = "POE2_ADVISOR_NO_BROWSER"


def _open_when_listening(url: str, port: int, timeout_s: float = 60.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((HOST, port), timeout=1):
                webbrowser.open(url)
                return
        except OSError:
            time.sleep(0.3)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="poe2_advisor")
    parser.add_argument("--no-browser", action="store_true", help="do not open the browser")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    config = AppConfig.load()
    service = AnalysisService(config, EngineClient, Explainer(config), publish=lambda state: None)
    app = create_app(service)  # installs the real publish callback
    url = f"http://{HOST}:{config.port}"
    if not args.no_browser and os.environ.get(NO_BROWSER_ENV) != "1":
        threading.Thread(target=_open_when_listening, args=(url, config.port), daemon=True).start()
    print(f"PoE2 Build Advisor: {url}", flush=True)
    uvicorn.run(app, host=HOST, port=config.port, log_level="warning")


if __name__ == "__main__":
    main()
