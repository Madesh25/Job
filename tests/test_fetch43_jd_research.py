"""FETCH-43 (29 Dec): every job without a description goes on the work list "JD research", one
row for each problem. In the first prod /fetch 63 jobs had none, and the report gave a reason for
30. Made-up companies in the form of the real cases (four PGGM jobs, five IrishJobs links)."""

import json
from datetime import timedelta

import httpx
import pytest
from test_runner import TODAY, S

from jobengine import http, notion_repo, safety
from jobengine.bot_state import FakeBotState
from jobengine.notion_repo import FakeJobsRepo
from jobengine.screen import waiting
from jobengine.screen.models import JobRow
from jobengine.settings import load_settings
from jobengine.sweep import jd_research as jr
from jobengine.sweep.models import SweepSummary
from jobengine.sweep.runner import _new_descriptions, fake_deps, run_sweep
from jobengine.track.problem_rows import FakeProblemTable, bare, read_line

FULL = "You run Kubernetes and Terraform on Azure for the platform team in Utrecht. " * 20
NO_CAREERS = "no careers page found for it."


def pid(n):
    return f"{n:032x}"


def job(n, company="Dune Pensions", role="Azure DevOps", **extra):
    return {"page_id": pid(n), "Company": company, "Role": role, "City": "Zeist",
            "Country": "Netherlands", "Board": "LinkedIn", "Status": "New",
            "URL": f"https://www.linkedin.com/comm/jobs/view/40000000{n:02d}?trackingId=secret",
            "Screen verdict": "Unscreened", "First seen": TODAY, "body": [], **extra}


class World:
    def __init__(self, *jobs, rows=(), env="prod"):
        self.repo, self.state = FakeJobsRepo(list(jobs)), FakeBotState()
        self.table, self.env = FakeProblemTable(rows), env

    def fetch(self, reasons=None, unreached=(), today=TODAY, **kw):
        return jr.sync(self.table, self.repo, self.state, self.env, today, 600,
                       reasons or {}, unreached, **kw)

    def open_rows(self):
        return [p for p in self.table.pages if p["values"].get("Research") != "Done"]


def lines(page):
    return [t for t in page["lines"] if t is not None]


# ------------------------------------------------------------------ one row for each problem

def test_four_jobs_of_one_company_are_one_row():
    w = World(*(job(n, role=f"Azure DevOps {n}") for n in range(1, 5)),
              job(5, "Arrakis Labs", "SRE"))
    out = w.fetch({pid(n): NO_CAREERS for n in range(1, 6)})
    assert out.new == 2
    row, other = w.table.pages
    values = row["values"]
    assert (values["Company"], values["Jobs affected"]) == ("Dune Pensions", 4)
    assert other["values"]["Jobs affected"] == 1  # another company, another fix
    assert values["Root cause"] == "Careers page not found or wrong"
    assert (values["Research"], values["Researcher"]) == ("To do", "Bot")
    assert (values["Environment"], values["Last seen"]) == (["prod"], TODAY)
    assert values["What the bot wrote"] == NO_CAREERS
    assert values["Saved link"] == "https://www.linkedin.com/jobs/view/4000000001/"  # clean
    assert len(lines(row)) == 4
    assert lines(row)[0] == ("Open [prod] Dune Pensions, Azure DevOps 1 (Zeist): "
                             f"https://www.notion.so/{pid(1)}")


def test_a_second_fetch_adds_nothing_and_counts_jobs_not_runs():
    w = World(job(1), job(2, role="Cloud Engineer"))
    w.fetch({pid(1): NO_CAREERS, pid(2): NO_CAREERS})
    before = [dict(p["values"]) for p in w.table.pages]
    w.table.calls.clear()
    out = w.fetch(today=TODAY + timedelta(days=1))
    assert out.new == out.joined == 0 and w.table.calls == ["update"]  # Last seen only
    assert w.table.pages[0]["values"] == {**before[0], "Last seen": TODAY + timedelta(days=1)}
    w.table.calls.clear()
    w.fetch(today=TODAY + timedelta(days=1))
    assert w.table.calls == []


def test_a_new_job_joins_the_row_that_is_there():
    w = World(job(1))
    w.fetch({pid(1): NO_CAREERS})
    w.repo.rows[pid(2)] = {k: v for k, v in job(2, "Dune Pensions B.V.", "SRE").items()
                           if k != "page_id"}
    out = w.fetch({pid(2): NO_CAREERS})
    assert (out.new, out.joined, len(w.table.pages)) == (0, 1, 1)
    assert w.table.pages[0]["values"]["Jobs affected"] == 2


