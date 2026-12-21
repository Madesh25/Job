"""APPLY-07 retest (21 Dec 13:24 IST, /dryrun BETBY on Workable): C1 found no option because
the list is in the page only once the box is opened (by a click, 19:23 IST retest); the
resume upload was read as "Choose file"; the salary box with no figure got an answer the form
cleared."""

from test_form_bot import VALUES, _serve, browser
from test_telegram_bot import settings

from jobengine.apply import form_ai, form_bot
from jobengine.apply.form_bot import Field

WORKABLE = """<html><body><form>
<label for="fn">First name</label><input id="fn" name="firstname" type="text">
<label for="em">Email</label><input id="em" name="email" type="email">
<label id="CA_1_label">Select your English language proficiency</label>
<input id="CA_1" role="combobox" aria-labelledby="CA_1_label" aria-controls="CA_1_listbox"
  aria-autocomplete="list" type="text">
<div id="cv_label">Resume</div>
<label><input id="cv" type="file" aria-labelledby="cv_label cv_description_input">
  <span id="cv_description_input">Choose file</span></label>
</form>
<script>
const box = document.getElementById('CA_1');
box.addEventListener('click', () => {
  if (document.getElementById('CA_1_listbox')) { return; }
  const list = document.createElement('ul');
  list.id = 'CA_1_listbox'; list.setAttribute('role', 'listbox');
  for (const t of ['No knowledge', 'Beginner', 'Intermediate', 'Upper-intermediate', 'Fluent']) {
    const li = document.createElement('li');
    li.setAttribute('role', 'option'); li.textContent = t;
    li.addEventListener('click', () => { box.value = t; list.remove(); });
    list.appendChild(li);
  }
  document.body.appendChild(list);
});
</script></body></html>"""


@browser
def test_a_list_shown_only_when_opened_gets_fluent_for_c1(tmp_path, monkeypatch):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 100)
    values = {**VALUES, "english": "C1"}
    result = form_bot.dry_run(settings(), "https://jobs.example.com/apply", values, [],
                              folder=tmp_path, prepare=_serve(WORKABLE),
                              resume=("Madeshwaran_DevOps.pdf", b"%PDF-1.4 x"))
    got = {a.field.label: a for a in result.answers}
    level = got["Select your English language proficiency"]
    assert (level.value, level.note) == ("Fluent", "")
    assert got["Resume"].source == "resume" and "Choose file" not in got


def test_salary_words_without_a_figure_are_not_typed_in_an_amount_box():
    """Third retest (21 Dec 19:23 IST): your words had no figure and the box cleared them."""
    field = Field("s", "text", "* What is your expected monthly gross salary in EUR?")
    words = {"expected_salary": "Open, any range at or above the visa minimum"}
    got = form_bot.plan([field], words, [])[0]
    assert got.value is None and got.note == form_bot.NO_SALARY_SET
    open_box = Field("t", "textarea", "What are your salary expectations?")
    assert form_bot.plan([open_box], words, [])[0].value == words["expected_salary"]


def test_a_salary_question_with_no_figure_says_why_and_is_not_for_the_ai():
    field = Field("s", "text", "* What is your expected monthly gross salary in EUR?")
    [got] = form_bot.plan([field], {"first_name": "M"}, [])
    assert got.value is None and got.note == form_bot.NO_SALARY_SET
    assert form_ai.open_questions([got]) == []
