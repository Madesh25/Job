"""ATS-05 (14 Dec, full test): the Nasdaq resume's preview had no ATS check line, and nothing
said so: the list of changes was long and the line did not fit in Telegram's 1024 characters.
The ATS line and the Resume match line always show; the list of changes gives way."""

from test_telegram_bot import desk  # noqa: F401

from jobengine.resume.builder import CAPTION_MAX, CUT_NOTE, with_lines

ATS = ("\u26a0\ufe0f ATS check: the resume names 8 of the 13 tools the job names (62%), below "
       "80%: screening software may filter it out; the rest are tools you do not have (Bicep, "
       "Entra ID, VPN, ExpressRoute, NSGs and more), never added.")
MATCH = "Resume match: shows 12 of 14 job keywords you have (not on it: DNS; tap Add keywords)."
HEAD = ["Resume for Nasdaq, DevOps Engineer (version 1)",
        "One page, 90.1% full (the target is 88 to 96%)", "", "Skills"]
TAIL = ["", "Not in your skills (saved to the job's Gaps, see /gaps): OpenTofu",
        "Ref RL-c400df12", "Reply to this message to change something, or tap a button."]


def caption(bullets: int, tail=TAIL) -> str:
    return "\n".join([*HEAD, "- Removed: ECS", "", "Experience: 20 words added in 5 bullets",
                      *[f"- COMPANY bullet {i}: added \"{'x' * 60}\"" for i in range(bullets)],
                      *tail])


def test_a_short_caption_keeps_everything():
    text = with_lines(caption(2), [ATS, MATCH])
    assert text.split("\n")[:4] == [HEAD[0], ATS, MATCH, HEAD[1]]
    assert CUT_NOTE not in text and "bullet 1" in text


def test_a_long_list_of_changes_gives_way_to_the_ats_line():
    text = with_lines(caption(7), [ATS, MATCH])
    assert len(text) <= CAPTION_MAX - len("[LOCAL] ")
    assert ATS in text and MATCH in text
    # RESUME-07: one note per part that was cut (the skills first, then the experience)
    assert text.count(CUT_NOTE) == 2 and "bullet 0" in text and "bullet 6" not in text
    assert text.endswith("\n".join(TAIL))  # the Ref line is how your reply finds the resume


def test_one_very_long_line_is_shortened_not_the_ref():
    gaps = "Not in your skills (saved to the job's Gaps, see /gaps): " + "Some Tool, " * 90
    text = with_lines(caption(3, ["", gaps, *TAIL[2:]]), [ATS, MATCH])
    assert len(text) <= CAPTION_MAX and ATS in text and "Ref RL-c400df12" in text


def test_the_preview_shows_both_lines_whatever_the_length(desk, monkeypatch):  # noqa: F811
    kind = type(desk)
    monkeypatch.setattr(kind, "resume_match", lambda self, outcome: (MATCH, []))
    monkeypatch.setattr(kind, "resume_ats", lambda self, outcome: ATS)
    shown = next(r for r in desk.tap("ap:pl-clean") if r.document)
    assert shown.text.split("\n")[1:3] == [ATS, MATCH]
    assert "Ref RL-" in shown.text and len(shown.text) <= CAPTION_MAX
