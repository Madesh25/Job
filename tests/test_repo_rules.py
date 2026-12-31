import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {
    ".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".ruff_cache", "build", "dist"
}

LONG_DASHES = ["\u2014", "\u2013"]

# Built from pieces so this file does not match its own patterns.
SECRET_PATTERNS = [
    re.compile(re.escape("sk-" + "ant-")),
    re.compile(r"\d{8,10}:[A-Za-z0-9_-]{35}"),
    re.compile(re.escape('"private' + '_key":')),
    re.compile("ya" + r"29\."),
]

GMAIL_WRITE_CALLS = ["drafts" + "()", "messages" + "().send"]
GMAIL_WRITE_ALLOWED = {"src/jobengine/safety.py", "src/jobengine/gmail_client.py"}


def repo_text_files() -> list[Path]:
    files = []
    for path in ROOT.rglob("*"):
        rel = path.relative_to(ROOT)
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS or part.endswith(".egg-info") for part in rel.parts):
            continue
        if rel.name == ".env":
            continue
        try:
            path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        files.append(path)
    return files


def test_repo_has_files_to_scan():
    names = {p.relative_to(ROOT).as_posix() for p in repo_text_files()}
    assert "src/jobengine/safety.py" in names
    assert "README.md" in names


def test_no_long_dashes():
    offenders = [
        p.relative_to(ROOT).as_posix()
        for p in repo_text_files()
        if any(ch in p.read_text(encoding="utf-8") for ch in LONG_DASHES)
    ]
    assert offenders == []


def test_no_secrets():
    offenders = []
    for p in repo_text_files():
        text = p.read_text(encoding="utf-8")
        for pattern in SECRET_PATTERNS:
            if pattern.search(text):
                offenders.append(f"{p.relative_to(ROOT).as_posix()}: {pattern.pattern}")
    assert offenders == []