def test_links_to_a_search_page_are_one_problem_of_the_job_site():
    links = [job(n, f"Firm {n}", Board="IrishJobs.ie",
                 URL="https://www.irishjobs.ie/jobs/devops-engineer?sort=2") for n in range(1, 6)]
    w = World(*links)
    waiting.note(w.state, [pid(n) for n in range(1, 6)], TODAY)
    w.fetch({pid(n): NO_CAREERS for n in range(1, 6)})
    [row] = w.table.pages
    assert (row["values"]["Company"], row["values"]["Jobs affected"]) == ("IrishJobs.ie", 5)
    assert row["values"]["Root cause"] == "Only on job boards the bot may not open"


def test_a_row_made_by_hand_is_joined_and_its_text_kept():
    """The 63 jobs of 29 Dec were added by hand, one row each."""
    hand = {"Job": "Dune Pensions, Old job", "Company": "Dune Pensions", "Research": "To do",
            "Root cause": "Careers page not found or wrong", "What the bot wrote": "by hand",
            "Job row": f"https://app.notion.com/p/{pid(9)}?pvs=204", "Researcher": "Dev chat"}
    w = World(job(1), rows=[hand])
    out = w.fetch({pid(1): NO_CAREERS})
    assert out.new == 0
    values = w.table.pages[0]["values"]
    assert values["Jobs affected"] == 2  # the job of the row itself, and this one
    assert (values["What the bot wrote"], values["Researcher"]) == ("by hand", "Dev chat")
    assert "[earlier] Dune Pensions, Old job" in lines(w.table.pages[0])[0]


# ---------------------------------------------------------------------- solved, and back

def test_solved_jobs_are_marked_and_the_last_one_closes_the_row():
    w = World(job(1), job(2, role="SRE"))
    w.fetch({pid(1): NO_CAREERS, pid(2): NO_CAREERS})
    source = "Description source: copy on freehire.me (Workday), for reading only (https://x.y/1)"
    w.repo.rows[pid(1)]["body"] = [source, FULL]
    waiting.mark_described(w.state, [pid(1)], TODAY)
    out = w.fetch()
    [row] = w.table.pages
    assert out.closed == 0 and row["values"]["Research"] == "To do"
    assert row["values"]["Jobs affected"] == 2  # still the number of jobs in the list
    assert lines(row)[0].startswith(f"Solved {TODAY.day} ")
    assert "copy on freehire.me (Workday)" in lines(row)[0]
    w.repo.rows[pid(2)]["body"] = [source, FULL]
    w.repo.rows[pid(2)]["Screen verdict"] = "Apply high"  # screened meanwhile
    assert w.fetch().closed == 1
    assert row["values"]["Research"] == "Done"
    assert row["values"]["What I found"] == (
        "Solved: the text came from copy on freehire.me (Workday)")
    # the same problem comes back: the same row, open again
    w.repo.rows[pid(3)] = {k: v for k, v in job(3, role="Platform").items() if k != "page_id"}
    out = w.fetch({pid(3): NO_CAREERS})
    assert out.new == 0 and row["values"]["Research"] == "To do"
    assert row["values"]["Jobs affected"] == 3


def test_an_expired_job_does_not_solve_the_problem():
    w = World(job(1))
    w.fetch({pid(1): NO_CAREERS})
    w.repo.rows[pid(1)]["Status"] = "Expired"
    assert w.fetch().closed == 0
    assert w.table.pages[0]["values"]["Research"] == "To do"
    assert lines(w.table.pages[0])[0].startswith("Open ")


def test_a_job_is_in_exactly_one_row_when_its_cause_gets_clear():
    w = World(job(1), job(2, role="SRE"))
    w.fetch({}, unreached=[pid(1), pid(2)])
    [row] = w.table.pages
    assert row["values"]["Root cause"] == "Not clear yet"
    assert "ran out before this job" in row["values"]["What the bot wrote"]
    w.fetch({pid(1): NO_CAREERS}, unreached=[pid(2)])
    unclear, clear = w.table.pages
    assert (unclear["values"]["Jobs affected"], clear["values"]["Jobs affected"]) == (1, 1)
    assert pid(1) not in str(lines(unclear)) and pid(1) in str(lines(clear))
    w.fetch({pid(2): NO_CAREERS})
    assert unclear["values"]["Research"] == "Done" and lines(unclear) == []
    assert "What I found" not in unclear["values"]  # moved, not solved
    assert clear["values"]["Jobs affected"] == 2


