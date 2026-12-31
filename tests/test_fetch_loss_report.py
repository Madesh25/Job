"""FETCH 10: every posting of a /fetch is counted per source, dropped ones with the reason."""

from test_runner import TODAY, S
from test_telegram_bot import Clock, settings

from jobengine import http
from jobengine import telegram_bot as tb
from jobengine.bot_state import FakeBotState
from jobengine.screen.desk import fake_desk
from jobengine.sweep.fakes import FAKE_TODAY
from jobengine.sweep.models import ALREADY, MERGED, SAVED, LossReport
from jobengine.sweep.runner import LAST_REPORT, SOURCE_LABELS, fake_deps, run_sweep


def sweep(deps=None):
    state = FakeBotState()
    summary = run_sweep(S, deps or fake_deps(S), TODAY, state=state)
    return summary, state


def test_every_posting_lands_in_one_bucket():
    summary, _ = sweep()
    for source, read in summary.sources.items():
        assert summary.loss.read(source) == read, source
    total = sum(summary.sources.values())
    assert sum(summary.loss.read(s) for s in summary.loss.by_source) == total
    saved = sum(c.get(SAVED, 0) for c in summary.loss.by_source.values())
    assert saved == summary.new
    # A merged posting (the same new job from a second source) is an update of the new row.
    kept = sum(c.get(ALREADY, 0) + c.get(MERGED, 0) for c in summary.loss.by_source.values())
    assert kept == summary.updated + summary.reposts


def test_summary_has_the_per_source_lines():
    summary, _ = sweep()
    text = summary.friendly_text()
    assert "Where the postings went (per source; /fetchreport lists the dropped jobs):" in text
    assert ("- Email alerts: 6 read: 4 saved as a new job, 1 already in Notion (updated), "
            "1 senior or other excluded title") in text


def test_dropped_jobs_keep_their_reason_and_source():
    summary, state = sweep()
    berlin = "Kubernetes Platform Engineer | Wawel Soft | Berlin, Deutschland"
    assert ("adzuna", "place not recognised", berlin) in summary.loss.dropped
    stored = LossReport.from_state(state.get(LAST_REPORT))
    assert stored.by_source == summary.loss.by_source
    assert stored.dropped == summary.loss.dropped


def test_report_text_and_word_filter():
    summary, state = sweep()
    report = LossReport.from_state(state.get(LAST_REPORT))
    text = report.report_text(dict(SOURCE_LABELS), "2026-10-01")
    assert text.startswith("Last /fetch (2026-10-01), where the postings went:")
    assert "\nsenior or other excluded title (2):\n" in text
    only = report.report_text(dict(SOURCE_LABELS), "2026-10-01", "place")
    assert "place not recognised (1):" in only and "posted too long ago" not in only
    assert "- Kubernetes Platform Engineer | Wawel Soft | Berlin, Deutschland [Adzuna]" in only
    none = report.report_text(dict(SOURCE_LABELS), "2026-10-01", "zzz")
    assert none.endswith("No dropped jobs match 'zzz'.")


def test_a_refused_row_is_counted_not_lost():
    deps = fake_deps(S)
    real = deps.repo.create
    calls = []

    def create(plan, blocks):
        calls.append(plan)
        if len(calls) == 1:
            raise http.HttpError("POST /v1/pages failed: HTTP 400", 400)
        return real(plan, blocks)

    deps.repo.create = create
    summary, _ = sweep(deps)
    refused = sum(c.get("Notion refused the row", 0) for c in summary.loss.by_source.values())
    assert refused >= 1
    for source, read in summary.sources.items():
        assert summary.loss.read(source) == read


def test_fetchreport_command():
    d = fake_desk(settings(), FAKE_TODAY, now=Clock())
    assert d.fetchreport_command()[0].text.startswith("No /fetch has run yet")
    summary, _ = sweep()
    d.state.set(LAST_REPORT, summary.loss.to_state("2026-10-01"))
    text = d.fetchreport_command("adzuna")[0].text
    assert "(matching 'adzuna')" in text and "[Adzuna]" in text
    assert "fetchreport" in {c["command"] for c in tb.bot_commands()}