def test_env_file_not_in_repo_and_example_exists():
    assert (ROOT / ".env.example").is_file()
    git = shutil.which("git")
    if git and (ROOT / ".git").exists():
        tracked = subprocess.run(
            [git, "ls-files", "--", ".env"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.strip()
        assert tracked == ""
    else:
        assert not (ROOT / ".env").exists()


def test_gmail_write_calls_only_in_safety_or_gmail_client():
    offenders = []
    for p in repo_text_files():
        rel = p.relative_to(ROOT).as_posix()
        if not rel.startswith("src/") or rel in GMAIL_WRITE_ALLOWED:
            continue
        text = p.read_text(encoding="utf-8")
        offenders.extend(f"{rel}: {call}" for call in GMAIL_WRITE_CALLS if call in text)
    assert offenders == []


HTTP_IMPORT = re.compile(r"^\s*(?:import|from)\s+(httpx|requests|urllib\.request)\b", re.M)
HTTP_IMPORT_ALLOWED = {
    "src/jobengine/http.py",
    "src/jobengine/telegram_bot.py",
    "src/jobengine/gmail_reader.py",
}
GMAIL_READER = "src/jobengine/gmail_reader.py"
GMAIL_FORBIDDEN = [".send(", "drafts(", "modify(", "trash(", "delete(", "batchModify"]
# A URL literal pointing at linkedin. Regex patterns in config/ are allowed; src/ has none.
LINKEDIN_URL = re.compile(r"https?://(?:[\w-]+\.)*linked" + r"in\.com", re.I)


def src_files():
    return [p for p in repo_text_files() if p.relative_to(ROOT).as_posix().startswith("src/")]


def test_http_libraries_only_imported_by_allowed_modules():
    offenders = []
    for p in src_files():
        rel = p.relative_to(ROOT).as_posix()
        if rel in HTTP_IMPORT_ALLOWED:
            continue
        for match in HTTP_IMPORT.finditer(p.read_text(encoding="utf-8")):
            offenders.append(f"{rel}: {match.group(1)}")
    assert offenders == []


def test_gmail_reader_is_read_only():
    path = ROOT / GMAIL_READER
    if not path.exists():
        return
    text = path.read_text(encoding="utf-8")
    assert [call for call in GMAIL_FORBIDDEN if call in text] == []


def test_no_request_to_linkedin_in_src():
    offenders = [
        p.relative_to(ROOT).as_posix()
        for p in src_files()
        if LINKEDIN_URL.search(p.read_text(encoding="utf-8"))
    ]
    assert offenders == []


ANTHROPIC_IMPORT = re.compile(r"^\s*(?:import|from)\s+anthropic\b", re.M)


def test_anthropic_imported_only_in_llm_module():
    offenders = [
        p.relative_to(ROOT).as_posix()
        for p in src_files()
        if ANTHROPIC_IMPORT.search(p.read_text(encoding="utf-8"))
        and p.relative_to(ROOT).as_posix() != "src/jobengine/llm.py"
    ]
    assert offenders == []


GOOGLE_CLIENT_IMPORT = re.compile(r"^\s*(?:import|from)\s+googleapiclient\b", re.M)
GOOGLE_CLIENT_ALLOWED = {
    "src/jobengine/gmail_reader.py",
    "src/jobengine/drive_client.py",
    "src/jobengine/gmail_client.py",
    "src/jobengine/gmail_auth.py",
    "src/jobengine/google_api.py",  # builds those clients with a time limit, calls nothing
}
# Module 06: drafts. Never remove, trash, edit a draft or create labels. The one send is a
# draft the bot wrote and checked (mail mode "send", mail/sender.py): _drafts().send, once.
GMAIL_CLIENT = "src/jobengine/gmail_client.py"
GMAIL_CLIENT_FORBIDDEN = ["messages().send", "delete(", "trash(", "batchDelete",
                          "drafts().update", "labels().create"]
DRAFT_SEND = "self._drafts()" + ".send("
SEND_DRAFT_CALL = ".send" + "_draft("
# alerts.py (25 Oct): the daily report and failure alerts, only ever to safety.redirect_to.
SEND_DRAFT_CALLERS = {"src/jobengine/gmail_client.py", "src/jobengine/mail/sender.py",
                      "src/jobengine/alerts.py"}
# The token helper only reads the profile of the account it authorised.
GMAIL_AUTH = "src/jobengine/gmail_auth.py"
GMAIL_AUTH_FORBIDDEN = [*GMAIL_CLIENT_FORBIDDEN, "drafts(", "modify("]
DRIVE_FORBIDDEN = [".delete(", "permissions(", "emptyTrash", ".update(", ".copy("]


def test_google_api_client_only_in_gmail_reader_and_drive_client():
    offenders = [
        p.relative_to(ROOT).as_posix()
        for p in src_files()
        if GOOGLE_CLIENT_IMPORT.search(p.read_text(encoding="utf-8"))
        and p.relative_to(ROOT).as_posix() not in GOOGLE_CLIENT_ALLOWED
    ]
    assert offenders == []


def test_gmail_client_never_sends_or_deletes():
    text = (ROOT / GMAIL_CLIENT).read_text(encoding="utf-8")
    assert [call for call in GMAIL_CLIENT_FORBIDDEN if call in text] == []
    # The only send: one checked draft, never a free-form message.
    assert text.count(".send(") == 1 and text.count(DRAFT_SEND) == 1
    auth = (ROOT / GMAIL_AUTH).read_text(encoding="utf-8")
    assert [call for call in GMAIL_AUTH_FORBIDDEN if call in auth] == []


def test_drive_client_never_deletes_or_shares():
    text = (ROOT / "src/jobengine/drive_client.py").read_text(encoding="utf-8")
    assert [call for call in DRIVE_FORBIDDEN if call in text] == []


def test_resume_fixtures_are_synthetic():
    folder = ROOT / "fixtures" / "resume"
    files = sorted(p for p in folder.rglob("*") if p.is_file())
    assert files
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert "@gmail.com" not in text, path.name
        assert "Alex Example" in text, path.name


# An f-string or format call that puts a name next to "@" would be a guessed email.
GUESSED_EMAIL = re.compile(
    r"""(f["'][^"'\n]*\{[^}]*(first|last|name)[^}]*\}[^"'\n]*@)"""
    r"""|(["'][^"'\n]*\{\}[^"'\n]*@[^"'\n]*["']\s*\.format\()""",
    re.I,
)


def test_contacts_never_build_emails_from_names():
    folder = ROOT / "src" / "jobengine" / "contacts"
    offenders = [p.relative_to(ROOT).as_posix() for p in folder.rglob("*.py")
                 if GUESSED_EMAIL.search(p.read_text(encoding="utf-8"))]
    assert offenders == []


def test_contact_fixtures_use_invented_addresses_only():
    email = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
    allowed = ("example.com", "example.org")
    paths = [*(ROOT / "fixtures" / "contacts").glob("*.json"),
             *(ROOT / "fixtures" / "mail").glob("*.json")]
    for path in paths:
        for domain in email.findall(path.read_text(encoding="utf-8")):
            ok = domain.endswith(allowed) or domain == "gmail.com"  # the personal-address case
            assert ok, f"{path.name}: {domain}"


def test_protected_notion_pages_are_only_linked_never_targeted():
    """Module 08: the V16 page, Build Spec and templates are edited by hand. Their IDs may
    appear in src/ only as a link (https://app.notion.com/p/...), never as a request target.
    NotionClient also refuses any write to them at runtime (check_page_write)."""
    import yaml

    base = (ROOT / "config" / "base.yaml").read_text(encoding="utf-8")
    pages = yaml.safe_load(base)["notion"]["pages"]
    ids = {pid.replace("-", "").lower() for pid in pages.values()}
    offenders = []
    for p in src_files():
        for line in p.read_text(encoding="utf-8").splitlines():
            flat = line.replace("-", "").lower()
            for pid in ids:
                if pid in flat and "app.notion.com/p/" not in line:
                    offenders.append(f"{p.relative_to(ROOT).as_posix()}: {line.strip()}")
    assert offenders == []


# ---------------------------------------------------------------- Module 09: container


def test_dockerignore_keeps_secrets_and_output_out_of_the_image():
    text = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    lines = {line.strip() for line in text.splitlines()}
    assert {".env", ".secrets", "out"} <= lines
    assert "!.env" not in lines and "!.secrets" not in lines


def test_dockerfile_bakes_in_no_secrets():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY .env" not in text and "COPY .secrets" not in text
    for line in text.splitlines():
        if line.strip().upper().startswith("ENV"):
            assert not re.search(r"TOKEN|KEY|SECRET", line, re.I), line
    assert "DRY_RUN" not in text  # it stays at its safe default (true)
    assert 'CMD ["python", "-m", "jobengine.web"]' in text


def test_deploy_workflow_uses_wif_and_never_turns_dry_run_off():
    import yaml

    text = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
    flow = yaml.safe_load(text)
    assert "credentials_json" not in text
    assert "DRY_RUN=false" not in text
    code = [line for line in text.splitlines() if not line.strip().startswith("#")]
    assert not any("DRY_RUN" in line for line in code)
    assert "--set-env-vars" not in text and "--update-env-vars" in text
    assert "workload_identity_provider: ${{ vars.GCP_WIF_PROVIDER }}" in text
    assert "secrets." not in text  # nothing sensitive is needed by the workflow
    # DEPLOY-01: "actions: read" lists the CI runs, to find the newest commit that passed.
    assert flow["permissions"] == {"contents": "read", "actions": "read", "id-token": "write"}
    # "on" is parsed as True by YAML 1.1.
    trigger = flow.get("on") or flow.get(True)
    assert trigger["workflow_run"]["workflows"] == ["CI"]
    condition = flow["jobs"]["deploy"]["if"]
    assert "vars.GCP_WIF_PROVIDER != ''" in condition and "'success'" in condition
    # P29 (F25-35): a skipped pull-request run must never replace a waiting push deploy.
    assert flow["concurrency"]["group"] == ("deploy-${{ github.event.workflow_run.event }}-"
                                            "${{ github.event.workflow_run.head_branch }}")
    assert flow["concurrency"]["cancel-in-progress"] is False
    # Every action is pinned to a full commit SHA.
    uses = re.findall(r"uses:\s*([^\s#]+)", text)
    assert uses and all(re.search(r"@[0-9a-f]{40}$", u) for u in uses), uses


def test_dev_service_gets_no_prod_only_secrets():
    text = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
    dev_line = next(line for line in text.splitlines()
                    if "SECRETS=" in line and "notion-token-dev" in line)
    for prod_only in ("gmail-main-token", "apollo-api-key", "hunter-api-key", "snov-client",
                      "notion-token-prod", "telegram-token-prod", "anthropic-key-prod",
                      "telegram-webhook-secret-prod"):
        assert prod_only not in dev_line, prod_only


def test_optional_secrets_are_mounted_only_when_they_exist():
    text = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
    assert 'gcloud secrets describe "$name"' in text
    lines = [line for line in text.splitlines() if "OPTIONAL=" in line]
    prod, dev = lines
    for key in ("JOOBLE_API_KEY=jooble-api-key", "GITHUB_TOKEN=github-token",
                "PROSPEO_API_KEY=prospeo-api-key", "TOMBA_API_KEY=tomba-api-key",
                "TOMBA_API_SECRET=tomba-api-secret", "LUSHA_API_KEY=lusha-api-key"):
        assert key in prod, key
    assert "JOOBLE_API_KEY=jooble-api-key" in dev
    for prod_only in ("prospeo", "tomba", "lusha"):
        assert prod_only not in dev, prod_only
    # Gemini on Vertex AI (3 Dec): without the key Cloud Run has no Gemini at all.
    assert "VERTEX_API_KEY=vertex-api-key" in prod and "VERTEX_API_KEY=vertex-api-key" in dev
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    for key in ("JOOBLE_API_KEY=", "GITHUB_TOKEN=", "LUSHA_API_KEY=", "PROSPEO_API_KEY="):
        assert key in example, key


def test_every_optional_secret_is_in_terraform_and_the_docs():
    """8 Dec: healthcheck-url was mounted by the prod deploy but missing from secrets.tf and
    docs/deploy.md, so a Terraform apply or a new setup would not keep its access (as
    gmail-mm-token before F27-06)."""
    deploy = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
    names = {pair.split("=", 1)[1] for line in deploy.splitlines() if "OPTIONAL=" in line
             for pair in line.split('"')[1].split()}
    secrets_tf = (ROOT / "infra" / "terraform" / "secrets.tf").read_text(encoding="utf-8")
    docs = (ROOT / "docs" / "deploy.md").read_text(encoding="utf-8")
    assert "healthcheck-url" in names and "deepseek-api-key" in names
    for name in sorted(names):
        assert f'"{name}"' in secrets_tf, name
        assert f"`{name}`" in docs, name


def test_only_the_checked_sender_sends_drafts():
    callers = {p.relative_to(ROOT).as_posix() for p in src_files()
               if SEND_DRAFT_CALL in p.read_text(encoding="utf-8")}
    assert callers <= SEND_DRAFT_CALLERS
    others = [p.relative_to(ROOT).as_posix() for p in src_files()
              if p.relative_to(ROOT).as_posix() != GMAIL_CLIENT
              and ".send(" in p.read_text(encoding="utf-8")
              and "gmail" in p.read_text(encoding="utf-8").casefold()]
    assert [p for p in others if p not in SEND_DRAFT_CALLERS] == []


def test_owner_mails_only_go_to_you():
    text = (ROOT / "src/jobengine/alerts.py").read_text(encoding="utf-8")
    assert 'message["To"] = to' in text and "owner_mail_target(s)" in text
    assert text.count('message["To"]') == 1 and 'message["Cc"]' not in text


PLAYWRIGHT_IMPORT = re.compile(r"^\s*(?:import|from)\s+(playwright|selenium)\b", re.M)
FORM_BOT = "src/jobengine/apply/form_bot.py"
# What would press a button, press a key or send the form (Autopilot H8 dry run, 25 Oct).
FORM_BOT_FORBIDDEN = re.compile(r"\.click\(|\.dblclick\(|\.tap\(|\.press\(|\.submit\(|"
                                r"requestSubmit|dispatch_event|\.keyboard\b|\.mouse\b|"
                                r"\.type\(", re.I)


# Careers pages built by JavaScript are read in the browser (30 Oct): reading only.
PAGE_READER = "src/jobengine/sweep/render.py"


def test_only_the_form_bot_drives_a_browser():
    offenders = [p.relative_to(ROOT).as_posix() for p in src_files()
                 if PLAYWRIGHT_IMPORT.search(p.read_text(encoding="utf-8"))
                 and p.relative_to(ROOT).as_posix() not in (FORM_BOT, PAGE_READER)]
    assert offenders == []


def test_the_page_reader_only_reads():
    # self._threads[n].submit( and thread.submit( hand a page to a browser thread (17 Nov,
    # FEAT-01: one thread per browser); they are not a form submit.
    text = (ROOT / PAGE_READER).read_text(encoding="utf-8")
    text = text.replace("self._threads[n].submit(", "").replace("thread.submit(", "")
    assert FORM_BOT_FORBIDDEN.findall(text) == []
    assert re.findall(r"\.(?:fill|check|select_option|set_input_files)\(", text) == []
    assert 'page.route("**/*", form_bot._guard(self.s, refused))' in text  # no Sending
    assert "assert_page_fetch_allowed(url" in text
    # FETCH-18 step 1.4 (the user's yes, 23 Dec): the one exception, SEARCH_JS, types only the
    # role into a careers page's one visible job search box and sends Enter; never on a page
    # with a password box or a captcha, never with two or more search boxes.
    start = text.index('SEARCH_JS = r"""')
    search = text[start:text.index('"""', start + len('SEARCH_JS = r"""')) + 3]
    assert "setter.call(box, role);" in search and search.count("setter.call(") == 1
    assert "input[type=password]" in search and "captcha" in search
    assert "if (boxes.length !== 1)" in search
    assert "page.evaluate(SEARCH_JS, role)" in text


def test_the_form_bot_never_presses_a_button_or_submits():
    text = (ROOT / FORM_BOT).read_text(encoding="utf-8")
    # 16 Nov, real forms: a custom dropdown is answered by choosing one of its own options
    # (like ticking a radio button). CHOOSE_JS is the one place that clicks, and only an
    # element with role="option"; no button, no key, no submit.
    start = text.index('CHOOSE_JS = r"""')
    end = text.index('"""', start + len('CHOOSE_JS = r"""')) + 3
    choose, rest = text[start:end], text[:start] + text[end:]
    # APPLY-06 (16 Dec, your OK): the second exception, STEP_JS, presses the one Next button of
    # a form on several pages, never a button that says submit (or apply, send, finish,
    # confirm), and nothing when such a button is on the page.
    start = rest.index('STEP_JS = r"""')
    end = rest.index('"""', start + len('STEP_JS = r"""')) + 3
    step, rest = rest[start:end], rest[:start] + rest[end:]
    # APPLY-15 (your decision, 21 Dec 19:55 IST): the third exception, OPEN_JS, on justjoin.it
    # only: "Decline all" on the cookie banner and the job page's own "Apply" button (outside
    # any form or dialog), which opens JustJoin IT's form dialog. Nothing else.
    # APPLY-06 (your rule APPLY-16, 21 Dec): the fourth, ACCEPT_JS, presses the one Accept or
    # I agree button of a notice page with no field to type in (Egnyte), on a residence step.
    start = rest.index('ACCEPT_JS = r"""')
    end = rest.index('"""', start + len('ACCEPT_JS = r"""')) + 3
    accept, rest = rest[start:end], rest[:start] + rest[end:]
    assert re.findall(r"\.click\(", accept) == [".click("]
    assert "if (typed.length) { return ''; }" in accept
    assert "if (hits.length !== 1) { return ''; }" in accept
    assert "/^(i accept|accept|i agree|agree|accept and continue)$/i" in accept
    assert not re.search(r"requestSubmit|\.submit\(|Enter|keydown|dispatchEvent", accept)
    # APPLY-23 A (29 Dec): the fifth, COOKIE_JS, presses the Decline or Reject button of a window
    # that speaks of cookies and holds no box to type in. No Accept button is ever pressed.
    start = rest.index('COOKIE_JS = r"""')
    end = rest.index('"""', start + len('COOKIE_JS = r"""')) + 3
    cookie, rest = rest[start:end], rest[:start] + rest[end:]
    assert re.findall(r"\.click\(", cookie) == [".click("]
    assert "const hits = near.filter(b => DECLINE.test(words(b)));" in cookie
    assert "if (hits.length) { hits[0].click(); return 'declined'; }" in cookie
    pressed = cookie.split("const DECLINE", 1)[1].split(";", 1)[0]
    assert not re.search(r"accept|allow|agree|ok\b|akcept|settings|save", pressed)
    assert not re.search(r"requestSubmit|\.submit\(|Enter|keydown|dispatchEvent", cookie)
    # APPLY-21 (your yes, 29 Dec): the sixth, POPUP_JS, presses the one button with exactly an
    # Apply phrase that opens a hidden application form of the same page: outside every form and
    # dialog, no link, once.
    start = rest.index('POPUP_JS = r"""')
    end = rest.index('"""', start + len('POPUP_JS = r"""')) + 3
    popup, rest = rest[start:end], rest[:start] + rest[end:]
    assert re.findall(r"\.click\(", popup) == [".click("]
    assert "if (forms.length !== 1) { return ''; }" in popup
    assert "!b.form && !b.closest('form, [role=dialog], dialog')" in popup
    assert "!b.closest('a[href]')" in popup and "if (known) { return ''; }" in popup
    assert "const APPLY = /^(apply|" in popup
    assert not re.search(r"requestSubmit|\.submit\(|Enter|keydown|dispatchEvent", popup)
    # APPLY-20 part C (your yes, 29 Dec): the seventh, one real mouse click on JustJoin IT's switch
    # "Attach a message for the employer", which SWITCH_JS marked. SWITCH_JS itself presses nothing.
    start = rest.index("def _press_switch(")
    end = rest.index("\ndef ", start)
    switch, rest = rest[start:end], rest[:start] + rest[end:]
    assert FORM_BOT_FORBIDDEN.findall(switch) == [".click("]
    assert 'page.locator("[data-je-switch]").first.click(' in switch
    assert switch.index("if not page.evaluate(SWITCH_JS)") < switch.index(".click(")
    start = rest.index('SWITCH_JS = r"""')
    mark = rest[start:rest.index('"""', start + len('SWITCH_JS = r"""'))]
    assert "/(^|\\.)justjoin\\.it$/.test(location.hostname)" in mark
    assert mark.count("/^attach a message( for the employer)?$/i") == 2
    assert "target.type === 'submit' || target.closest('a[href]')" in mark
    # APPLY-31 (31 Dec, your rule APPLY-16: a mandatory consent is ticked): the eighth, one real
    # click on the drawn box of a hidden checkbox or radio button (Recruitee), as the last try to
    # tick it. DRAWN_BOX_JS marks it and presses nothing; never a link, a button or a label.
    start = rest.index("def _press_drawn_box(")
    end = rest.index("\ndef ", start)
    drawn, rest = rest[start:end], rest[:start] + rest[end:]
    assert FORM_BOT_FORBIDDEN.findall(drawn) == [".click("]
    assert "drawn.first.click(" in drawn and "@data-je-box" in drawn
    assert drawn.index("if not found:") < drawn.index(".click(")
    assert rest.count("_press_drawn_box(") == 1  # only _tick uses it
    finder = rest[rest.index('DRAWN_BOX_JS = r"""'):rest.index("def _tick(")]
    assert "!/^(checkbox|radio)$/.test(el.type)" in finder and "aria-labelledby" in finder
    assert "const OTHER = 'a, button, input, select, textarea, label," in finder
    assert finder.count(".closest(OTHER)") == 2 and "!e.querySelector(OTHER)" in finder
    assert rest.count("force=True") == 1  # never on a link or a button that lies there
    assert "box.evaluate(FREE_SPOT_JS) and box.check(force=True" in rest
    start = rest.index('OPEN_JS = r"""')
    end = rest.index('"""', start + len('OPEN_JS = r"""')) + 3
    opener, rest = rest[start:end], rest[:start] + rest[end:]
    assert FORM_BOT_FORBIDDEN.findall(rest) == []
    # APPLY-15 retest (21 Dec): and inside the opened dialog, "Attach a message for the
    # employer", which only shows the message box.
    # APPLY-15 fourth retest (22 Dec): when the label press left the switch off, its own
    # input (the label's control) is pressed once; never one that is on.
    assert re.findall(r"\.click\(", opener) == [".click(", ".click(", ".click(", ".click("]
    assert "knob.click();" in opener and "switched === 1 && knob && knob !== message" in opener
    assert "if (on) {" in opener
    assert "if (decline) { decline.click(); done.push('cookies declined'); }" in opener
    assert "apply.click();" in opener and "if (pressed) {" in opener  # the page's Apply once
    assert "message.click();" in opener and "b.type !== 'submit'" in opener
    # APPLY-15 third retest (21 Dec 22:32 IST): the message switch is a label around a hidden
    # input; it is pressed only while it is off, and only with exactly these words.
    assert "/^attach a message( for the employer)?$/i" in opener
    assert "if (!message) {" in opener
    assert "/(^|\\.)justjoin\\.it$/.test(location.hostname)" in opener
    assert "!b.form && !b.closest('form, [role=dialog], dialog')" in opener
    assert not re.search(r"requestSubmit|\.submit\(|Enter|keydown|dispatchEvent|checkbox",
                         opener)
    # APPLY-07 third retest (21 Dec, Workable): the dropdown box itself is clicked to open its
    # list, only when it is an input with role combobox; then one of its options is clicked.
    assert re.findall(r"\.click\(", choose) == [".click(", ".click("]
    assert "opts[i].click()" in choose and "role') === 'option'" in choose
    assert ("if (el.tagName === 'INPUT' && el.getAttribute('role') === 'combobox') "
            "{ el.click(); }") in choose
    assert not re.search(r"button|submit|Enter|\.press|keydown|dispatchEvent\(new MouseEvent",
                         choose, re.I)
    assert re.findall(r"\.click\(", step) == [".click("]
    assert "if (press) { next[0].click(); }" in step
    assert "!SUBMIT.test(words(b))" in step and "if (submit ||" in step
    for word in ("submit", "apply", "send", "finish", "confirm"):
        assert word in step.split("const SUBMIT", 1)[1].split(";", 1)[0]
    assert not re.search(r"requestSubmit|\.submit\(|Enter|keydown|dispatchEvent", step)
    assert 'context.route("**/*", _guard(' in text  # every request goes through the guard
    assert ".on = True" not in text  # only form_submit opens Sending


FORM_SUBMIT = "src/jobengine/apply/form_submit.py"
FORM_LOOK = "src/jobengine/apply/form_look.py"


def test_the_ai_look_presses_one_checked_control_and_never_submit():
    """APPLY-26 (your request, 29 Dec: choose, tick, open a list, decline cookies): one function
    presses, after CHECK_JS let the control through; no key, no submit, no Sending."""
    text = (ROOT / FORM_LOOK).read_text(encoding="utf-8")
    start = text.index("def _press(")
    press = text[start:text.index("\ndef ", start + 5)]
    rest = text.replace(press, "")
    assert FORM_BOT_FORBIDDEN.findall(rest) == []
    assert re.findall(r"\.click\(", press) == [".click(", ".click("]  # the one or the other
    assert press.index("evaluate(CHECK_JS") < press.index("return False") < press.index(
        ".click(")
    assert "requestSubmit" not in text and "Sending" not in text and "sending" not in text
    assert "playwright" not in text
    check = text[text.index('CHECK_JS = r"""'):text.index("# Whether the form holds")]
    for word in ("submit", "apply", "send", "next", "sign", "account", "accept", "upload"):
        assert word in check.split("const NEVER", 1)[1].split(";", 1)[0]
    assert "if (el.closest('a[href]')) { return 'a link'; }" in check
    assert "el.type === 'submit' && el.form" in check


def test_only_form_submit_presses_one_button_after_its_checks():
    """Auto-submit (27 Oct, your OK): one press, the form's Submit, after `blockers` and the
    single-button check, with Sending opened right before it. No key presses or JS submit."""
    for path in src_files():
        rel = path.relative_to(ROOT).as_posix()
        # autofill.py: the bookmark's JavaScript, which you run in your own browser.
        # form_look.py: its own test below (APPLY-26).
        if rel in (FORM_BOT, FORM_SUBMIT, FORM_LOOK, "src/jobengine/apply/autofill.py"):
            continue
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"\.click\(|requestSubmit|Sending\(\)", text), rel
    text = (ROOT / FORM_SUBMIT).read_text(encoding="utf-8")
    presses = FORM_BOT_FORBIDDEN.findall(text)
    assert presses == [".click("], presses
    assert text.count("sending.on = True") == 1
    body = text[text.index("def finish("):]
    assert body.index("blockers(") < body.index("_submit_button(") < body.index(
        "sending.on = True") < body.index(".click(")
