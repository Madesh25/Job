# Screening (Module 03)

Screening reads every Job Opportunities row whose `Screen verdict` is `Unscreened`, asks the
LLM what the job description actually says, and decides: `Skip` (with a reason), `Apply high`,
`Apply normal`, `Apply low` or `Needs review`. You then go through the results in Telegram
with `/pending`, one job at a time.

## Running it

```bash
# Fixture rows, fake LLM answers and a fake IND register. No network, nothing real written.
python -m jobengine.screen --fake --today 2026-10-01

# Real run: screens every Unscreened row in Job Opportunities for this env
python -m jobengine.screen

# Show the verdicts without writing anything (safe on real data)
python -m jobengine.screen --no-write

# Screen one row again: page ID, URL or posting ID (for example linkedin:4012345678)
python -m jobengine.screen --row https://jobs.example.com/123
```

## Daily limit

At most `screening.daily_limit` jobs (50 since 20 Oct, 30 before; in `config/base.yaml`) go to the LLM per day,
counting every run that day together (CLI, `/fetch`, `/screen`, the daily job). The newest
postings go first; the rest stay `Unscreened` and are picked up by the next day's runs.

- The count is in Bot State, key `screen.day` (`{"date": ..., "count": ...}`).
- Rows without a description never reach the LLM and do not count.
- `--no-write` runs are capped too but do not use up the day.
- `--row` / `/screen <url>` / `/jd` always run (your explicit ask) and count toward the day.
- `--limit N` caps one CLI run at N instead of what is left of today.

When the limit is reached the summary says so:
`daily limit 30 reached (30 screened today): 99 Unscreened rows wait for the next run.`

**`/screen` takes today's jobs (6 Nov).** A bare `/screen` screens only the Unscreened jobs a
`/fetch` found today (their Swept date is today). `/screen week` takes the jobs found in the
last 7 days, `/screen all` (or `/screen whole`) every job waiting. The summary says how many
older jobs it left out and which form takes them. `/autopilot`, the afternoon check,
`/screen batch` and the CLI always take every waiting job.

**`/screen` asks first (23 Oct, Phase 9 P9-19).** When more jobs wait than today's limit
leaves, `/screen` screens nothing yet and shows how many wait (of the jobs its form takes), the limit, and the cost over
it (about $0.003 a job on Haiku), with buttons:

- **Today's N**: what is left of today's limit (the best N first), the rest wait for tomorrow;
- **M (over the limit)**: today's room plus one more day's limit;
- **All N**: every waiting job now.

A button runs that many with the usual progress message and counts toward the day; the
summary then says "this run's limit of M reached" when jobs are still left. When the limit
covers every waiting job, `/screen` runs at once as before. `/autopilot` and the afternoon
check never ask (they keep to the daily limit).

On your laptop use `APP_ENV=local` (the default): only `local` reads `.env`, and it still
writes to the DEV Sandbox. On Windows cmd: `set APP_ENV=local`. A real run needs
`NOTION_TOKEN` and `ANTHROPIC_API_KEY` in `.env`, and the `job-engine-dev` integration
connected to every reference database (a 404 "Could not find database" means one is not).
`DRY_RUN` does not block LLM calls. Outside prod the model is always `claude-haiku-4-5`.

Fake output:

```
Screening done: 14 screened (5 high, 1 normal, 2 low, 1 needs review, 5 skipped), 1 waiting for JD.
- Apply high: Tulip Data B.V., Cloud Engineer (Utrecht) | ... | visa: On IND register, Sponsorship stated
- Apply high: Vistula Cloud, DevOps Engineer (Kraków) | 3 strong, 1 transferable, 0 gaps
...
- Skip (Tech mismatch): Odra Systems S.A., Platform Engineer (Poznań) | ...
```

In Telegram (23 Nov, your ask: short and easy to read) /screen answers with the verdict
counts that are not zero, the jobs waiting for /jd, the AI cost, how many wait in /pending
and how many older jobs were not taken ("/screen week"). The full text above, with tokens
and the model, is the page of the /screen row in Run Log.

## Free checks before the AI

Before a job goes to the LLM it is checked for free, with the same rules the sweep uses
(docs/sweep.md, "Only jobs you can take"):

- a Lead, Principal, Staff, Head of, VP or Vice President title;
- the years, the higher of `Years required` and the years in the description text, over
  `screening.max_years_required` (4); with no years stated, a Senior title or a description
  that calls the role senior;
- a language other than English required, in the description or the title, or a posting
  written in Polish or Dutch, even when it also asks for English (`Polish required` / `Dutch
  required`; other languages are `Other`, with the language in the note);
