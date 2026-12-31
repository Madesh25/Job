"""APPLY-32 (31 Dec, your decision D14: always UoP). A Form rule with "Answer" and "Yes" on a
checkbox was reported as filled and the box stayed empty; "Employment contract" is UoP too."""

import pytest
from test_form_bot import VALUES, _serve, browser
from test_form_rules import one, row, rules_of
from test_telegram_bot import settings

from jobengine.apply import form_bot
from jobengine.apply.form_bot import Field

BOX = Field("1", "checkbox", "I can start on a permanent agreement")


def rule(value, **more):
    return rules_of(row("Contract", "permanent agreement; contract", **{
        "Value from": f'"{value}"', **more}))


@pytest.mark.parametrize("value, option, shown", [
    ("Yes", 0, "yes"), ("Yes, always", 0, "yes"), ("No", None, "no (left unticked)"),
    ("UoP", None, "no (left unticked)")])
def test_a_rule_really_ticks_the_box_or_says_that_it_is_left(value, option, shown):
    got = one(BOX, rule(value))
    assert (got.option, got.value, got.source, got.rule) == (option, shown, "rule", "Contract")


@browser
def test_the_box_is_ticked_on_the_page(tmp_path, monkeypatch):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 50)
    seen = {}
    html = ('<html><body><form><label for="fn">First name</label><input id="fn"><label>'
            '<input type="checkbox" id="p"> I can start on a permanent agreement</label>'
            "</form></body></html>")
    form_bot.dry_run(settings(), "https://jobs.example.com/apply", VALUES, [], folder=tmp_path,
                     prepare=_serve(html), rules=rule("Yes"),
                     check=lambda p: seen.update(on=p.is_checked("#p")))
    assert seen == {"on": True}


def test_a_consent_keeps_its_own_rule():
    consent = Field("1", "checkbox", "I agree to the privacy policy for my contract")
    assert one(consent, rule("Yes")).option is None  # not mandatory: never ticked


# ---------------------------------------------------------------- UoP by its other names

@pytest.mark.parametrize("options, picked", [
    (["B2B contract", "Employment contract"], "Employment contract"),
    (["B2B", "Umowa o pracę"], "Umowa o pracę"),
    (["B2B", "Umowa o pracę (UoP)"], "Umowa o pracę (UoP)"),
    (["Contract of employment", "B2B"], "Contract of employment"),
    (["Freelance", "Permanent employment"], "Permanent employment"),
    (["Permanent contract", "Temporary"], "Permanent contract"),
    (["UoP or B2B", "B2B", "UoP"], "UoP"), (["UoP / B2B", "Employment contract"],
                                            "Employment contract"),
    (["B2B or UoP", "UoP or B2B", "B2B"], None),
    (["Employment contract or B2B", "B2B"], None), (["B2B", "Mandate contract"], None)])
@pytest.mark.parametrize("kind", ["select", "radio"])
def test_uop_in_a_list(options, picked, kind):
    got = one(Field("1", kind, "Preferred contract type", options=tuple(options)), rule("UoP"))
    assert (got.value if got.option is not None else None) == picked


def test_other_answers_choose_as_before():
    assert form_bot.choice(["B2B", "UoP"], "B2B") == 0
    assert form_bot.choice(["B2B or UoP", "B2B"], "B2B") == 1
    assert form_bot.alternatives("Contract type", "B2B") == []
    assert "Employment contract" in form_bot.alternatives("Contract type", "UoP")


DROPDOWN = """<html><body><form><label for="fn">First name</label><input id="fn">
<label for="c">Preferred contract type</label>
<input id="c" role="combobox" aria-controls="l" autocomplete="off"
 onclick="document.getElementById('l').hidden = false"
 oninput="document.getElementById('l').hidden = false">
<div id="l" role="listbox" hidden>OPTIONS</div></form><script>
document.querySelectorAll('[role=option]').forEach(o => o.onclick = () => {
  document.getElementById('c').value = o.innerText; window.picked = o.innerText; });
</script></body></html>"""


@browser
@pytest.mark.parametrize("options, picked", [
    (["UoP or B2B", "B2B contract", "Employment contract"], "Employment contract"),
    (["UoP or B2B", "B2B contract"], None)])
def test_uop_in_a_drop_down_of_the_page(tmp_path, monkeypatch, options, picked):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 50)
    html = DROPDOWN.replace("OPTIONS", "".join(f'<div role="option">{o}</div>' for o in options))
    seen = {}
    form_bot.dry_run(settings(), "https://jobs.example.com/apply", VALUES, [], folder=tmp_path,
                     prepare=_serve(html), rules=rule("UoP"),
                     check=lambda p: seen.update(at=p.evaluate("window.picked || null")))
    assert seen == {"at": picked}
