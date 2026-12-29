"""FETCH-18 step 1.4 (the user's yes, 23 Dec): a careers page whose job search is built with
JavaScript (no plain search link) gets the role typed into its own search box, and Enter; only
the role words, never on a sign-in page or a captcha, nothing sent."""

import re

from test_form_bot import browser
from test_job_links import BOARDS, deps, job_page, row

from jobengine.sweep import job_links, render

CAREERS = "https://careers.dunedata.com/jobs"
JS_SEARCH = ('<html><body><h1>Jobs at Dune Data</h1>'
             '<input type="search" placeholder="Search jobs"><div id="results"></div>'
             '<script src="/app.js"></script></body></html>')
RESULTS = ('<html><body><a href="https://careers.dunedata.com/jobs/77">DevOps Engineer</a>'
           '<a href="https://careers.dunedata.com/jobs/78">Data Engineer</a></body></html>')


class FakeBrowser:
    def __init__(self, html=JS_SEARCH):
        self.left, self.searched, self.opened, self.html = 10, [], [], html

    def has(self, url):
        return False

    def __call__(self, url):
        self.opened.append(url)
        self.left -= 1
        return url, self.html

    def search(self, url, role):
        self.left -= 1
        self.searched.append((url, role))
        return url, RESULTS


def test_a_javascript_search_box_gets_the_role_and_the_job_is_found():
    d = deps([row()], pages={CAREERS: JS_SEARCH,
                             "https://careers.dunedata.com/jobs/77": job_page("DevOps Engineer")},
             careers={job_links.company_key("Dune Data"): CAREERS})
    d.render = FakeBrowser()
    result = job_links.run(d, BOARDS)
    assert d.render.searched == [(CAREERS, "DevOps Engineer")]  # once, only the role
    assert d.repo.rows["p0"]["URL"] == "https://careers.dunedata.com/jobs/77"
    assert "careers page search box" in result.labels[0]


def test_no_search_box_or_no_browser_means_no_search():
    plain = JS_SEARCH.replace('<input type="search" placeholder="Search jobs">', "")
    d = deps([row()], pages={CAREERS: plain},
             careers={job_links.company_key("Dune Data"): CAREERS})
    d.render = FakeBrowser(plain)
    job_links.run(d, BOARDS)
    assert d.render.searched == []


def test_only_role_words_are_typed():
    assert render.ROLE_WORDS.sub(" ", "DevOps Engineer (m/f/d) <script>") .split() == [
        "DevOps", "Engineer", "m/f/d", "script"]


PAGE = """<html><body>
<input type="search" id="q" placeholder="Search jobs">
<ul id="list"><li>Data Engineer</li><li>DevOps Engineer</li></ul>
<script>
const q = document.getElementById('q');
q.addEventListener('keydown', e => {
  if (e.key !== 'Enter') { return; }
  for (const li of document.querySelectorAll('#list li')) {
    li.style.display = li.textContent.includes(q.value) ? '' : 'none';
  }
  window.searched = q.value;
});
</script></body></html>"""


@browser
def test_the_search_script_in_a_real_browser():
    from playwright.sync_api import sync_playwright

    from jobengine.apply import form_bot

    with sync_playwright() as p:
        b = form_bot._launch(p)
        page = b.new_page()
        page.set_content(PAGE)
        assert page.evaluate(render.SEARCH_JS, "DevOps Engineer") == "typed"
        assert page.evaluate("window.searched") == "DevOps Engineer"
        shown = page.evaluate("[...document.querySelectorAll('#list li')]"
                              ".filter(li => li.style.display !== 'none')"
                              ".map(li => li.textContent)")
        assert shown == ["DevOps Engineer"]
        page.set_content(PAGE.replace('<ul', '<input type="password"><ul'))
        assert page.evaluate(render.SEARCH_JS, "DevOps Engineer") == "a sign-in page"
        page.set_content(PAGE.replace('<ul', '<input type="search" placeholder="Search"><ul'))
        assert page.evaluate(render.SEARCH_JS, "DevOps Engineer") == "several search boxes"
        b.close()
    assert not re.search(r"\.click\(|requestSubmit|\.submit\(", render.SEARCH_JS)
