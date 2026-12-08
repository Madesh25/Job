"""Leftover credits (8 Dec, your idea of 23 Oct built in full): every account of Prospeo,
Hunter and Tomba spends what is left before it renews: your connections, then contacts at
Target Companies with no job yet, then checks of Unverified emails. Test data only."""

from datetime import date
from types import SimpleNamespace

from jobengine.bot_state import FakeBotState
from jobengine.contacts import leftover
from jobengine.contacts.finder import accounts
from jobengine.notion_repo import FakeContactsRepo
from jobengine.settings import load_settings

TODAY = date(2026, 12, 8)
S = load_settings("local", {}).model_copy(update={
    "tomba_api_key": "tk", "tomba_api_secret": "ts", "hunter_api_key": "hk",
    "hunter_api_key_2": "hk2"})
ACME = SimpleNamespace(name="Acme", domain="acme.example.com", region="NL", active=True)
BUSY = SimpleNamespace(name="Busy Co", domain="busy.example.com", region="PL", active=True)
NO_DOMAIN = SimpleNamespace(name="Nodomain", domain=None, region="IE", active=True)


def tomba_request(log):
    def call(method, url, **kw):
        log.append(url)
        if "domain-search" in url:
            return {"data": {"emails": [
                {"email": "eva@acme.example.com", "first_name": "Eva", "last_name": "Test",
                 "position": "DevOps Engineer", "country": "NL", "type": "personal",
                 "verification": {"status": "valid"}},
                {"email": "hr@acme.example.com", "type": "generic"}]}}
        if "email-verifier" in url:
            ok = "good" in url
            return {"data": {"email": {"status": "valid" if ok else "invalid"}}}
        return {}
    return call


def test_the_companies_that_get_contacts_ahead():
    jobs = [{"Company": "Busy Co", "Status": "Applied"}]
    known = [("c1", {"Company": "Busy Co", "Date found": TODAY, "Title": "SRE",
                     "Type": "Peer engineer"})]
    assert leftover.ahead_companies([ACME, BUSY, NO_DOMAIN], jobs, known, TODAY, 6) == [ACME]


def test_tomba_finds_contacts_ahead_then_checks_emails():
    log = []
    contacts = FakeContactsRepo([
        {"page_id": "u1", "Name": "Old Good", "Email": "good@x.example.com",
         "Status": "Unverified", "Company": "X", "Date found": "2026-11-01"},
        {"page_id": "u2", "Name": "Old Bad", "Email": "bad@x.example.com",
         "Status": "Unverified", "Company": "X", "Date found": "2026-11-02"}])
    spent = leftover.spend("tomba", "tomba", S, tomba_request(log), 5, connections=None,
                           connection_rows=None, targets=[ACME], contacts=contacts,
                           job_rows=[], today=TODAY, months=6)
    assert (spent.ahead, spent.verified, spent.invalid) == (1, 1, 1)
    made = [p for kind, _pid, p in contacts.writes if kind == "create"]
    assert made[0]["Email"] == "eva@acme.example.com" and made[0]["Related jobs"] == []
    assert made[0]["Notes"].startswith(leftover.AHEAD_NOTE)
    assert contacts.rows["u1"]["Status"] == "Verified"
    assert contacts.rows["u2"]["Status"] == "Dead end"
    assert spent.line().startswith("Leftover credits, Tomba: 5 left before renewal, 3 used: "
                                   "1 contact(s) found ahead at Target Companies, 1 email(s) "
                                   "verified, 1 invalid.")


def test_hunters_email_check():
    def request(method, url, **kw):
        return {"data": {"status": "accept_all" if "maybe" in kw["params"]["email"] else
                         "valid"}}
    assert leftover.verify("hunter", S, request, "a@b.example.com") == "valid"
    assert leftover.verify("hunter", S, request, "maybe@b.example.com") is None


def test_second_accounts_and_tomba_are_asked_too():
    assert [a for a, _ in accounts("hunter", S)] == ["hunter", "hunter_2"]
    assert leftover.account_balance("tomba", S, lambda *a, **k: {"data": {"requests": {
        "domains": {"used": 20, "available": 25}}}}, TODAY)[0] == 5


def test_the_evening_report_keeps_todays_lines():
    state = FakeBotState()
    leftover.note_report(state, TODAY, ["a"])
    leftover.note_report(state, TODAY, ["b"])
    assert leftover.report_lines(state, TODAY) == ["a", "b"]
    assert leftover.report_lines(state, date(2026, 12, 9)) == []
