"""Logging for the bot (P17 / F25-16, 4 Dec).

On Cloud Run (K_SERVICE is set) every line is one JSON object with a `severity`, so Cloud
Logging knows WARNING and ERROR: the Logs Explorer "Warning+" filter showed nothing from the
bot because its warnings were plain text. On your PC the lines stay plain text.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys

PLAIN = "%(asctime)s %(levelname)s %(message)s"


# LOG-20 (29 Dec): 19 lines in a week held a contact's full address ("DRY RUN: would create
# draft to ..."). Those lines mask it themselves, and no line of any part of the bot (an error
# text of Gmail too) reaches Google Cloud with a full address.
_EMAIL = re.compile(r"[\w.+%-]+@([\w-]+(?:\.[\w-]+)+)")


def mask_emails(text: object) -> str:
    """The text with only the domain of each email address: "***@acme.com"."""
    return _EMAIL.sub(r"***@\1", str(text or ""))


class CloudJson(logging.Formatter):
    """One JSON line per record, as Cloud Logging reads it from stdout or stderr."""

    def format(self, record: logging.LogRecord) -> str:
        entry = {"severity": record.levelname, "message": record.getMessage(),
                 "logger": record.name}
        if record.exc_info:
            entry["message"] += "\n" + self.formatException(record.exc_info)
        entry["message"] = mask_emails(entry["message"])
        return json.dumps(entry, ensure_ascii=False)


def on_cloud_run() -> bool:
    return bool(os.environ.get("K_SERVICE"))


# LOG-22 (30 Dec): one resume wrote hundreds of lines of the PDF tools ("glyf pruned", "Closing
# glyph list") into the Google Cloud log, 1,017 in 4 minutes. Their warnings and errors stay.
PDF_TOOLS = ("fontTools", "weasyprint", "pdfminer")


def _not_harfbuzz(record: logging.LogRecord) -> bool:
    """WeasyPrint says for every font that it uses fontTools instead of HarfBuzz-Subset: a note
    about a later version of itself, not about the resume."""
    return "HarfBuzz-Subset" not in str(record.msg)


def quiet_pdf_tools() -> None:
    for name in PDF_TOOLS:
        logging.getLogger(name).setLevel(logging.WARNING)
    logging.getLogger("weasyprint").addFilter(_not_harfbuzz)  # the same filter is added once


def setup(level: int = logging.INFO, fmt: str = PLAIN) -> None:
    """basicConfig on your PC; JSON lines with a severity on Cloud Run."""
    quiet_pdf_tools()
    if not on_cloud_run():
        logging.basicConfig(level=level, format=fmt)
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(CloudJson())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
