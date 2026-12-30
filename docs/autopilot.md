# /autopilot

One Telegram command takes new postings all the way to Gmail drafts. In mail mode draft (the
default) nothing is sent: you read the drafts, send them yourself, apply on the job page and
tap **I applied**. In mail mode send (`/mailmode send`) the drafts that pass every check are
sent (see "Mail mode" in [gmail.md](gmail.md)).

## What it does

1. **Fetch**: the same sweep as `/fetch`.
2. **Screen at half price**: the free checks run first (their skips are written at once),
   then the other Unscreened jobs go to the AI as one half-price batch, within the daily
   screening limit (see "Half-price batch" in [screening.md](screening.md)).
3. **Wait for the answers**: Anthropic answers most batches within an hour (at most 24 hours).
   - Long polling (the bot on your laptop): the bot checks the batch every
     `screening.autopilot_check_minutes` (5) and carries on by itself. It keeps answering
     other commands in the meantime.
   - Webhook (Cloud Run): send `/autopilot` again later; it carries on without a new fetch.
4. **Approve**: the best Apply high and Apply normal jobs, in the `/pending` order, at most
   `screening.autopilot_approvals` a day (**10 since 5 Nov**, what you apply to in one
   evening; 50 from 27 Oct; Notion Config `screening.autopilot_approvals` wins; Bot State
   `autopilot.day`). With the schedule on, a run while a later start time is still ahead
   today (the 07:00 run) uses at most `screening.morning_share` (Config, default 60%) of
   the approvals and of the screening limit, so the 19:30 run, with the freshest jobs, gets
   the rest (6 and 4 approvals, 30 and 20 screenings). Apply low and Needs review are never approved by autopilot; they wait
   in `/pending`. With Config `apply.auto` = `true` the approved jobs then go to the
   auto-apply queue, and with auto-submit on ([apply-pack.md](apply-pack.md), step 5) the
   complete forms are submitted; the rest come to you as Apply by hand.
5. **For each approved job**:
   - Build the resume and save it, the same as tapping **Approve resume** (Drive in prod,
     `out/` when Drive writes are off).
   - Find contacts within this week's outreach budget ([outreach.md](outreach.md)): paid
     lookups only for jobs the budget covers, and only in prod with `DRY_RUN=false`. When the
     company's email domain is unknown, the bot asks; reply with the domain as usual.
   - Add your LinkedIn connections at the company (Autopilot B, from the 🤝 LinkedIn
     Connections table). A connection with an email who was not asked in the last 30 days
     becomes a Peer contact of the job and is marked Asked, so the drafts include the
     referral ask (the referral template, word for word). The others get a LinkedIn message
     to send yourself, in a message after the summary (the bot never opens LinkedIn). In mail
     mode send, no connection is mailed by itself: they are all listed as LinkedIn messages
     (Referral asks > Mail them still works by hand).
   - Write Gmail drafts, one per contact (DRY RUN: a preview, nothing created). In mail mode
     send, check them and send the ones that pass; a message per job lists what was sent and
     what was kept as a draft, and why.
6. **One summary**: the list of jobs with what was done for each, then per job its LinkedIn
   messages to your connections and its resume PDF with an **I applied** button.

A job whose resume cannot be built (for example no description yet: paste it with `/jd`)
goes back to `/pending` and does not use one of the day's approvals. A failure in one job
never stops the others.

## Sending it again

- While its batch works, `/autopilot` does not fetch or send a second batch; it only checks
  the batch and carries on when it has ended.
- Once the day's approvals are used, `/autopilot` still fetches and screens, and the new
  jobs wait for tomorrow's approvals (or for you in `/pending`).
- After a bot restart, the waiting run (Bot State `autopilot.run`) is picked up again.

## Twice a day by itself (scheduled)

`/autopilot` can run by itself, without a command. It is **off** until you set Notion Config
`schedule.autopilot` to `true` (set it back to `false` to stop it). Send `/autopilot when` to
see whether it is on and when it runs next.

