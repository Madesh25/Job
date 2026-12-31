# Branching model

**Since 31 Dec 2026 (the owner's decision):** a new change is cut from `main`, and its pull request goes
straight into `main`, which deploys to prod after green CI. `develop` and the DEV bot are not part of the
way any more. The table and the steps below describe the way before that date.

| Branch | What it is for | Deploys to |
|---|---|---|
| `main` | Production code. Changes arrive only as reviewed merges from `develop` (a release, tagged `vX.Y.Z`). | Cloud Run `job-engine-prod` (after green CI) |
| `develop` | Integration and testing. Every feature lands here first. | Cloud Run `job-engine-dev` (after green CI) |
| `feature/NN-name` | One branch per module, always cut from `develop`. | nothing |
| `hotfix/name` | Urgent production fix, cut from `main`, merged back into both `main` and `develop`. | prod |

Every module follows the same path. A feature branch is created from `develop`, the work goes in, and a pull request is opened into `develop`. CI has to pass and a reviewer has to approve before the merge. Once `develop` has been exercised in the dev environment, a separate pull request takes `develop` into `main`, which is what reaches production.

Nothing is ever pushed straight to `main` or `develop`.

## Planned feature branches

1. `feature/00-foundation`
2. `feature/01-telegram-bot`
3. `feature/02-job-sweep`
4. `feature/03-screening`
5. `feature/04-resume-builder`
6. `feature/05-contacts`
7. `feature/06-gmail-drafts`
8. `feature/07-tracking`
9. `feature/08-strategy`
10. `feature/09-deploy`

## How to start a new module

- [ ] `git fetch origin && git checkout develop && git pull origin develop`
- [ ] `git checkout -b feature/NN-name`
- [ ] Build only what the module spec lists
- [ ] Route every Notion write, email, paid API call and model choice through `src/jobengine/safety.py`
- [ ] Add tests for the new behaviour
- [ ] Run `ruff check .`, `pytest` and `APP_ENV=local python -m jobengine.main` until all pass
- [ ] Push the branch and open a pull request into `develop`, filling in the template checklist
- [ ] Wait for green CI and a review before merging

## Hotfixes

- [ ] `git checkout -b hotfix/name origin/main`
- [ ] Fix, test, open a pull request into `main`
- [ ] After it merges, open a second pull request (or merge) bringing the fix into `develop`

## Releases (23 Nov)

`main` is what runs in production, so a merge into `main` is a release and happens only after
`develop` was proven on `job-engine-dev`. First release: go-live steps 1 and 2 on dev, then
the go-live pull request (`develop` into `main`, tag `v1.0.0`), then steps 3 and 4 on prod.
Rolling back is redeploying the previous tag. See the README, "Branches, releases and go-live".
