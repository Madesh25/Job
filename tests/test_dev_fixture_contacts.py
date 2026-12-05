"""P18 / F25-28 (4 Dec, DEV): /contacts for EY and MongoDB said "No contacts found" (the test
data knows people at Vistula Cloud only), so LinkedIn notes and drafts could not be checked
on DEV. On DEV only, the open slots get invented people at example.com addresses."""

from jobengine.config_store import ConfigStore
from jobengine.contacts import finder
from jobengine.contacts.models import HIRING, PEER, RECRUITER, ContactsResult
from jobengine.settings import load_settings


def test_only_on_dev_and_only_while_the_switch_is_on():
    on, off = ConfigStore.from_values({}), ConfigStore.from_values({finder.DEV_SWITCH: "off"})
    assert finder.dev_people_on(load_settings("dev", {}), on)
    assert not finder.dev_people_on(load_settings("dev", {}), off)
    assert not finder.dev_people_on(load_settings("prod", {}), on)
    assert not finder.dev_people_on(load_settings("local", {}), on)


def test_the_open_slots_get_invented_people():
    slots = {PEER: 2, RECRUITER: 1, HIRING: 1}
    chosen = []
    result = ContactsResult(job_id="j", company="EY", role="Azure DevOps Engineer",
                            country="Poland", target=4)

    def open_slots():
        left = dict(slots)
        for c in chosen:
            left[c.type] -= 1
        return {k: v for k, v in left.items() if v > 0}

    finder._dev_people_step("EY", "Poland", result, chosen, open_slots)
    assert [c.type for c in chosen] == [PEER, PEER, RECRUITER, HIRING]
    assert all(c.email.endswith("@example.com") for c in chosen)
    assert len({c.email for c in chosen}) == 4
    assert all(c.source == "Test data" and "DEV only" in c.notes for c in chosen)
    assert open_slots() == {}
    assert "real look-ups run in prod only" in result.notes[-1]
