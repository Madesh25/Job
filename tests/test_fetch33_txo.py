"""FETCH-33 part D (28 Dec): Txo PL posts other companies' jobs (its texts name Cyclad, Scalo,
Andersen), so a job of theirs is not saved."""

from jobengine.settings import load_settings
from jobengine.sweep import normalize
from jobengine.sweep.models import RawPosting

RULES = normalize.Rules.from_config(load_settings("dev").sweep)


def saved(company):
    raw = RawPosting(source="freehire", board="Other", title="Azure DevOps Engineer",
                     company=company, location_text="Warsaw, Poland", url="https://x.example/1",
                     posting_id="1")
    return normalize.normalize(raw, RULES, ("Poland",))


def test_txo_pl_is_not_the_employer():
    for name in ("Txo PL", "TXO PL", "Txo PL Sp. z o.o."):
        assert saved(name).reason == normalize.REPOSTER
    for name in ("Texo Poland", "TXO Systems"):
        assert saved(name).company == name
