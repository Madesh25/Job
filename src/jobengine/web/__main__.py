"""python -m jobengine.web: the Cloud Run entry point (uvicorn on $PORT, default 8080)."""

from __future__ import annotations

import logging
import os

import uvicorn

from jobengine import logsetup
from jobengine.main import banner
from jobengine.settings import get_settings, use_local_time
from jobengine.web.app import build_app


def main() -> None:
    logsetup.setup(logging.INFO)  # P17: JSON with a severity on Cloud Run
    s = get_settings()
    use_local_time(s)  # dates by your clock, not Cloud Run's UTC (Phase 23 2-05)
    print(banner(s), flush=True)
    app = build_app(s)  # exits on an unsafe configuration
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")),
                log_level="info", proxy_headers=True)


if __name__ == "__main__":
    main()
