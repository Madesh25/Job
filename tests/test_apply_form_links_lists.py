"""APPLY-02 (9 Dec, final test): /dryrun on Online Payment Platform's Recruitee job page
(its own domain) stopped "no application form"; Schuberg Philis's page with ?gh_jid= had "no
form fields found" (the Greenhouse form is embedded); InterSystems's School, Degree and the
"Data Protection Information Notice" matched no option. Auto-apply fills unattended, so
each of these stopped it."""

from test_form_bot import _serve, browser, settings

from jobengine.apply import form_bot
from jobengine.apply.form_bot import Field, alternatives, plan

OPP = "https://jobs.onlinepaymentplatform.com/o/site-reliability-engineer"
RECRUITEE_PAGE = '<html><head><script src="https://d10zminp1cyta8.cloudfront.net/recruitee.js">'
SCHUBERG = "https://schubergphilis.com/careers/4567890?gh_jid=4567890"
GH_PAGE = ('<script src="https://boards.greenhouse.io/embed/job_board/js?for=schubergphilis">'
           "</script>")


def test_a_recruitee_board_on_the_company_domain_gives_its_form():
    assert form_bot.form_page(OPP, RECRUITEE_PAGE) == OPP + "/c/new"
    assert form_bot.form_page(OPP) is None  # no sign of Recruitee: not guessed
    assert form_bot.form_page("https://x.recruitee.com/o/devops") == \
        "https://x.recruitee.com/o/devops/c/new"


def test_a_gh_jid_page_gives_the_greenhouse_embedded_form():
    assert form_bot.form_page(SCHUBERG, GH_PAGE) == \
        "https://job-boards.greenhouse.io/embed/job_app?for=schubergphilis&token=4567890"
    # no Greenhouse script on the page: the site's own name
    assert form_bot.form_page("https://www.mongodb.com/careers/job/?gh_jid=8349259") == \
        "https://job-boards.greenhouse.io/embed/job_app?for=mongodb&token=8349259"


def test_fixed_lists_get_their_option():
    degree = Field("0", "select", "Degree*", options=("High School", "Bachelor's Degree",
                                                      "Master's Degree", "Other"))
    school = Field("1", "select", "School*", options=("Delft University of Technology",
                                                      "Anna University, Chennai", "Other"))
    notice = Field("2", "select", "Data Protection Information Notice*",
                   options=("Select...", "I acknowledge"))
    saved = [{"q": "Degree", "a": "B.E. Electronics and Communication"},
             {"q": "School", "a": "Sri Example College of Engineering"}]
    got = {a.field.label: a for a in plan([degree, school, notice], {}, saved)}
    assert got["Degree*"].value == "Bachelor's Degree"
    assert got["School*"].value == "Other"  # not on the list
    assert (got["Data Protection Information Notice*"].value,
            got["Data Protection Information Notice*"].source) == ("I acknowledge", "notice")
    close = [{"q": "Degree", "a": "B.Tech"}, {"q": "School", "a": "Anna University"}]
    got = {a.field.label: a for a in plan([degree, school], {}, close)}
    assert got["School*"].value == "Anna University, Chennai"  # the closest option


def test_alternatives_only_for_fixed_list_questions():
    assert alternatives("Degree", "M.Sc. Computer Science")[0] == "Master's Degree"
    assert alternatives("School name", "Some College") == ["Other"]
    assert alternatives("Why do you want this job?", "Because") == []
    assert alternatives("Highest degree of travel you accept", "50%") == []


GH_LIST_FORM = """<!doctype html><html><head><title>Apply</title></head><body><form>
<label for="fn">First Name*</label><input id="fn" name="first_name" required>
<label for="em">Email*</label><input id="em" type="email" name="email" required>
<div id="boxes"></div></form>
<script>
function combo(id, label, options) {
  const box = document.createElement('div');
  box.innerHTML = `<label id="${id}-l" for="${id}">${label}</label><div class="wrap">
    <div class="select__single-value" id="${id}-v"></div>
    <input id="${id}" role="combobox" aria-autocomplete="list" aria-labelledby="${id}-l">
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
}
combo('deg', 'Degree*', ['High School', "Bachelor's Degree", "Master's Degree"]);
combo('sch', 'School*', ['Delft University of Technology', 'Other']);
</script></body></html>"""


@browser
def test_greenhouse_dropdowns_take_bachelor_and_other(tmp_path, monkeypatch):
    monkeypatch.setattr(form_bot, "SETTLE_MS", 100)
    seen = {}

    def check(page):
        page.wait_for_timeout(300)
        seen.update(page.evaluate("""() => ({deg: document.getElementById('deg-v').textContent,
          sch: document.getElementById('sch-v').textContent})"""))

    saved = [{"q": "Degree", "a": "B.E. Electronics"},
             {"q": "School", "a": "Sri Example College of Engineering"}]
    values = {"first_name": "Madeshwaran", "email": "me@example.com"}
    result = form_bot.dry_run(settings(), "https://jobs.example.com/apply", values, saved,
                              folder=tmp_path, prepare=_serve(GH_LIST_FORM), check=check)
    assert not result.stopped, result.stopped
    assert seen == {"deg": "Bachelor's Degree", "sch": "Other"}