- a job in Poland with a B2B contract only (`B2B only`);
- no visa sponsorship or relocation stated, or the right to work required (`No
  sponsorship`, note `No visa sponsorship`). The Skip reason options are not changed from
  code: the `No sponsorship` option is added to the column by hand (done in DEV; prod in
  go-live step B3).

Such a job is skipped at once (`Skip`, reason `Seniority`, `Experience >5 yrs` above 5
years, or the language or contract reason) with the note `(no AI used)`; it does not count
toward the daily 30. When the description asks for more years than the `Years required`
cell says, the cell is raised (`2 years` becomes `5 years`). The same limit applies after
the LLM reads the years.

## Several jobs at once

After the first job goes through the LLM, screening sends `screening.workers` (4) jobs at the
same time, never more than what is left of the daily limit. The first job goes alone, so a
refused API key still stops the run after one call. Results and the daily count are the same
as one at a time; only the wait is shorter. `screening.workers: 1` screens one at a time.

## Keeping the AI cheap

- The free checks above skip many jobs before any AI call; the reply says how many
  (`N skipped without the AI`).
- The AI reads the description without legal boilerplate (`src/jobengine/jdtrim.py`):
  privacy and data-processing notices (GDPR, the Polish RODO clause) and equal-opportunity
  statements, when they are a paragraph of 120 characters or more, and repeated lines. A
  short line such as "Knowledge of GDPR" is a requirement and stays. Quotes are still checked
  against the full description, and the Notion page keeps the full text.
- The reply ends with `AI used: N calls, X tokens in, Y out, about $Z` for that run, priced
  from `PRICES_PER_MTOK` in `src/jobengine/llm.py` (cache reads at a tenth of the input
  price). Web searches (`/update`) are billed on top and are not in that figure.
- Resumes use Haiku too (Config `model.tailor` = `claude-haiku-4-5`; local and dev always
  use Haiku). Each AI job can use its own model, Gemini included: see docs/ai-models.md.
  When `model.score` is a Gemini model, `/screen batch` and /autopilot screen at once
  instead of sending a batch (the batch exists only on Claude).

## Half-price batch

`/screen batch` (CLI: `python -m jobengine.screen --batch`) runs the free checks now (skips
are written at once) and sends the other Unscreened jobs, up to what is left of today's
limit, to Anthropic's Message Batches API in one batch. Batch calls cost half the normal
price. Anthropic answers most batches within an hour, at most within 24 hours. The batch ID
and its rows are kept in Bot State (`screen.batch`), and the daily count goes up when the
batch is sent.

`/screen collect` (CLI: `--collect`) checks the batch. While it is still working, the reply
says how many answers are ready. Once it has ended, each answer goes through the same quote
check, gates, tier and Notion writes as a normal screening, and the reply ends with the half
price `AI used` line. A row whose answer failed stays Unscreened for the next `/screen`.

Only one batch waits at a time. Plain `/screen` leaves the rows of a waiting batch alone and
says how many wait, so no job is paid for twice. A good habit: `/screen batch` in the
evening, `/screen collect` in the morning.

## When the API key is refused

If Anthropic answers HTTP 401 or 403 (a wrong or revoked `ANTHROPIC_API_KEY`, or an account
without credit), screening stops after the first job with `Screening stopped: Anthropic
refused ANTHROPIC_API_KEY (HTTP 401) ...` instead of trying every job. Nothing is written and
the daily count does not change. The key is read only when the bot starts: put the new key in
`.env`, stop the bot and start it again (on Cloud Run: add a secret version and redeploy),
then run `/screen`.

## The flow

1. Load Config, the reference data (Skills Inventory, Term Map, Target Companies, all read
   only) and the rows with `Screen verdict` = `Unscreened`.
