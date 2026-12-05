"""P28 (F25-34, 5 Dec, DEV command sweep): /spotcheck's EY letter ran on into the job text
/contacts saved later; its match line blamed a missing description when the PDF was what was
missing; /credits said "Apollo: 0 / 75 per month, no key" while /outreach said 75 left; and a
Gmail token secret with an extra line failed as "Extra data: line 2 column 1 (char 418)"."""

import json

from jobengine.gmail_client import extra_after_token, refresh_error
from jobengine.track import spot_check

LETTER = ["Cover letter (paste it if the form asks for one; only facts from your approved "
          "resume):", "Dear EY team,",
          "I build Azure platforms.", "Description source: company site",
          "We are hiring a DevOps engineer..."]


def test_the_letter_ends_where_the_job_text_starts():
    letter = spot_check.letter(LETTER)
    assert "Dear EY team," in letter and "I build Azure platforms." in letter
    assert "Description source" not in letter and "We are hiring" not in letter


def test_the_match_line_names_what_is_missing():
    assert spot_check.card("EY, DevOps", spot_check.NO_PDF, None, "log1").splitlines()[1] == (
        "Resume match: not known (the approved resume PDF is not here any more: tap Rebuild "
        "under the job and approve it again).")
    assert spot_check.card("EY, DevOps", None, None, "log1").splitlines()[1] == (
        "Resume match: not known (no job description).")


def test_a_token_secret_with_an_extra_line_is_named_plainly():
    token = json.dumps({"refresh_token": "made-up", "client_id": "x"})
    assert extra_after_token(token) is None
    assert extra_after_token(token + "\n") is None
    twice = f"{token}\n{token}"
    reason = extra_after_token(twice)
    assert reason == (f"the secret holds the token and then more text (from line 2, character "
                      f"{len(token)}): add a new secret version with only the one JSON object")
    assert refresh_error(twice) == reason  # /health says it, no Google call
    assert extra_after_token("not json") is None
