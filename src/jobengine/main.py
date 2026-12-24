"""Entry point: load settings, run the startup safety check, print a banner."""

from __future__ import annotations

import sys

from jobengine.safety import SafetyError, check_startup
from jobengine.settings import Settings, get_settings


def sender_label(s: Settings) -> str:
    """P17 / F25-16 (4 Dec): every start logged "sender=" with your full address. The
    mailbox's short name instead (m02, mm), as /gmailtoken names them."""
    sender = (s.gmail_sender or "").strip().lower()
    if not sender:
        return "none"
    if sender == (s.dev_sender or "").strip().lower():
        return "m02"
    if sender == (s.prod_sender or "").strip().lower():
        return "mm"
    return "set"


def banner(s: Settings) -> str:
    return (
        f"Job Engine | env={s.app_env} | dry_run={str(s.dry_run).lower()} | "
        f"notion_write={','.join(s.notion_write)} | sender={sender_label(s)}"
    )


def main() -> int:
    try:
        s = get_settings()
        check_startup(s)
    except (SafetyError, ValueError) as exc:
        print(f"Job Engine startup failed: {exc}", file=sys.stderr)
        return 1
    print(banner(s))
    return 0


if __name__ == "__main__":
    sys.exit(main())
