"""SCREEN-18 (23 Dec, DEV after SCREEN-17): Leaseweb (Apply high), Dot Collective (Apply
normal) and two CMT.AI jobs got the right verdict, but Skip reason still said 'Fully
remote': remote_rescreen sent None, and NotionJobsRepo._props leaves a None out of the
write. Tested through the real _props, not a fake repo."""

from jobengine.bot_state import FakeBotState
from jobengine.notion_repo import FakeJobsRepo, NotionJobsRepo
from jobengine.screen import runner
from jobengine.screen.models import JobRow, ScreenResult
from jobengine.screen.runner import ScreenDeps, plan_props
from jobengine.sweep import fit


class Client:
    def __init__(self):
        self.sent = []

    def request(self, method, path, body=None):
        self.sent.append((method, path, body))
        return {}


def written(props):
    client = Client()
    NotionJobsRepo(client, "ds").update("page", props)
    return client.sent[-1][2]["properties"]


def test_a_job_that_is_not_skipped_has_its_old_skip_reason_cleared():
    row = JobRow(page_id="p", company="Leaseweb", role="DevOps Engineer", country="Netherlands")
    props = plan_props(ScreenResult(page_id="p", verdict="Apply high"), row)
    assert written(props)["Skip reason"] == {"select": None}
    skipped = plan_props(ScreenResult(page_id="p", verdict="Skip",
                                      skip_reason=fit.FULLY_REMOTE), row)
    assert written(skipped)["Skip reason"] == {"select": {"name": fit.FULLY_REMOTE}}


def test_remote_rescreen_clears_the_reason_in_the_real_write():
    sent = {}

    class Repo(FakeJobsRepo):
        def update(self, page_id, props):
            sent[page_id] = written(props)
            super().update(page_id, props)

    repo = Repo([{"page_id": "cmt", "Company": "CMT.AI", "Role": "SRE", "City": "Dublin",
                  "Status": "Screened", "Screen verdict": "Skip",
                  "Skip reason": fit.FULLY_REMOTE}])
    deps = ScreenDeps(config=None, reference=None, repo=repo, llm=None, get_text=None,
                      state=FakeBotState())
    assert [r.page_id for r in runner.remote_rescreen(deps)] == ["cmt"]
    assert sent["cmt"]["Skip reason"] == {"select": None}
    assert sent["cmt"]["Screen verdict"] == {"select": {"name": "Unscreened"}}


def test_the_four_rows_are_cleaned_once():
    rows = [{"page_id": pid, "Company": pid, "Role": "DevOps Engineer", "Status": "Screened",
             "Screen verdict": verdict, "Skip reason": fit.FULLY_REMOTE}
            for pid, verdict in (("leaseweb", "Apply high"), ("dot", "Apply normal"),
                                 ("cmt1", "Apply low"), ("cmt2", "Apply low"),
                                 ("real", "Skip"))]
    repo = FakeJobsRepo(rows)
    deps = ScreenDeps(config=None, reference=None, repo=repo, llm=None, get_text=None,
                      state=FakeBotState())
    assert runner.clean_skip_reasons(deps) == 4
    assert [repo.rows[p]["Skip reason"] for p in ("leaseweb", "dot", "cmt1", "cmt2")] == [""] * 4
    assert repo.rows["real"]["Skip reason"] == fit.FULLY_REMOTE  # a real skip keeps it
    repo.rows["dot"]["Skip reason"] = fit.FULLY_REMOTE
    assert runner.clean_skip_reasons(deps) == 0  # once