def test_dev_and_prod_share_a_row_and_one_job_counts_once():
    prod = World(job(1))
    prod.fetch({pid(1): NO_CAREERS})
    dev = World(job(71), job(72, role="SRE"), env="dev")
    dev.table = prod.table
    dev.fetch({pid(71): NO_CAREERS, pid(72): NO_CAREERS})
    [row] = prod.table.pages
    assert row["values"]["Environment"] == ["dev", "prod"]
    assert len(lines(row)) == 3 and row["values"]["Jobs affected"] == 2
    # solved on DEV only: prod still waits
    for n in (71, 72):
        dev.repo.rows[pid(n)]["body"] = ["Description source: its page", FULL]
    waiting.mark_described(dev.state, [pid(71), pid(72)], TODAY)
    dev.fetch()
    assert row["values"]["Research"] == "To do"


def test_after_a_screen_only_its_jobs_are_added():
    w = World(job(1), job(2, "Arrakis Labs"))
    w.fetch({}, only={pid(2)})
    assert [p["values"]["Company"] for p in w.table.pages] == ["Arrakis Labs"]
    assert w.fetch({}, only={pid(99)}) is None


# ------------------------------------------------------------------------- the root cause

@pytest.mark.parametrize("reason, cause", [
    ("its job list did not answer the bot (www.dune.example: HTTP 429)", jr.BLOCKED),
    ("its careers page https://dune.example/jobs did not answer or listed no jobs. Pages read: "
     "https://dune.example/jobs: HTTP 403.", jr.BLOCKED),
    ("its careers page https://dune.example/jobs did not answer or listed no jobs. Pages read: "
     "https://dune.example/jobs: opened, 0 job titles.", jr.NOT_FOLLOWED),
    ("no careers page found for it", jr.NOT_FOUND),
    ("its job board does not list all its jobs (the summary's line): put the right Careers URL",
     jr.NOT_FOUND),
    ("its job list needs the browser, and no browser page was left for it", jr.BROWSER),
    ("the job is on its job list, but its page could not be read (HTTP 403)", jr.BLOCKED),
    ("the job is on its job list, but its page could not be read (no job text found on the "
     "page)", jr.BROWSER),
    ("not on the company's own job list (likely a ghost job)", jr.CLOSED),
    ("Company site check (2026-12-28): not on Dune's own job list (likely a ghost job, or not "
     "there yet).", jr.CLOSED),
    (jr.NOT_REACHED, jr.UNCLEAR), (jr.NO_REASON, jr.UNCLEAR)])
def test_the_root_cause_comes_from_the_look_ups_own_words(reason, cause):
    row = JobRow(page_id=pid(1), company="Dune", role="SRE", board="LinkedIn",
                 url="https://www.linkedin.com/jobs/view/4000000001/")
    assert jr.cause_of(row, reason).root == cause


def test_every_root_cause_is_an_option_of_the_column():
    options = {"Board name guessed wrong", "Careers page found but its job list not followed",
               "Careers page not found or wrong", "Job system not supported",
               "Site blocks or did not answer the bot", "Needs a browser (JavaScript list)",
               "Title differs on the company site", "Place differs on the company site",
               "Recruiter hides the job or the client", "Only on job boards the bot may not open",
               "Copy exists on another public board", "Job link could be read but was not",
               "Closed or not found any more", "Wrong company name in the row",
               "Not a job for us (should be skipped)", "Not clear yet"}
    assert {jr.BLOCKED, jr.NOT_FOUND, jr.NOT_FOLLOWED, jr.BROWSER, jr.CLOSED, jr.BOARD_ONLY,
            jr.WRONG_NAME, jr.UNCLEAR} <= options


def test_the_reason_of_an_earlier_run_is_read_from_the_page():
    note = ("Company site check (2026-09-30): Dune Pensions's own site could not be checked (no "
            "careers page found for it). The job waits for /jd.")
    w = World(job(1, body=["Description source: LinkedIn (snippet only)", "Short.", note]))
    w.fetch()
    assert w.table.pages[0]["values"]["Root cause"] == jr.NOT_FOUND
    assert w.table.pages[0]["values"]["What the bot wrote"] == note


@pytest.mark.parametrize("link, clean", [
    ("https://www.adzuna.nl/details/601?utm_medium=api&utm_source=91e1",
     "https://www.adzuna.nl/details/601"),
    ("https://www.linkedin.com/comm/jobs/view/4012345678/?trackingId=x&otpToken=y",
     "https://www.linkedin.com/jobs/view/4012345678/"),
    ("https://jobs.dune.example/1?id=7", "https://jobs.dune.example/1?id=7"), (None, "")])
def test_links_are_clean(link, clean):
    assert jr.clean_link(link) == clean


# ---------------------------------------------------------------- refused, and not here