2. Read the description from the page body: the newest block that starts with
   `Description source:`, up to the next one or a `Screening (` section.
   - `full`: at least 600 characters (`screening.full_min_chars`) and not `(snippet only)`
   - `snippet`: marked `(snippet only)` or shorter
   - `none`: no description. The row stays `Unscreened` and counts as "waiting for JD".
     LinkedIn is never fetched, so LinkedIn rows wait here until you paste the JD with `/jd`,
     unless the sweep found the same job on another site (see "LinkedIn descriptions from other
     sites" in [sweep.md](sweep.md)).
     LOG-03 (24 Nov: 4, 11, 15, 51 and 266 in different messages): only a job with Status New
     waits (the jobs set Expired as too old, Declined and the rest no longer count), and each
     message names the jobs it counts: `/screen` "N waiting for JD (found today)" (or "found
     this week", "all days"), `/pending` and `/report` "N ... all days (M of the last 3 days:
     /jd)", `/jd` the last 3 days and "N older one(s)", the start message "of the last 3 days".
3. One LLM call (stage `score`) extracts the facts, then the quote check, the gates, the
   tier and the visa checks run, and the results are written.

## The quote rule (nothing is invented)

Every value the LLM returns must carry a verbatim quote from the description. The quote is
compared whitespace- and case-insensitively. A value whose quote is not in the text is
dropped and treated as "not stated", and the run logs which fields were dropped. Salary,
sponsorship and dates are only taken when the text states them. `specific_details` (for
Module 06 mails) must have at least 60% of their content words in the description, at most
8 words each, at most 3. The LLM only ever gets the job title, company, country and
description: never contacts, emails or phone numbers.

## Gates (first hit wins, verdict `Skip`)

| # | Gate | Fires when | Skip reason |
|---|---|---|---|
| 1 | Seniority / years | `lead`, `principal`, `head of`, `staff`, `vp` in the title; more years required than the limit; lead or principal in the text only when no years are stated ("3+ years" and "lead technical projects" passes) | `Seniority` / `Experience >5 yrs` |
| 2 | Language | Polish or Dutch is mandatory ("a plus" or "preferred" never skips) | `Polish required` / `Dutch required` |
| 3 | B2B only | Poland and B2B is the only contract stated | `B2B only` |
| 4 | Tech mismatch | a mandatory tool has no term backed by a Production or Hands-on skill or an Active Term Map row (`Learning` skills and `(none)` rows do not back). Terms match without extra words (`MS Azure` is Azure, `Linux OS` is Linux, `Apache Kafka` is Kafka), each part of a slash term counts (`Unix/Linux` is backed by Linux) and by other names (`Amazon Web Services` is AWS, `K8s` is Kubernetes). General phrases with no tool name (`build tooling`, `artifact repositories`, `CI/CD pipelines`) never fail it. **Off by default since 1 Oct** (`screening.tech_mismatch_skips: false`): the unbacked tools go to `Gaps`, each counts as one gap in the tier (so 2 missing tools give at best Apply low), and you decide in /pending | `Tech mismatch` only when switched on; unbacked terms in `Gaps` |
| 5 | Already applied | another row with the same Dedupe key, or the same company and role, is Applied or later | `Already applied` |
| 6 | Expired | Expires is before today | `Expired` |
| 8 | Remote (23 Oct) | `sweep.remote_jobs: false` (office or hybrid only) and the row's City is `Remote`, or the description says fully remote with no hybrid or office wording (sweep/fit.py) | `Other` ("remote job, you want office or hybrid" / "Fully remote" in the notes) |

Exactly 5 years passes and only ranks lower.

## Tier

Every requirement gets a strength: `Strong` (Production skill or Active Term Map row),
`Transferable` (Hands-on skill) or `Gap`. `gap_count` counts the gaps in mandatory non-tool
requirements (1 each) and nice-to-haves (half each since 20 Nov: Motorola's three "could
have" items alone made a strong fit Needs review).

A requirement that names only a kind of skill ("Scripting language", "Continuous
integration/Continuous delivery", "Infrastructure as Code", "Monitoring", "Containers",
"Version control") is backed by your best Production or Hands-on skill of that Skills
Inventory Category (Scripting, CI/CD, IaC, Monitoring, Containers, Version control) when no
skill matches by name (20 Nov audit: Motorola's NoFluffJobs tags were gaps although you have
Bash, Python and GitLab CI). Postings' misspellings ("Continous") count as the word. A kind
with no clear skill (virtualization) stays a gap. The extraction also lists the examples a
posting gives ("scripting languages (e.g. Bash, Python)") as the requirement's terms.

- Employer size (Config `employer.size_rules`): `large` for Target Companies Tier 1, 2, 3, 4
  or 6, or `On IND register`; `weak` for a company outside Target Companies without stated
  sponsorship, `Agency posting (IE)` or `Not on IND register`; otherwise `normal`.
- Permanent contract: Poland `UoP` or both; Netherlands and Ireland `permanent` stated, or not
  stated as `contract`.
- Base: 0 gaps, large employer and permanent contract: `Apply high`. At most 1 gap:
  `Apply normal`. Up to 2: `Apply low`. More: `Needs review`.
- Then: stated sponsorship moves up one tier and adds the Visa flag `Sponsorship stated`; a
  weak employer is capped at `Apply low`; a job that cannot sponsor (sponsorship stated no,
  `Not on IND register`, `Agency posting (IE)`) becomes at most `Apply low` and goes to the
  bottom of `/pending`. A `Needs review` row is never promoted by this rule.
- A snippet that survives the gates is `Needs review` ("snippet only, paste the full JD
  with /jd").
- A full description that names fewer than 2 skills or requirements is `Needs review` too
  ("no requirements found in the description, read it yourself"; 20 Nov audit: Rabobank's
  Google copy was `Apply high` and four Netflix team introductions `Apply low` with nothing
  found, because no requirements meant no gaps). "Docker, Kubernetes and Azure" counts 3.

`/pending` order: tier, then rows that cannot sponsor last, then points: years 2 to 4 +3,
unknown +1, exactly 5 -2; sponsorship stated +3; Target Companies tier 1 to 4 or 6 +2; ghost
risk High -5, Medium -2; posted today or in the 2 days before +3 (freshest first, 28 Oct: the first applicants get the most
replies; the /pending card marks these jobs 🆕), posted 3 to 7 days ago +1.

## Country rules

- Netherlands: Target Companies `IND sponsor` `Verified` gives `On IND register`, `Not listed`
  gives `Not on IND register`. Other companies are looked up in the IND public register
  (Config `ind_register.url`), downloaded once per run through `http.py` (`ind.nl` is on the
  allowlist). Names are compared without `B.V.`, `N.V.`, `Holding`, `Nederland` and
  `Netherlands`, with rapidfuzz token-set ratio 90 or more. A second check (token-sort ratio
  75 or more) stops a short name matching a longer one only because its words are a subset
  ("Tulip" is not "Tulip Data"). If the page cannot be downloaded or parsed there is no flag
  and the summary says "IND register unavailable".
- Ireland: companies that received Irish employment permits last year (the DETE "Permits
  issued to companies" list, `ie_permits.py`, Config `ie_permits.url`) rank higher in
  /pending and their card says "Irish permits: N issued to <name> (DETE list)". gov.ie
  answers the bot with HTTP 403 (Phase 9 P9-20, seen 26 Oct), so the copy you save yourself
  is read instead: download the yearly file in your browser and save it as
  `out/ie_permits.xlsx` (or `.xls`, `.pdf`, `.csv`). `/health` says where the list came from,
  or what to do when it could not be read. Since LOG-16 (24 Nov) a saved copy is read first and
  gov.ie is not asked at all (no daily 403 row in the Error Log); a copy more than 30 days old
  is said once a month ("Irish permits list: out/ie_permits.xlsx is 45 days old; download ...").
- Agency posts (all countries since 30 Sep): the text says it is posted for a client, the
  company starts with a known agency name (`screen/visa.py` KNOWN_AGENCIES, plus Config
  `agency_names` and `ireland.agency_names`, comma-separated), or its name says recruitment,
  staffing, personnel, headhunting, executive search, talent solutions or human capital.
  Ireland: `Agency posting (IE)` (an agency cannot hold a Critical Skills permit for you, so
  the job is capped as below). Other countries: `Agency posting`, the job is kept as it is.
  `/fetch` already marks a new job whose company name is an agency's, and screening marks
  it even when a skip rule fires (1 Oct: Verks Recruitment and VERITA HR were skipped
  unmarked). Either way the outreach planner and `/fetchcontacts` send no cold mails and spend no
  credits on it (apply through the agency); `/contacts <job>` still works if you want.
- Salary: `Salary below visa minimum` when the text states a salary with a clear period (per year or
  per month) that starts below the visa minimum: Config `visa.salary_threshold.<country>`, else the
  minimum of `config/base.yaml` (`apply_pack.countries.<country>.visa_min`; SCREEN-22, 31 Dec: there
  was no Config row, so the flag never came). The card says whether the start, the middle or also the
  top is below it. A top below it is `Needs review`, never an Apply. Poland has no minimum. Ireland
  also gets `IE lower band - degree risk` when Config has `visa.ie_lower_band_max`. Hourly or daily
  pay, another currency, or text without a period is ignored.
- Residents and graduates (SCREEN-22, Rabobank): "You currently live in the Netherlands" is a Skip
  (`No sponsorship`), unless the posting helps you to come. "Recently graduated" or "no more than 2
  years of work experience" is a Skip (`Other`, "For recent graduates" in the note). A title with Early
  Career, Graduate or Trainee is at most `Needs review`. The jobs that waited in /pending are read once
  more with these rules, without AI.

## What gets written

`Screen verdict`, `Skip reason` (Skip only), `Status` = `Screened` (only from `New`),
`Language required`, `Contract type` (Poland; others `Unknown`), `Sponsorship`, `Work mode`
and `Expires` (only if stated), `Salary` and `Years required` (only if empty, as `3+ years`, or raised when the description
asks for more),
`Visa flags`
(merged, never removed), `Tech stack`, `Gaps`, and a body section:

A list under "Języki" or "Languages" (SCREEN-21) counts too: a language without a level is asked for
(`Language required` = Polish) and makes the job Needs review, with a line on the card; with B2 or
more the job is skipped.

```
Screening (V16, 2026-10-01)
Strong | Kubernetes in production | Kubernetes
Transferable | Prometheus | Prometheus
Gap | CS degree | none
Specific details: moving our workloads to EKS ; running GitOps with Argo CD
Verdict: Apply high
```

A re-screen (`/screen <ref>` or `--row`) appends a new section and never deletes blocks. It
sets `Status` to `Screened` only if it is `New` or `Screened`, so a row never moves backwards.

## Telegram

- **Apply high alert:** after `/screen` (and `/screen collect`), each new Apply high job
  comes as its own card, starting with `Apply high: apply today while the posting is fresh.`,
  with **Approve** and **Skip**, so you can apply the same day. At most 5 cards at once; the
  rest are in `/pending`. Jobs you already approved or skipped get no card. `/autopilot`
  approves them itself, so it sends no alert.
- **Buttons are answered at once** (LOG-05, 24 Nov: an Approve tapped while another job ran
  waited its turn and was answered too late: "query is too old"). A tap gets its short note
  ("Checking the job link, then building your resume...") the moment it arrives, on the PC
  (long polling) and on Cloud Run (the webhook), before it waits behind a running job; the
  note adds "(after the running /fetch)" when one runs. The work itself still comes in turn.
- Typing `/` shows the command menu. The bot registers it with Telegram (`setMyCommands`)
  each time it starts, and `python -m jobengine.deploy.set_webhook` does the same for
  Cloud Run.
- Sub-options in the menu (23 Nov, FEAT-02): Telegram suggests only command names, never the
  words after a space, so each fixed sub-option is its own entry right after its command:
  `/screen_week`, `/screen_all`, `/screen_batch`, `/screen_collect`, `/pending_poland`,
  `/pending_netherlands`, `/pending_ireland`, `/fetchreport_sources`, `/answers_start`,
  `/autoapply_status`, `/autopilot_when`, `/spotcheck_notes`, `/update_new`,
  `/gmailtoken_m02`, `/gmailtoken_mm` (`telegram_bot.SHORTCUTS`). Type `/screen` and pick one;
  the bot reads `/screen_week` exactly as `/screen week`. Sub-options with your own text (a job
  link, a word, `/pause 5d`) are typed as before; `/mailmode send` is left out on purpose.
- Every command and button shows "typing..." until the reply is ready (sent again every 4
  seconds, since Telegram clears it after about 5).
- `/screen` without a job keeps one progress message updated ("Screening: 10 of 24 jobs
  checked"), like `/fetch`.
- A button tap is answered at once with a short note ("Skipping...", "Approving, building
  your resume...") and "typing...", then the reply follows. Skip reuses the review list it
  already read, so it needs 2 Notion requests instead of 4.
- `/fetch` runs the sweep, then screening, and ends with `N ready to review: /pending`.
- `/pending` shows one card at a time, best first, with `Approve`, `Skip` and `Next`.
- Short card (S11, 23 Nov, your ask): the verdict, company and role, `📍` city and country
  (🆕 when fresh), `Gaps:` with the top 3 (and "N more"), one `Why:` line from the
  screening table, no AI (what you match strongly, how many are transferable, "sponsorship
  stated", the Irish permits issued to the company), and the link. A job with only a
  snippet of its description says so in the Why line. `More` shows the full card as
  before (board, posted date, ghost risk, contract, sponsorship and visa, match counts,
  skill match, missing keywords, their words, the Irish permits line) with `Approve`,
  `Skip` and `Next`. The Apply high cards after screening are short too (Approve, Skip,
  More). Notion Config `pending.card` = `full` brings back the full card everywhere.
- Which days (8 Nov, #284; 12 Nov, your rule): Telegram's bare `/pending` shows the jobs
  **found today** (First seen = today, the same list as the Today group of the Notion "By
  day" view; the Swept date, then the Posted date, only when First seen is empty). The Swept
  date moves to today whenever a /fetch sees a job again, so it is not used first (12 Nov:
  Poland showed 36 "today" against 6 in Notion). The buttons `Last 3 days` (first seen in the
  last 3 days, `/pending week`) and `Everything` (`/pending all`) show more. From 10 to 12 Nov
  Today meant posted today.
- Country first, then the day (12 Nov): the bare `/pending` shows the country buttons in
  short, with that day's count: `PL 5`, `NL 5`, `IE 0`, `EU` (remote jobs open
  across Europe); a country with only older jobs is there too. Tap one: that country's
  jobs found today, one card at a time. Each card has `Last 3 days (n)` and `Everything (n)`
  for the same country and `Change country`; these buttons change the day, not the country.
  When the country has no more jobs that day, its older ones are offered.
- One country at a time (30 Sep): when the jobs waiting are in more than one country,
  `/pending` first shows a button per country with its count (Poland, Netherlands, Ireland,
  Remote EU for remote jobs open across Europe) and All. After a tap only that country's
  jobs come, and the next job after Skip, I applied or Not applying stays in it, so the VPN
  is switched once per country. Each card has `Change country`; when a country is done the
  buttons of the others come. `/pending poland` (pl), `netherlands` (nl), `ireland` (ie),
  `remote` or `all` goes straight to one. The choice is kept in Bot State `pending.country`.
  Below the screening match counts the card shows, from the description and your reference
  data (free, no AI, `sweep/rank.py`):
  - `Skill match: you have 3 of the 4 tools it names (75%)`: the tools the job names that you
    have (LOG-06: the resume preview's ATS check counts the ones the resume names).
  - `Missing keywords: java, snowflake`: tools it names that you do not have (at most 6).
  - `Use their word: EKS (your Kubernetes on AWS)`: the job's word for a skill you have under
    another name (Active Term Map rows); say it their way in the resume and the mail.
  Approve sets `Status` = `Approved` and builds the resume (see `docs/resume-builder.md`),
  Skip sets `Declined`. A card already handled (a double tap, or changed in Notion) answers
  "Already handled". Buttons only work for your chat ID.
- `/jd <url>` starts a paste. Send the description in as many messages as you like, then
  `/done`. It is saved in the page body as `Description source: pasted (full)` and screened at
  once. If the job is not in Notion yet, start with `Company: ...` and `Role: ...` lines
  (optionally `Country:` and `City:`). The paste is kept in Bot State (key `jd_capture`), so a
  bot restart does not lose it; after 20 minutes without `/done` it is discarded.
- `/jd <company job link>` (FETCH-21, 24 Dec) reads the company's page with the `/add` reader
  (Greenhouse through its API, then the page) instead of opening a paste. The waiting job of
  the same company with the same title is filled; several, a close title only, or another
  country give buttons with those jobs plus "New job" (no second row by accident; the choice
  is kept 20 minutes in Bot State key `jd_link_pick`). When no title fits, the company's other
  waiting jobs and "New job" are offered; nothing is saved before you tap. The company link becomes the job's
  `URL` (where you apply); the LinkedIn link stays on the page as "Earlier link" and in
  `Posting IDs`, so `/jd <LinkedIn link>` still finds the job. It is saved as
  `Description source: company page <link> (full)` and screened; it is never approved and
  no resume is built. The same link twice changes nothing. LinkedIn and `blocked_hosts` are
  never opened, and a page that cannot be read or shows less than `full_min_chars` saves
  nothing: the paste opens as before (for the waiting job when the page named it). Text
  after the link (`Company:` lines or the description) still starts a paste.
- When that page cannot be opened (FETCH-32, 24 Dec: `stariongroup.eu` did not answer), the
  waiting jobs of the company the address names (at most 4, best title first) are shown as
  buttons, and the tapped one gets the paste window. The site is not asked a second time. No
  waiting job of that company: the text of before.
- FETCH-35 (28 Dec): when no waiting job has the page's company name, the one the address names
  is tried ("Acuityinc" is Acuity): same title and same city, and only one such job, is filled;
  otherwise the jobs are buttons before New job. A page title "Company - Title" gives the title,
  and a page of the company's own Recruitee list gives title and city from that list. Jobs whose
  only link is freehire.me's page come last in `/jd`: "only a short teaser is known".
- FETCH-38 (28 Dec, screen/job_system.py): a link of Workable, Recruitee, Teamtailor, Lever,
  Ashby, Personio, Traffit, SmartRecruiters or Oracle gives title, place, text and company of
  that one job through the system's public list or job call, as `/fetch` reads it (Workable's
  page has no text without a browser). The job is found by its id in the link, never by its
  title. The page is opened first: when it refuses the bot, the list is not asked. One more
  try after no answer, none after a refusal. `/add` and `/contacts` read links the same way.
- When no waiting job has the page's company, the waiting jobs with exactly the same title and
  city are offered as buttons with their company ("Sogeti: DevOps Engineer ..." for a page of
  careers.capgemini.com), never filled without your tap.
- FETCH-39 (28 Dec): these are also offered, first, when the page's company has other waiting
  jobs. The city is read from the page's own fields too (itemprop addressLocality or
  streetAddress, SuccessFactors' jobGeoLocation).
- FETCH-41 C (28 Dec, sweep/page_data.py): when the page's only heading is a job title and its
  JobPosting data names another job (JustRelate: heading "DevOps Engineer", data "Senior Account
  Manager" in Paris), that data is left out: title, place and text come from the page itself.
  `/fetch` reads such a page the same way.
- `/jd` alone (10 Nov, your requests: one flow for every board; only recent jobs) shows a
  button per board (LinkedIn first, then by count) with its jobs posted in the last 3 days
  (`JD_DAYS`; the Swept date when there is no Posted date), and All. Older ones are not
  shown (the menu says how many; `/jd list` lists them all). Tap a board: its jobs come one
  at a time, the best /fetch match score first (they have no verdict before their
  description), then the newest, with the link, the posted date and the buttons Done, Next
  and Not interested. `/linkedin` opens the LinkedIn board; the "No description (N)" button
  in the /pending country menu opens the board menu.
- For each job: open the link, save the page (Ctrl+S; Chrome or Edge "Webpage, Single File",
  .mhtml; Firefox "Web Page, complete", send the .htm or .html file only, not its folder)
  and send the file to the bot. Or paste the text and tap Done. It is saved as
  `Description source: saved page (full)` (or `pasted (full)`), screened at once (one AI
  call), the job's card comes with its buttons (also when the job is outside the /pending day
  or country you chose; until 10 Nov only a line came), then "N more job(s) wait for a
  description" with a "Next job" button. Done after a saved page shows the next job. "Not interested" Declines the job
  without any AI call. (Your idea of 1 Oct; one flow 10 Nov.)
- The bot reads only the file, never the site. Without an open `/jd` the job is the one whose
  link the page names (LinkedIn's job id, "saved from url", the canonical link). From a
  LinkedIn page only the job is taken: the text after "About the job" up to "Set alert for
  similar jobs", "About the company" or "More jobs" (3-06: Firefox keeps the whole page,
  with Premium lines and 13 other jobs). Other sites give their JobPosting description or
  their longest text block. A page without a description (a sign-in page) says so and the
  `/jd` stays open.
- `/screen` screens what is not screened yet; `/screen <url or id>` screens one job again.

In the fake bot (`python -m jobengine.telegram_bot --fake`), `tap <data>` presses a button,
for example `tap ap:pl-clean`. The fake bot uses the sweep and screening fixtures in one
in-memory Job Opportunities; rows without an LLM fixture are screened as "nothing stated".

## The same advert waits a second time (FETCH-41 B, 28 Dec)

When the job of a `/jd` link has its description already, `/jd` still says so. Then the waiting
jobs that may be the same one are buttons: exactly the same title under any company (Quento
beside Qualco Group), or a close title at the same company ("SecOps/DevOps Eng" for
"Cybersecurity DevOps/SecOps Engineer"), always in the same city. The city is the page's, else
the described job's. The tapped job gets the text from the same link; nothing is filled without
a tap, and the described job is not touched.

## When Notion refuses a request (LOG-21, 29 Dec)

The first `/screen` in prod answered "No job found for ." with 113 new jobs in the table: the new
column Skip reason had no option "Fully remote", and Notion refuses (HTTP 400) a filter on an
option it does not know.

- `/screen` now says "Screening could not run" with the table and Notion's reason, and its Run Log
  row is Failed. "No job found" is only said for a job link you sent.
- The two one-time clean-ups before a screening (`remote_rescreen`, `clean_skip_reasons`) are left
  out when they are refused, and tried again at the next `/screen`.
- `/health` compares the select options the bot filters Job Opportunities on with the ones in
  Notion ("Notion options: OK", else what is missing; `table_options.py`).

## /add <job link> (23 Oct, your request)

When LinkedIn or another app sends you to the company's own job page, send that link with
`/add <link>`. The bot:

1. opens the page (never LinkedIn or a site on `sweep.fulltext.blocked_hosts`: those answer
   with the /jd way instead) and reads the job from its schema.org JobPosting (title,
   company, place, description), else from the page itself;
2. saves the job in Job Opportunities (Board `Company site`; the same row when the link is
   already there) with the description, and screens it;
3. adds the company to Target Companies, unless it is already there (`Citi` matches
   `Citi (IE)`) or a recruitment agency: Careers URL is its job board when the link shows one
   (Greenhouse, Lever, SmartRecruiters, Workday, Ashby, Workable, Recruitee, Personio,
   Teamtailor), else the site's home page (its board is found on the next /fetch); Region
   from the job's country; Active ticked; a Notes line with the link. An **Undo** button
   unticks Active. Only these fields are written (`safety.target_companies_add_fields`), and
   Target Companies is shared by every env (your decision of 23 Oct, like Skills Inventory);
4. marks the job Approved and builds the resume (a remote job is saved too, with a note).
   When screening says Skip (Phase 13 B-03: "Minimum 5 years" and your limit of 4), it says
   why and builds nothing yet: **Build the resume anyway** (the verdict becomes Needs review,
   the Skip reason stays) or **Not applying**.

A page that shows no description (it loads it with scripts) or no role answers with the /jd
way: `/jd <link>`, paste the text, `/done`.

Phase 13 B-03 (26 Oct): a page that does not name the company (no schema.org data, no
`og:site_name`, like kariera.comarch.pl) gets it from the link (`kariera.comarch.pl` gives
`Comarch`, `sii.pl` gives `Sii`), and the bot says so: fix the Company field in Notion if it
is wrong. The page gets 30 seconds (`ADD_TIMEOUT`, a /fetch page gets 12) and one more try
after a time-out, because you wait for that one page.

Also from the B-03 retests: a job already saved from an alert (only a snippet) gets the
company page's full text as its newest description, so its stated years count in screening
(Sii: "Minimum 5 years"); the place is read from the job text when the page data has none
(Comarch); the company name loses its legal form ("PwC Advisory spółka z ograniczoną
odpowiedzialnością sp.k." becomes "PwC Advisory"); a second tap on Approve resume answers
"Already approved" instead of sending the Apply pack again.

## Checking it on your laptop

1. `python -m jobengine.screen --fake --today 2026-10-01` prints the summary above.
2. With `APP_ENV=local` and `NOTION_TOKEN` and `ANTHROPIC_API_KEY` in `.env`:
   `python -m jobengine.screen --no-write` shows what real screening would decide.
3. Then `python -m jobengine.screen` writes the results to Job Opportunities (DEV).
4. In Telegram: `/pending`, tap the buttons, and try `/jd` with a LinkedIn job.

## Weekly screening check (S3, 23 Nov, your request)

The 20 Nov audit of a week of /screen (58 jobs checked one by one, 4 faults found), done by
itself every week in about 5 minutes (`src/jobengine/track/screen_check.py`). Every Sunday from
19:30 India time (and with `/screencheck` at any time) the bot picks 10 jobs screened in the
last 7 days at random, the verdicts in turn (Apply high, Apply normal, Apply low, Needs review,
Skip, then again), so a rare verdict is not missed. Each one is a row of Notion **Screening
Check** (`notion.write.screen_check`; Screening Check (DEV) under DEV Sandbox in dev and local):
the job, its verdict, why (skip reason, gaps, years, sponsorship, language, visa flags,
contract, ghost risk) and links to its Notion page and its posting.

You tick **Your check** Right or Wrong; for a wrong one pick **Should be** and add a Note. The
next Sunday's message says last week's result ("8 right, 1 wrong, 1 not ticked") and names the
wrong ones; each wrong one is also written once to the Error Log (Level Reported by you, Stage
Screen, Status New) so Claude Code fixes it with the other reported rows. The picks of a week
are the same if the check runs twice, and your ticks are never overwritten.

LOG-04 (24 Nov test log, T23-09: Qualtrics, Expired since 10 Nov, and EY, closed that morning,
were picked; the Why of the Skip rows showed only the ghost risk): an Expired job (Status or
Skip reason Expired) is never picked, and the Why starts with the screening lines of the job's
page, "Verdict: Skip (Seniority)" and its "Note: 6 years required, your limit is 4" (a gate's
reason is written there, not in a column), then its Status when it is not Screened (a job you
declined says "Status: Declined"), then the columns as before.

## The /jd backlog (S5, 23 Nov, your request)

About 290 older Unscreened jobs and the LinkedIn jobs waited for a description, and good new
jobs were lost in the pile (`src/jobengine/screen/backlog.py`):

- `/jd` starts with **today's top 5**: the jobs of the last 3 days that wait for a description,
  best /fetch match first, listed in the message; "⭐ Top 5" takes them one at a time (send
  the saved page or paste the text, as before). The board buttons and "All" stay below it.
- Once a day a job never screened (Unscreened, Status New) whose posting (else the day /fetch
  found it) is more than 7 days old is set **Expired** (Skip reason Expired): too old to apply
  to. It no longer waits for /jd and `/screen` (week, all, the autopilot) no longer takes it.
  At most 100 a run, so the first clean-up of the old pile takes a few runs. One message a
  day says how many, when the day's clean-up is done, with the day's total ("🧹 Old jobs
  cleared today: 202 ..."; LOG-11, 24 Nov: it came after each run, 100 and then 2 before
  `/screen` and `/fetchreport`). On the PC it runs in the scheduled loop, on Cloud Run with
  the daily task.
- FETCH-28 (24 Dec): a job whose page holds a full description does not wait for `/jd`, whatever
  its link (LinkedIn, Adzuna) or site note. `/fetch` looks for them at its end (the pages it
  wrote first, at most 60 page reads, a page not again for 7 days) and remembers them in Bot
  State key `jd_waiting`. `/jd`, `/status` and the counts leave them out, every `/screen` takes
  them whatever the day they were found, and the 7-day clean-up reads a page before it expires
  the job: one with its full text is kept for `/screen`.