- **When** (Autopilot H6, 25 Oct; the days per run since 5 Nov, the autopilot timetable):
  **07:00 India time Monday to Saturday and 19:30 Monday to Friday**, none on Sunday.
  European jobs are posted Monday to Friday in their office hours (13:30 to 21:30 India
  time): the 07:00 run gets yesterday afternoon's jobs (Saturday's gets Friday afternoon's,
  Monday's the weekend's), the 19:30 run gets this European morning's jobs, ready for your
  22:00 apply session. Mails still go out at the recipient's working time (`/mailqueue`).
- **Change the times**: Notion Config `schedule.autopilot_time` (`HH:MM`, or several:
  `07:00, 19:30`), and the days per time with Notion Config `schedule.autopilot_days`
  (`07:00 Mon-Sat; 19:30 Mon-Fri`; `none` for a time that should not run). The yaml
  defaults, the time zone and the window are in `config/base.yaml` under
  `screening.autopilot_schedule` (`time_days`).
- **`/timetable`** shows the whole day (autopilot, daily checks, mail windows in your time,
  report, nudge, the weekly and monthly runs) and your part.
- **Once per time**: the first check at or after a start time runs it (Bot State
  `autopilot.scheduled` keeps the date and the times done). A bot that was off then starts it
  up to `window_hours` (3) later, never after that: send `/autopilot` yourself then.
- **Long polling** (the bot on your laptop): checked every
  `screening.autopilot_check_minutes` (5), together with a waiting batch.
- **Cloud Run**: Cloud Scheduler job `je-autopilot-prod` calls `POST /tasks/autopilot` every
  30 minutes after each start time ([deploy.md](deploy.md) B4). The first call starts the
  run; later calls carry on with its half-price batch once it has answered. The call is
  answered at once and the run reports in Telegram (a failure too, also by email).
- It is the same run as `/autopilot`: at most `screening.autopilot_approvals` (10) approvals
  a day for both runs together (60% in the morning run, the rest in the evening run), and the mail mode (`/mailmode`) decides between drafts and
  sending. The summary starts with "Scheduled autopilot (07:00 Asia/Kolkata)".

## Run a scheduled step now: /runnow (AUTO-MON-02, 14 Dec)

To test the autopilot (or look at it whenever you want) without waiting for its time,
`/runnow <step>` runs a scheduled step now with the same code as the schedule. `/runnow`
alone lists the steps with their times:

| Step | Scheduled | What it runs |
|---|---|---|
| `/runnow morning` | 06:30 | the morning check |
| `/runnow autopilot` | 07:00 and 19:30 | fetch, screen, approve, resumes, contacts, drafts |
| `/runnow apply` | 08:30 card, queue every 15 minutes | the Apply today card and the auto-apply queue |
| `/runnow check` | 15:00 | the afternoon check (/fetch and /screen) |
| `/runnow lookup` | after the check | one more round of the company look-up, no new search |
| `/runnow daily` | 07:30 and 21:30 | the daily check (replies, Applied, follow-ups) |
| `/runnow report` | 21:45 | the daily report, Telegram and email |
| `/runnow nudge` | 22:00 | the apply nudge |

- Only the time check is skipped: it runs even when its Config switch is off.
- It is **not** counted as today's run: the scheduled one still comes at its time (the
  report's email subject ends with "(run now)"; the nudge is not counted in tonight's 5).
- Every other rule stays: `/pause`, the day's approval limit, `apply.submit` (a dry run stays
  a dry run), the blocked sites.
- Each run gets a Run Log row with Step `/runnow <step>`; `/end` stops `/runnow autopilot`
  and `/runnow check` like `/autopilot`.
- Claude Code uses it on DEV to check the autopilot (Notion To-do AUTO-MON-01).

## Morning check before the run (Autopilot C)