def test_every_reason_keeps_examples_and_complete_counts():
    # 1 Oct test T3: one cap of 400 dropped jobs let the first reasons fill it, so later
    # reasons (too senior, B2B, low skill) showed no examples and smaller counts.
    from jobengine.sweep.models import MAX_DROPPED_PER_REASON, LossReport

    report = LossReport()
    for i in range(500):
        report.add("adzuna", "title not DevOps-type", f"Software Engineer {i}")
    report.add("adzuna", "Low skill match", "Cloud Engineer | Acme")
    text = report.report_text({"adzuna": "Adzuna"}, "2026-10-01")
    assert "title not DevOps-type (500):" in text
    assert f"- ... and {500 - 5} more" in text
    assert "Low skill match (1):\n- Cloud Engineer | Acme [Adzuna]" in text
    assert (f"(Shown: up to 5 jobs per reason. The report keeps up to "
            f"{MAX_DROPPED_PER_REASON} jobs per source and reason") in text
    assert "Cloud Engineer | Acme" in report.report_text({"adzuna": "Adzuna"}, "x", "skill")
    assert len(report.dropped) == MAX_DROPPED_PER_REASON + 1


def test_fetchreport_has_a_button_per_big_reason():
    # 1 Oct test R3: the / menu cannot suggest "/fetchreport senior"; buttons open a reason.
    d = fake_desk(settings(), FAKE_TODAY, now=Clock())
    summary, _ = sweep()
    d.state.set(LAST_REPORT, summary.loss.to_state("2026-10-01"))
    [reply] = d.fetchreport_command()  # 23 Nov: one short answer, sources by button
    assert reply.buttons and all(data.startswith("fr:") for _, data in reply.buttons)
    assert reply.buttons[-1] == ("Each source, all time", "fr:sources")
    reason = reply.buttons[0][1][3:]
    [detail] = d.tap(reply.buttons[0][1])
    assert f"(matching {reason!r})" in detail.text and not detail.buttons


def test_long_messages_are_split_not_cut():
    # 1 Oct tests R2, R3: /alertcheck and /fetchreport answers were cut off at 4000 characters.
    from jobengine.telegram_bot import split_text

    text = "\n".join(f"line {i} " + "x" * 50 for i in range(200))
    parts = split_text(text)
    assert len(parts) > 1 and all(len(p) <= 4000 for p in parts)
    assert "\n".join(parts) == text
    assert split_text("short") == ["short"]
    assert all(len(p) <= 4000 for p in split_text("y" * 9000))


def test_a_reason_list_takes_jobs_from_every_source_and_each_job_once():
    # 5 Oct test P3: Email alerts and Adzuna filled the 40 lines, Jooble never showed, and
    # one Kalepa job was listed twice.
    from jobengine.sweep.models import LossReport

    report = LossReport()
    for i in range(30):
        report.add("gmail", "title not DevOps-type", f"Mail job {i}")
        report.add("adzuna", "title not DevOps-type", f"Adzuna job {i}")
        report.add("jooble", "title not DevOps-type", f"Jooble job {i}")
    report.add("gmail", "title not DevOps-type", "Mail job 0")
    labels = {"gmail": "Email alerts", "adzuna": "Adzuna", "jooble": "Jooble"}
    text = report.report_text(labels, "2026-10-05", "devops")
    assert "[Jooble]" in text and text.count("- Mail job 0 [Email alerts]") == 1


def test_the_same_job_is_listed_once_but_counted_per_posting():
    # Phase 9 P9-18: one job, two postings, shown twice under "Dutch required".
    from jobengine.sweep.models import LossReport

    loss = LossReport()
    for _ in range(2):
        loss.add("ats", "Dutch required", "Rabobank, Cloud Engineer (Netherlands)")
    assert loss.by_source["ats"]["Dutch required"] == 2
    assert loss.dropped == [("ats", "Dutch required", "Rabobank, Cloud Engineer (Netherlands)")]


