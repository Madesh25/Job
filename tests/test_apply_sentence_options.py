"""APPLY-05 (14 Dec, /dryrun on BearingPoint, Greenhouse): "Do you have an EU passport or work
permit for Ireland?" stayed empty with 'no option matches "No"': its searchable dropdown offers
sentences, and only plain lists looked for the one that says a permit or sponsorship is needed.
The privacy question offered only "Consent" and the note said 'no option matches
"Acknowledge"'. Since APPLY-23 C (29 Dec) a mandatory one gets its one accepting option."""

from test_form_bot import SAVED, VALUES, _serve, browser
from test_telegram_bot import settings

from jobengine.apply import form_bot
from jobengine.apply.form_bot import Field

LABEL = "Do you have an EU passport or work permit for Ireland?*"
SENTENCES = ("I have an EU/EEA passport",
             "I have a valid work permit for Ireland (Stamp 4 or similar)",
             "I do not require sponsorship",
             "I require sponsorship for a work permit for Ireland")


def test_the_option_that_needs_a_permit_is_picked_never_one_you_do_not_have():
    texts = [form_bot.norm(t) for t in SENTENCES]
    assert form_bot.permit_pick(texts) == 3
    assert form_bot.permit_choice(LABEL, SENTENCES, "No") == 3
    assert form_bot.permit_choice(LABEL, SENTENCES, "Yes") is None  # never a permit
    assert form_bot.permit_wanted("Will you require visa sponsorship?", "Yes")
    assert not form_bot.permit_wanted("Will you require visa sponsorship?", "No")


def test_no_need_sentences_are_not_a_need():
    for text in ("I do not require sponsorship", "I don't need a visa",
                 "I no longer need a work permit", "I need no visa sponsorship"):
        assert form_bot.NO_NEED.search(form_bot.norm(text)), text
    two = ("I require sponsorship", "I need a visa")
    assert form_bot.permit_pick([form_bot.norm(t) for t in two]) is None  # not sure: none


def test_a_plain_list_with_sentences_gets_the_permit_answer():
    [a] = form_bot.plan([Field("0", "select", LABEL, ("Select...",) + SENTENCES)], VALUES, [])
    assert (a.value, a.option) == (SENTENCES[3], 4)


def test_a_privacy_list_with_only_consent_is_accepted_when_it_is_mandatory():
    field = Field("0", "select", "GDPR privacy notice*", ("Select...", "Consent"))
    [a] = form_bot.plan([field], VALUES, [])
    assert (a.value, a.option, a.source) == ("Consent", 1, "consent")
    optional = Field("0", "select", "GDPR privacy notice", ("Select...", "Consent"))
    [a] = form_bot.plan([optional], VALUES, [])
    assert (a.value, a.option, a.note) == (None, None, form_bot.CONSENT_NOTE)
    acknowledge = Field("1", "select", "GDPR privacy notice*", ("Select...", "Acknowledge"))
    [b] = form_bot.plan([acknowledge], VALUES, [])  # APPLY-02 stays: a notice acknowledged
    assert (b.value, b.option) == ("Acknowledge", 1)


def test_the_dropdown_script_has_the_same_rule():
    assert "NEEDS_PERMIT" in form_bot.CHOOSE_JS and "NO_NEED" in form_bot.CHOOSE_JS
    assert "permit" in form_bot.CHOOSE_JS.split("=>", 1)[0]


GREENHOUSE_FORM = """<!doctype html><html><head><title>Apply</title></head><body><form>
<label for="fn">First Name*</label><input id="fn" name="first_name" required>
<div id="boxes"></div>
<button type="submit">Submit application</button></form>
<script>
/* Like BearingPoint's Greenhouse form (14 Dec): the list opens on key-up only and shows the
   options that contain the typed text. */
function combo(id, label, options) {
  const box = document.createElement('div');
  box.innerHTML = `<label id="${id}-l" for="${id}">${label}</label><div class="wrap">
    <div class="select__control"><div class="select__value-container">
    <div class="select__single-value" id="${id}-v"></div>
    <div class="select__input-container"><input id="${id}" role="combobox"
      aria-autocomplete="list" aria-labelledby="${id}-l" aria-required="true"></div></div></div>
    <div class="menu"></div></div>`;
  document.getElementById('boxes').appendChild(box);
  const input = box.querySelector('input'), menu = box.querySelector('.menu');
  let open = false;
  const draw = () => {
    const typed = input.value.toLowerCase();
    menu.innerHTML = (open ? options.filter(o => o.toLowerCase().includes(typed)) : [])
      .map((o, i) => `<div role="option" id="react-select-${id}-option-${i}">${o}</div>`).join('');
    for (const o of menu.querySelectorAll('[role=option]')) {
      o.addEventListener('click', () => { box.querySelector('.select__single-value')
        .textContent = o.textContent; input.value = ''; open = false; draw(); });
    }
  };
  input.addEventListener('input', draw);
  box.querySelector('.wrap').addEventListener('keyup', () => { open = true; draw(); });
  input.addEventListener('blur', () => setTimeout(() => { input.value = ''; open = false;
    draw(); }, 100));
}
combo('q1', 'LABEL', SENTENCES);
combo('q2', 'GDPR Privacy Notice*', ['Consent']);
</script></body></html>""".replace("'LABEL'", repr(LABEL)).replace(
    "SENTENCES", "[" + ", ".join(repr(s) for s in SENTENCES) + "]")


@browser
def test_greenhouse_dropdowns_get_the_permit_sentence_and_the_mandatory_consent(
        tmp_path, monkeypatch):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 100)
    seen = {}

    def check(page):
        page.wait_for_timeout(300)
        seen.update(page.evaluate("""() => ({q1: document.getElementById('q1-v').textContent,
          q2: document.getElementById('q2-v').textContent})"""))

    result = form_bot.dry_run(settings(), "https://jobs.example.com/apply", VALUES, SAVED,
                              folder=tmp_path, prepare=_serve(GREENHOUSE_FORM), check=check)
    assert not result.stopped, result.stopped
    assert seen == {"q1": SENTENCES[3], "q2": "Consent"}
    got = {a.field.label: a for a in result.answers}
    assert (got[LABEL].value, got[LABEL].note) == (SENTENCES[3], "")
    privacy = got["GDPR Privacy Notice*"]
    assert (privacy.value, privacy.source, privacy.note) == ("Consent", "consent", "")