At 06:30 India time (Notion Config `schedule.health_time`; `schedule.health` = `false` turns it
off) one message comes before the 07:00 run (`track/health_report.py`):

- ⛔ **Blocks the run, fix first:** a Notion table the bot cannot read (HTTP 404: share it with
  the integration), a Gmail token that does not work (`/gmailtoken`), an Anthropic key that is
  missing or refused, the `/fetch` gate closed (`/update`).
- ⚠️ **Needs you soon:** a Gmail token that stops within 2 days, `/update` due within 5 days, a
  contact provider with no credit left, the LinkedIn export older than 30 days, the autopilot
  schedule switched off.
- ✅ The rest: the Notion tables reachable, the `/fetch` gate days, credits, AI cost this
  month, the last `/fetch`.

Long polling checks it every few minutes; Cloud Run gets `POST /tasks/health`
([deploy.md](deploy.md)).

One morning message (S12, 23 Nov, your ask; `track/morning.py`): the morning check ends with
"📋 Today":

- `Bot:` what runs today, in time order: the job search and screening runs, Apply today
  (08:30), the daily report (21:45), the apply nudge (22:00), and on Saturday the new
  companies, on Sunday the link check, job board check, screening check and the weekly
  digest and audit;
- `You:` the resumes built that wait for you to apply, the jobs in /pending (with how many
  are Apply high), the jobs of the last 3 days that wait for `/jd`; "Nothing waits for you
  yet" when there are none.

