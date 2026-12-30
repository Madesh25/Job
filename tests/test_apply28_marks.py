"""APPLY-28 (30 Dec, Prod test 3): the three jobs the bot can fill had no mark because they had a
resume already; Capgemini said By hand; /pending autopilot with 0 jobs asked for a country."""

from types import SimpleNamespace

import pytest
from test_apply25_form_finder import LINKEDIN, ROWS, desk

from jobengine.apply import form_finder as ff
from jobengine.apply import form_review

FORM = "https://job-boards.eu.greenhouse.io/dune/jobs/5"
JOB = "https://careers.dune.example/job/Krakow-Engineer/1234/"


@pytest.mark.parametrize("url, postings, site", [
    (f"{JOB}?feedId=1&utm_source=J2WRSS", "", "SuccessFactors"),
    (f"{JOB}?utm_medium=x&utm_campaign=J2W_RSS", "", "SuccessFactors"),
    (JOB, "adzuna:1, ats:sf-1234", "SuccessFactors"),
    ("https://careers.dune.example/global/en/job/R_051234/Platform-Engineer", "", "Phenom"),
    ("https://careers.dune.example/us/en/job/JR-991/SRE", "", "Phenom"),
    (JOB, "ats:1234", ""), ("https://dune.example/nl/en/job/platform-engineer-2", "", ""),
    ("https://dune.example/en/jobs/12", "", "")])
def test_a_form_system_on_the_companys_own_address(url, postings, site):
    assert form_review.account_site(url, postings) == site
    way = ff.classify(url, postings=postings)
    assert way.way == (ff.ASSISTED if site else ff.BY_HAND)


def finder(d, found=FORM):
    """What the real finder does for each job: the form link and the mark."""
    looked = []

    def find(rows, platform, progress):
        out = ff.Result()
        for row in rows:
            looked.append(row.page_id)
            d.repo.update(row.page_id, {"URL": found, ff.COLUMN: ff.AUTOPILOT})
            out.ways[row.page_id] = ff.Way(ff.AUTOPILOT, "Greenhouse form")
        ff.save(d.state, out.ways, d.today())
        out.looked = len(rows)
        return out

    d.find_forms = find
    return looked


def test_jobs_with_a_resume_are_looked_at_first_and_once():
    d = desk([{"URL": LINKEDIN}, {"URL": LINKEDIN, "Status": "Resume built"},
              {"URL": LINKEDIN, "Status": "Approved"}, {"URL": LINKEDIN, "Status": "Applied"}])
    looked = finder(d)
    d._find_forms()
    assert set(looked[:2]) == {"p1", "p2"} and looked[2:] == ["p0"]
    d._find_forms()
    assert len(looked) == 3


def test_approve_resume_looks_for_the_form_of_that_job_now():
    d = desk([{"URL": LINKEDIN, "Status": "Resume built"}])
    looked = finder(d)
    done = SimpleNamespace(job_id="p0", pdf=b"%PDF", file=None)
    assert d._yours_now(done) == []  # it has a form the bot fills: the queue takes it
    assert looked == ["p0"] and d.repo.get_values("p0")["URL"] == FORM
    d._yours_now(done)
    assert looked == ["p0"]
    d.find_forms = lambda *a: 1 / 0  # a failure never stops the tap
    d.repo.rows["p9"] = {**d.repo.rows["p0"], "URL": LINKEDIN}
    [reply] = d._yours_now(SimpleNamespace(job_id="p9", pdf=b"%PDF", file=None))
    assert "This one is yours" in reply.text


def test_approve_looks_too():
    d = desk([{"URL": "https://dune.example/careers/1"}])
    looked, d.resume = finder(d), None
    d.get_page = lambda url: "<html>open</html>"
    d.tap("ab:p0")
    assert looked == ["p0"] and d.repo.rows["p0"]["Status"] == "Approved"


def test_an_empty_group_says_so_and_offers_the_others():
    d = desk(ROWS[1:])
    [reply] = d.pending_command("autopilot")
    assert reply.text == "No Autopilot job waits for you."
    assert reply.buttons == [("\U0001f511 Assisted (1)", "pw:assisted"),
                             ("\u270b By hand (1)", "pw:byhand")]
    assert "Firm 0" in d.tap("pw:assisted")[0].text


def test_a_mark_is_found_by_the_id_of_a_button():
    state_id = "4456edc2-b0d4-814d-9bdd-000b3c7f53a5"
    items = {state_id: {"way": ff.ASSISTED, "why": "x"}}
    assert ff.way_of(state_id.replace("-", ""), LINKEDIN, None, items).way == ff.ASSISTED


def test_a_mark_that_changed_goes_to_the_column_too():
    """Retest of 30 Dec: Capgemini was Assisted on the card and By hand in the table."""
    d = desk([{"URL": f"{JOB}?utm_source=J2WRSS", ff.COLUMN: ff.BY_HAND},
              {"URL": LINKEDIN, ff.COLUMN: ff.BY_HAND},
              {"URL": FORM, ff.COLUMN: ff.AUTOPILOT, "Status": "Resume built"}])
    looked = finder(d)
    ff.save(d.state, {"p0": ff.Way(ff.BY_HAND), "p1": ff.Way(ff.BY_HAND),
                      "p2": ff.Way(ff.AUTOPILOT)}, d.today())
    d.repo.writes.clear()
    d._find_forms()
    assert d.repo.rows["p0"][ff.COLUMN] == ff.ASSISTED and looked == []
    assert [pid for _kind, pid, _props in d.repo.writes] == ["p0"]
    d.repo.writes.clear()
    d._find_forms()
    assert d.repo.writes == []  # once