def test_fetchreport_without_a_word_is_a_short_overview():
    """23 Nov, your ask: the report (3 messages, 5 jobs per reason) was too long to read."""
    from jobengine.sweep.models import ALREADY, SAVED, LossReport

    report = LossReport()
    for _ in range(4):
        report.add("adzuna", SAVED)
    for _ in range(17):
        report.add("adzuna", ALREADY)
    for i in range(30):
        report.add("adzuna", "title not DevOps-type", f"QA Engineer {i}")
    for _ in range(15):
        report.add("gmail", SAVED)
    report.add("gmail", "too senior", "Senior SRE | Acme")
    text = report.overview_text({"adzuna": "Adzuna", "gmail": "Email alerts"}, "2026-11-23")
    assert text.splitlines() == [
        "\U0001F4CA Last /fetch (2026-11-23): 67 postings read",
        "\U0001F195 19 new \u00b7 \U0001F501 17 seen before \u00b7 \U0001F6AB 31 left out", "",
        "New jobs per source:", "- Email alerts: 15 of 16", "- Adzuna: 4 of 51", "",
        "Left out, biggest first:", "- title not DevOps-type: 30", "- too senior: 1", "",
        "Tap a reason, or send /fetchreport <word> (for example /fetchreport adzuna), to see "
        "its jobs. /fetchreport sources: each source over all time."]
    assert "QA Engineer" not in text  # the jobs come with a word or a button


def test_the_short_fetch_message_has_only_what_happened_and_what_needs_you():
    """23 Nov: 50 lines a /fetch were too many; the full report is in the Run Log page."""
    from jobengine.sweep.models import SweepSummary

    s = SweepSummary(new=19, updated=60, reposts=7, skipped=733, too_senior=35, too_old=97,
                     needs_language=18, low_match=1, other_cities=19,
                     countries=["Poland", "Netherlands", "Ireland"],
                     new_by_country={"Poland": 8, "Netherlands": 7, "Ireland": 4},
                     direct_links=["a"] * 6, direct_links_tried=17, closed_jobs=["x"] * 32,
                     not_on_site_yet=1, site_unchecked=10, alert_emails=33,
                     blocked_sites=["LSEG (HTTP 429)"], new_companies=71)
    text = s.short_text()
    assert text.splitlines() == [
        "✅ Job search finished", "",
        "\U0001F195 New jobs: 19 (\U0001F1F5\U0001F1F1 8 · \U0001F1F3\U0001F1F1 7 · "
        "\U0001F1EE\U0001F1EA 4)",
        "\U0001F3AF Own job link found: 6 of 17 looked up",
        "\U0001F9F9 Closed jobs taken off your list: 32",
        "\U0001F501 Seen before: 67 · \U0001F6AB Not for you: 903", "",
        "⚠️ For you:",
        "- 11 job(s) were looked up and still wait for /jd (the bot could not read their "
        "page)"]
    assert "LSEG" in s.friendly_text()  # the full report keeps every detail
    quiet = SweepSummary(new=0, countries=["Poland"], alert_emails=0).short_text()
    assert "- no alert email was read: check the Gmail labels and /health" in quiet


def test_older_jobs_that_were_looked_up_again_are_not_called_new():
    """LOG-23 (prod, 31 Dec, /runnow check): "New jobs: 0" and "27 new job(s) wait for /jd"."""
    from jobengine.sweep.models import SweepSummary

    text = SweepSummary(new=0, countries=["Poland"], not_on_site_yet=20, site_unchecked=7,
                        direct_links_tried=27, alert_emails=3).short_text()
    assert "New jobs: 0" in text and "27 job(s) were looked up and still wait for /jd" in text
    assert "new job(s)" not in text
    # really new ones keep their own line
    text = SweepSummary(new=2, countries=["Poland"], new_without=["a", "b"], site_unchecked=9,
                        alert_emails=3).short_text()
    assert "2 new job(s) without a full description wait for /jd" in text
    assert "looked up and still" not in text