The 07:30 daily check then comes to Telegram only when it found something or something needs
you (a reply, a sent mail, a token problem, your call, a note, an error, follow-ups due); a
quiet one sends nothing and is kept in its Run Log row. LOG-13 (24 Nov): follow-ups due but not
drafted (DRY RUN) are named in the message ("✉️ 10 follow-up(s) due, not drafted (DRY RUN):
five names and 5 more") and are no longer counted as quiet. The 21:30 check always comes. Notion Config
`morning.one_message` = `false` brings back the morning check without the steps and the 07:30
check every day.

## Companies you apply to join Target Companies (Autopilot A2)

With Notion Config `apply.add_companies` = `true` (off by default: Target Companies is shared
with prod, so you switch it on), the company of a job you applied to is added to Target
Companies, so every `/fetch` reads its own job board from then on. It happens when you tap
`I applied`, and when a confirmation mail marks the job Applied (Autopilot A). The row gets the
job board from the job link (Greenhouse, Lever, ...), or the company's site, or no link when
the job came from LinkedIn or another job board (then `/fetch` looks for the board by the
name); Notes say "Added from your application on <date>". Each add comes with an `Undo`
button. A company already there (even unticked) or an agency is skipped without a message.

## Afternoon check (apply early)

Jobs posted after the morning run would wait until the next day, and the first applicants
get the most replies. With Notion Config `schedule.check` = `true` the bot runs `/fetch` and
then `/screen` by itself at each time in `schedule.check_times` (default `15:00`, in the
autopilot's time zone, India time since H6, on the autopilot days) and sends the summary with an Apply high card for each new strong match.
Nothing is approved, built or mailed by itself. Each time runs once a day, up to 2 hours after
it (a bot that was off then does not run it in the evening), and never while another
`/fetch`, `/screen` or `/autopilot` runs. `/autopilot when` shows it. On Cloud Run the
scheduler job `je-check-prod` calls `POST /tasks/check` ([deploy.md](deploy.md) B4).

**The company look-up goes on (FETCH-42 B, 29 Dec).** On a day with 113 new jobs the `/fetch` had
time to look up 8 of them on their company's site; 57 were left. The calls after the check (the
scheduler calls at 15:30, 16:00 and 16:30 too) now go on with that look-up, one round of
`job_links.backlog_seconds` (450) each, without a new job search, until every waiting job was
looked up once. At most 6 rounds a day, only in the 2 hours after the check. A round that found a
description ends with `/screen`. `/runnow lookup` runs one round now.

## Apply today, each morning (S4, 23 Nov, your request)

Applying in the first 1 to 2 days after a job is posted gets far more replies, so each morning
at 08:30 India time (after the 07:00 run built the resumes) the bot sends one card with the
3 to 5 best fresh jobs (`src/jobengine/track/apply_today.py`), best first: Apply high before
Apply normal, then the newest. A job is on it when it is all three of:

- fresh: posted in the last 2 days (Posted date; the day /fetch first found it when the board
  gave no date);
- good: Screen verdict Apply high or Apply normal;
- ready: Status Resume built (resume done, not applied yet).

Each line has the place, the verdict, how old it is and its `/applypack`; one "I applied"
button per job. No card comes when no job is all three (the 22:00 nudge still lists every
ready job), and none in holiday mode. `/applytoday` shows the card at any time. Notion Config:
`schedule.apply_today` (`false` turns it off), `schedule.apply_today_time` (default 08:30). On
Cloud Run it rides on the 15-minute auto-apply calls (07:00 to 23:45).

## Apply nudge from 22:00 (Autopilot H7)

Your decision of 25 Oct: you start applying at 22:00 India time, and a gentle push helps.
`src/jobengine/track/nudge.py`.

- **22:00**: "🎯 N job(s) ready to apply, about M minutes" (ready = Status `Resume built`:
  the resume is done and you have not applied yet) with **🪫 Low (1 easy one)**, **🙂 OK (3)**
  and **⚡ High (all)**, plus **😴 Snooze 1 hour** and **✅ Done for today**.
- After the energy button: one job at a time (link, `/applypack` for the resume, Apply pack
  and autofill code, `/dryrun` to let the bot fill the form first). **I applied** brings the
  next one; **Not applying** asks why, then the next one.
- **Reminders** every 30 minutes until the goal is reached or you tap Done for today, at most
  5 an evening (until about 00:30). Snooze skips the next hour.
- **Streak**: evenings with at least one application in a row ("🔥 3-evening streak"). A
  missed evening is never mentioned; the next one simply starts a new streak.
- **Weekend**: the first message offers to catch up on everything left this week (High).
- Notion Config (all optional): `schedule.nudge` (`false` turns it off),
  `schedule.nudge_time` (default `22:00`), `apply.minutes_per_job` (default 10).
- Long polling checks every few minutes. Cloud Run: Scheduler job `je-nudge-prod` calls
  `POST /tasks/nudge` every 30 minutes from 22:00 to 00:30 ([deploy.md](deploy.md) B4).


## /help, Next lines and /next (Autopilot H)

- `/help` lists the commands in the five groups of the Command guide page in Notion, in the
  order of the day: Find and screen, Review and apply, Contacts and mails, Replies and
  interviews, Strategy, health and control. It fits in one Telegram message. The `/` menu
  starts with /start, /next, /status, /fetch and /autopilot, then follows the same groups.
- Commands that ended without a next step now end with `👉 Next: ...`: /credits, /outreach,
  /stats, /keywords, /connections, /agencies (the list), /mailmode (once a mode is set),
  /mailqueue, /digest, /report, /status, /answer and /answers. An answer that already says
  what comes next (buttons, its own "Next:", a question) gets none.
- `/next` adds an "Also due" part when a weekly or monthly step is due: /stats and /gaps a
  week after you last sent them, /keywords a month after, /update when strategy tips wait or
  /fetch closes within 5 days, and the LinkedIn export 30 days after the last one. Bot State
  `next.used` keeps the day you last sent /stats, /gaps and /keywords.

## Holiday mode: /pause and /resume (Autopilot I8)

`/pause 5d` (5 days) or `/pause 2026-11-05` (the day you are back; at most 60 days) turns it
on. While it is on:

- The autopilot and the afternoon check still fetch and screen, so nothing is missed, but
  the autopilot approves nothing and builds no resume. Its summary says how many Apply high
  and Apply normal jobs wait in `/pending`.
- No mail is sent by itself: the mail queue waits, the daily check writes no follow-up
  drafts, auto-apply and the evening apply nudge stop.
- Your own commands still work. `/pause` alone says when it ends.
- The morning check lists it under "Needs you soon".

It ends by itself on the day you are back (that day's first autopilot summary starts with a
welcome back), or at once with `/resume`. Bot State `holiday` keeps the day you are back.

## Who fills the form (APPLY-25, 29 Dec, `apply/form_finder.py`)

Your decision: "If the bot can do it by itself, let it do it by itself. If it can't, let me do that."

- After each `/screen` the new jobs for `/pending` are looked at once (15 per run, at most 90 seconds,
  the rest next time). When the link is no form yet, the bot asks the public job list of the company,
  and freehire.me's search which form system the posting is on. Its links are never opened. Only the
  one posting with the same title in the same city is taken; the old link stays on the job's page.
- Each job has a mark, on the card and in the column "Apply by":
  - Autopilot: Greenhouse, Lever, Ashby, Workable, Recruitee, Personio, Teamtailor, JustJoin IT, or a
    company form that a dry run filled completely;
  - Assisted: the form needs your own account or refuses the bot (Workday, SmartRecruiters ...);
  - By hand: no form found, or a company form that was never tried. The queue tries such a form once
    and the mark is right from then on.
- Jobs that are Approved or have a resume are looked at first, and a job without a mark is looked at when
  you press Approve or Approve resume (APPLY-28). SuccessFactors and Phenom on a company's own address
  are known by their link or posting id: Assisted. An empty group says so and offers the other groups.
- After Approve resume an Assisted or By hand job comes at once with its link and the PDF; `/copy` has
  the quick answers. The others go to the queue, as before.
- `/pending autopilot`, `/pending assisted` and `/pending byhand` show one group.
- The weekly audit counts the groups and how many autopilot forms were filled completely (goal: 8 to
  9 of 10).

## The AI looks at the page (APPLY-26, 29 Dec, `apply/form_look.py`)

A backup, off until Notion Config `apply.look` = true. The usual code fills the form first. Only when a
question that has an answer is still open, or a question could not be read, one Claude call gets a
picture of the page, these questions and the numbered controls around them. It answers with steps from a
fixed set: open a list, choose, tick, type the answer again, read a question's words, decline a cookie
window, scroll. The bot checks each step, does it, and reads the fields back. At most 2 rounds and 75
seconds for a form.

- Only an option that the code matches to your answer is taken. An option in other words is shown to you
  as a suggestion. A question without an answer of yours is not sent; it comes to you.
- Submit, Next, Accept, a login, an upload and a link are never pressed, whatever the AI says.
- The boxes that hold your answers are painted over in the picture.
- Every gap goes to Auto-apply issues, also when it was filled, with what the look did.
- `apply.look_cap`: the most it may cost in a month, in dollars (1 when not set). `model.look`: the
  Claude model (Haiku when not set). The dry run's report says what the look of that form cost.

## A form in a hidden pop-up (APPLY-21, 29 Dec, `POPUP_JS` in `apply/form_bot.py`)

Some job pages (Picnic) hold the whole form in a pop-up that opens with "Apply Directly". When no
application form can be seen and the page holds exactly one hidden form with a name box, an email box
and an upload or more boxes, the bot presses the button that opens it, once. The button's words must be
exactly an Apply phrase; it must be outside every form and no link. The bot goes on only when that same
form is visible on the same page. In a dry run nothing can be sent by this press.

JustJoin IT's switch "Attach a message for the employer" (APPLY-20 part C, 29 Dec): when the page
script's presses do not move it, the bot clicks its visible knob once with the mouse, only while the
switch is off. The report says "message switch clicked with the mouse". The message is optional: when
the box still does not open, the rest of the form is filled as before.