def test_a_row_notion_refuses_is_written_the_next_time(caplog):
    w = World(job(1), job(2, role="SRE"))
    w.fetch({pid(1): NO_CAREERS}, only={pid(1)})
    real, w.table.add_lines = w.table.add_lines, lambda *a: (_ for _ in ()).throw(
        http.HttpError("HTTP 400 validation_error", 400))
    line = jr.note_run(lambda: w.fetch({pid(2): NO_CAREERS}))
    assert "1 not written (tried again next time)" in line and "HTTP 400" in caplog.text
    w.table.add_lines = real
    w.fetch({pid(2): NO_CAREERS})
    assert w.table.pages[0]["values"]["Jobs affected"] == 2


def test_a_fetch_goes_on_when_the_table_does_not_answer():
    def broken():
        raise http.HttpError("HTTP 503", 503)

    deps = fake_deps(S)
    deps.research = broken
    summary = run_sweep(S, deps, TODAY, sources=("adzuna",), state=FakeBotState())
    assert summary.new and "could not be updated" in summary.research_line


def test_a_fetch_puts_its_waiting_jobs_on_the_list():
    table = FakeProblemTable()
    deps = fake_deps(S, repo=FakeJobsRepo([job(1)]))
    deps.research = lambda: table
    summary = run_sweep(S, deps, TODAY, sources=("adzuna",), state=FakeBotState())
    assert "Dune Pensions" in [p["values"]["Company"] for p in table.pages]
    assert "JD research table: " in summary.friendly_text()


@pytest.mark.parametrize("env, writes", [("dev", True), ("prod", True), ("local", False)])
def test_the_two_bots_write_one_table_and_your_pc_does_not(env, writes):
    target = safety.jd_research_write_target(load_settings(env, {}))
    assert bool(target) is writes
    if writes:
        assert target == "43f6edc2-b0d4-8139-8300-000b8ca7d752"


# ------------------------------------------------------------------- the real table client

def test_a_column_the_table_lacks_is_left_out_of_the_write():
    sent = []

    def answer(request):
        body = json.loads(request.content) if request.content else None
        sent.append((request.method, request.url.path, body))
        if request.url.path.startswith("/v1/data_sources"):
            return httpx.Response(200, json={"properties": {"Job": {}, "Company": {},
                                                            "Research": {}}})
        return httpx.Response(200, json={"id": pid(5)})

    http.set_transport(httpx.MockTransport(answer))
    try:
        s = load_settings("dev", {})
        table = notion_repo.jd_research_table(
            s, notion_repo.NotionClient("token", s, sleep=lambda x: None))
        assert "Jobs affected" in table.missing_columns()
        assert table.create({"Job": "A", "Company": "B", "Jobs affected": 3}, ["Open x"]) == pid(5)
        table.update(pid(5), {"Jobs affected": 4})  # nothing it knows: no request
        table.update(pid(5), {"Research": "Done", "Jobs affected": 4})
        table.set_line("b1", "Solved")
    finally:
        http.set_transport(None)
    posts = [body for method, _path, body in sent if method == "POST"]
    assert set(posts[0]["properties"]) == {"Job", "Company"} and len(posts[0]["children"]) == 1
    patches = [(path, body) for method, path, body in sent if method == "PATCH"]
    assert patches[0][1] == {"properties": {"Research": {"select": {"name": "Done"}}}}
    assert patches[1][0] == "/v1/blocks/b1" and len(patches) == 2


def test_a_line_reads_back_as_it_was_written():
    text = ("Solved 30 Dec [prod] Dune, DevOps: Cloud (Zeist): "
            f"https://www.notion.so/{pid(7)} (its page)")
    line = read_line("b", text)
    assert line.text() == text and line.label == "Dune, DevOps: Cloud (Zeist)"
    assert read_line("b", "a sentence you wrote yourself") is None
    assert len(bare("3f43edc2-b0d4-8139-8300-000b8ca7d752")) == 32 and bare("p-1") == "p-1"
    link = "Open [prod] a form: https://jobs.dune.example/apply/1?gh_jid=7"
    assert read_line("b", link).job == "https://jobs.dune.example/apply/1?gh_jid=7"
    assert read_line("b", link).text() == link


# ---------------------------------------------------------------------- the report counts all

def test_the_report_counts_and_names_every_new_job():
    """29 Dec: "34 of 80" with 113 new jobs, and 30 of 46 reasons."""
    repo = FakeJobsRepo([{"page_id": f"p{n}", "body": ["Description source: x", FULL]
                          if n % 3 == 0 else ["short"]} for n in range(113)])
    summary = SweepSummary(new=113)
    _new_descriptions(summary, repo, {f"p{n}": f"Firm {n}, SRE" for n in range(113)}, {}, 600)
    assert (summary.new_checked, summary.new_full) == (113, 38)
    assert summary.friendly_text().count("no full description on its page") == 75
