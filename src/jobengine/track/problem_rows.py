"""One Notion row for each problem, with the jobs it stops listed on the row's page (29 Dec, your
request: "no duplicates"). FETCH-43 uses it for the table "JD research".

- Before a row is added, the same problem is looked for in the table (Problem.same). When it is
  there, the job goes on that row's list and `Jobs affected` goes up; no new row.
- Jobs are counted, not runs: a job is on a list once. DEV and prod share a table, so each line
  names its bot, and one job of both counts once.
- A solved job is marked on the list. When no job of the row is open any more, the row is closed;
  when the problem comes back, the same row is opened again.
- Text a person wrote in a row is never changed: only the status, `Jobs affected`, `Last seen`,
  `Environment` and the bot's own lines.

A line: "Open [prod] PGGM, Azure DevOps (Zeist): https://www.notion.so/<job page>". What the bot
knows is kept in Bot State, so a run reads the pages of changed rows only.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any

log = logging.getLogger("jobengine.track")

COUNT, SEEN, ENVIRONMENT = "Jobs affected", "Last seen", "Environment"
NEW_COLUMNS = (COUNT, SEEN, ENVIRONMENT)  # left out of a write until the table has them
_PAGE_ID = re.compile(r"([0-9a-f]{32})(?:\?.*)?$")
_LINE = re.compile(r"^(?P<state>Open|Solved \d{1,2} [A-Z][a-z]{2}) \[(?P<env>[^\]]*)\] "
                   r"(?P<label>.+): (?P<link>https?://\S+)"
                   r"(?: \((?P<how>.*)\))?$")


NOTION = "https://www.notion.so/"


def bare(page_id: str) -> str:
    """A Notion page id without dashes; a link (a job without a row) stays as it is."""
    short = page_id.replace("-", "").lower()
    return short if re.fullmatch(r"[0-9a-f]{32}", short) else page_id


def page_link(page_id: str) -> str:
    return page_id if page_id.startswith("http") else f"{NOTION}{bare(page_id)}"


@dataclass(frozen=True)
class JobRef:
    page_id: str  # or the job's link when it has no row (a /dryrun with a link)
    label: str  # "Company, Role (place)"


@dataclass
class Problem:
    """What is wrong, at the place where it is fixed."""

    key: str  # the same text for the same problem (kept in Bot State)
    same: Callable[[Mapping[str, Any]], bool]  # a saved row is about this problem
    new: dict[str, Any]  # the columns of a new row


@dataclass
class Line:
    block_id: str
    solved: str  # "" while open, else "30 Dec"
    env: str
    label: str
    job: str  # the job's page id without dashes, or its link
    how: str = ""

    def text(self) -> str:
        head = f"Solved {self.solved}" if self.solved else "Open"
        tail = f" ({self.how})" if self.how else ""
        return f"{head} [{self.env}] {self.label}: {page_link(self.job)}{tail}"


def read_line(block_id: str, text: str) -> Line | None:
    m = _LINE.match(" ".join(text.split()))
    if m is None:
        return None
    solved = m["state"].removeprefix("Solved ") if m["state"] != "Open" else ""
    return Line(block_id, solved, m["env"], m["label"],
                m["link"].removeprefix(NOTION), m["how"] or "")


Edit = Callable[[list[Line]], None]


@dataclass
class Outcome:
    new: int = 0  # rows added
    joined: int = 0  # jobs put on a row that was there
    closed: int = 0  # rows whose jobs are all solved
    failed: int = 0  # rows Notion did not take
    rows: list[str] = field(default_factory=list)  # links of the rows of this run's problems
    names: list[str] = field(default_factory=list)  # "<title> (3 jobs): <link>", same order


class Rows:
    """The problem rows of one table, for one run."""

    def __init__(self, table: Any, state: Any, key: str, env: str, today: date,
                 status: str, open_: str, closed: str,
                 on_close: Callable[[Mapping[str, Any], list[Line]], dict[str, Any]]
                 = lambda values, lines: {}, title: str = "Job", new_rows: bool = True):
        self.table, self.state, self.key, self.env, self.today = table, state, key, env, today
        self.status, self.open, self.closed, self.on_close = status, open_, closed, on_close
        self.title = title  # the table's title column
        self.new_rows = new_rows  # FETCH-45 D: DEV only joins rows that are there
        self.columns: dict[str, dict[str, Any]] = {}  # row -> columns to change with its list
        self._texts: dict[str, list[tuple[str, str]]] = {}  # row -> its page's lines, read once
        saved = (state.get(key) if state is not None else None) or {}
        # {job page id: {problem key: row page id}}
        self.jobs: dict[str, dict[str, str]] = {
            k: dict(v) for k, v in (saved.get("jobs") or {}).items()}
        self.values = {bare(pid): (pid, dict(v)) for pid, v in table.page_rows()}
        # row -> (edit of its list, what to forget or restore when Notion refuses the row)
        self.changes: dict[str, list[tuple[Edit, Callable[[], None]]]] = {}
        self.creates: dict[str, tuple[Problem, list[JobRef]]] = {}
        self.touched: set[str] = set()
        self.mine: set[str] = set()  # the rows of the problems found in this run
        self.out = Outcome()

    # ---------------------------------------------------------------- what a run finds

    def keys(self, page_id: str) -> set[str]:
        return set(self.jobs.get(bare(page_id)) or {})

    def saved_keys(self, page_id: str) -> set[str]:
        """The job's problems whose row is still in the table (you may delete one)."""
        known = self.jobs.get(bare(page_id)) or {}
        return {key for key, row in known.items() if row in self.values}

    def add(self, problem: Problem, job: JobRef) -> None:
        """`job` has this problem now."""
        known = self.jobs.get(bare(job.page_id)) or {}
        row = known.get(problem.key)
        if row is not None and row in self.values:
            if self.values[row][1].get(self.status) != self.closed:
                self.touched.add(row)
                self.mine.add(row)
                return
        else:
            row = self._find(problem)
        if row is None:
            if not self.new_rows:
                return
            _problem, jobs = self.creates.setdefault(problem.key, (problem, []))
            if job.page_id not in {j.page_id for j in jobs}:
                jobs.append(job)
            return
        self.out.joined += 1
        self.mine.add(row)
        self._remember(job, problem.key, row)
        self._edit(row, lambda lines: self._open(lines, job),
                   lambda: self._forget(job.page_id, problem.key))

    def solve(self, page_id: str, key: str, how: str) -> None:
        """This job no longer has the problem `key`; `how` it was solved."""
        row = self._forget(page_id, key)
        if row in self.values:
            self._edit(row, lambda lines: self._solved(lines, bare(page_id), how),
                       lambda: self._back(page_id, key, row))

    def drop(self, page_id: str, key: str) -> None:
        """The job turned out to have another problem: it leaves this row's list."""
        row = self._forget(page_id, key)
        if row in self.values:
            self._edit(row, lambda lines: self._removed(lines, bare(page_id)),
                       lambda: self._back(page_id, key, row))

    # -------------------------------------------- a job on the rows that are there (FETCH-45 C)

    def open_rows(self, fits: Callable[[Mapping[str, Any]], bool]) -> list[str]:
        return [row for row, (_pid, values) in self.values.items()
                if values.get(self.status) != self.closed and fits(values)]

    def lines_of(self, row: str) -> list[tuple[str, str]]:
        if row not in self._texts:
            self._texts[row] = list(self.table.lines(self.values[row][0]))
        return self._texts[row]

    def holds(self, row: str, job: JobRef) -> bool:
        """`job` is on this row: in "Job row", in what the bot knows, or in a line of the page
        (its link, or the same name on the other bot's list)."""
        me, name = bare(job.page_id), job.label.casefold()
        if row in (self.jobs.get(me) or {}).values():
            return True
        if me in str(self.values[row][1].get("Job row") or "").replace("-", "").lower():
            return True
        return any(me in text.replace("-", "").lower() or name in " ".join(
            text.split()).casefold() for _block, text in self.lines_of(row))

    def alone(self, row: str, job: JobRef) -> bool:
        """No other job is open on this row."""
        lines = [x for block, text in self.lines_of(row) if (x := read_line(block, text))]
        return not any(not x.solved and x.job != bare(job.page_id)
                       and x.label.casefold() != job.label.casefold() for x in lines)

    def leave(self, row: str, job: JobRef) -> None:
        """`job` leaves this row's list: it is on another one."""
        known = self.jobs.get(bare(job.page_id)) or {}
        keys = [k for k, r in known.items() if r == row]
        for key in keys:
            known.pop(key)
        self._edit(row, lambda lines: self._removed(lines, bare(job.page_id), job.label),
                   lambda: [self._back(job.page_id, k, row) for k in keys])

    def stay(self, row: str, key: str, job: JobRef, columns: Mapping[str, Any]) -> None:
        """`job` stays on this row; `columns`: what is clearer about it now."""
        known = self.jobs.setdefault(bare(job.page_id), {})
        listed = row in known.values()
        for old in [k for k, r in known.items() if r == row and k != key]:
            known.pop(old)
        self.mine.add(row)
        self._remember(job, key, row)
        if columns:
            self.columns.setdefault(row, {}).update(columns)
        if listed and not columns:
            self.touched.add(row)
            return
        self._edit(row, lambda lines: self._open(lines, job),
                   lambda: self._forget(job.page_id, key))

    # ---------------------------------------------------------------- the writes

    def save(self) -> Outcome:
        """Write everything; a row Notion refuses is left for the next run."""
        for row, edits in self.changes.items():
            if not self._try(lambda row=row, edits=edits: self._change(
                    row, [edit for edit, _undo in edits])):
                for _edit, undo in edits:  # the next run writes them again
                    undo()
        for problem, jobs in self.creates.values():
            self._try(lambda problem=problem, jobs=jobs: self._create(problem, jobs))
        for row in self.touched - set(self.changes):
            values = self.values[row][1]
            if str(values.get(SEEN) or "")[:10] != self.today.isoformat():
                self._try(lambda row=row: self.table.update(
                    self.values[row][0], {SEEN: self.today}))
            self._listed(row, values)
        if self.state is not None:
            self.state.set(self.key, {"jobs": {k: v for k, v in self.jobs.items() if v}})
        return self.out

    def _try(self, write: Callable[[], None]) -> bool:
        try:
            write()
        except Exception as exc:  # never fail the run over this table
            self.out.failed += 1
            log.warning("a problem row was not written, it is tried again next time: %s", exc)
            return False
        return True

    def _create(self, problem: Problem, jobs: list[JobRef]) -> None:
        lines = [Line("", "", self.env, j.label, bare(j.page_id)) for j in jobs]
        props = {**problem.new, self.status: self.open, COUNT: _count(lines), SEEN: self.today,
                 ENVIRONMENT: [self.env]}
        page_id = self.table.create(props, [line.text() for line in lines])
        for job in jobs:
            self._remember(job, problem.key, bare(page_id))
        self.out.new += 1
        self._listed(bare(page_id), props)

    def _change(self, row: str, edits: list[Edit]) -> None:
        page_id, values = self.values[row]
        lines = [line for block, text in self.table.lines(page_id)
                 if (line := read_line(block, text)) is not None]
        if not lines and values.get(self.status) != self.closed:
            lines += self._own_job(values)  # a row made by hand for one job
        before = {id(line): line.text() for line in lines}
        old = list(lines)
        for edit in edits:
            edit(lines)
        for line in old:
            if line not in lines:
                if line.block_id:
                    self.table.delete_line(line.block_id)
            elif line.block_id and line.text() != before[id(line)]:
                self.table.set_line(line.block_id, line.text())
        fresh = [line.text() for line in lines if not line.block_id]
        if fresh:
            self.table.add_lines(page_id, fresh)
        is_open = any(not line.solved for line in lines)
        was_open = values.get(self.status) != self.closed
        props: dict[str, Any] = {
            COUNT: _count(lines), SEEN: self.today,
            self.status: self.open if is_open else self.closed,
            ENVIRONMENT: sorted({*(values.get(ENVIRONMENT) or []), self.env}),
            **self.columns.get(row, {})}
        if was_open and not is_open:
            self.out.closed += 1
            props.update(self.on_close(values, lines))
        self.table.update(page_id, props)
        if is_open and row in self.mine:
            self._listed(row, {**values, **props})

    # ---------------------------------------------------------------- small parts

    def _edit(self, row: str, edit: Edit, undo: Callable[[], Any]) -> None:
        self.changes.setdefault(row, []).append((edit, undo))

    def _back(self, page_id: str, key: str, row: str) -> None:
        self.jobs.setdefault(bare(page_id), {})[key] = row

    def _find(self, problem: Problem) -> str | None:
        fits = [row for row, (_pid, values) in self.values.items() if problem.same(values)]
        # an open row first: the work list has it already
        fits.sort(key=lambda row: self.values[row][1].get(self.status) == self.closed)
        return fits[0] if fits else None

    def _open(self, lines: list[Line], job: JobRef) -> None:
        mine = next((x for x in lines if x.job == bare(job.page_id)), None)
        if mine is None:
            lines.append(Line("", "", self.env, job.label, bare(job.page_id)))
        else:
            mine.solved, mine.how = "", ""

    def _solved(self, lines: list[Line], job: str, how: str) -> None:
        for line in lines:
            if line.job == job and not line.solved:
                line.solved, line.how = f"{self.today.day} {self.today:%b}", how

    @staticmethod
    def _removed(lines: list[Line], job: str, label: str = "") -> None:
        lines[:] = [line for line in lines if line.job != job
                    and (not label or line.label.casefold() != label.casefold())]

    @staticmethod
    def _own_job(values: Mapping[str, Any]) -> list[Line]:
        m = _PAGE_ID.search(str(values.get("Job row") or "").replace("-", "").lower())
        title = " ".join(str(values.get("Job") or "").split())
        return [Line("", "", "earlier", title, m.group(1))] if m and title else []

    def _remember(self, job: JobRef, key: str, row: str) -> None:
        self.jobs.setdefault(bare(job.page_id), {})[key] = row

    def _forget(self, page_id: str, key: str) -> str:
        return (self.jobs.get(bare(page_id)) or {}).pop(key, "")

    def _listed(self, row: str, values: Mapping[str, Any]) -> None:
        link = page_link(row)
        if link in self.out.rows:
            return
        self.out.rows.append(link)
        jobs = int(values.get(COUNT) or 1)
        self.out.names.append(f"{values.get(self.title) or 'a row'} ({jobs} job"
                              f"{'' if jobs == 1 else 's'}): {link}")


def _count(lines: Iterable[Line]) -> int:
    """The jobs on a list; the same job of DEV and prod counts once."""
    return len({line.label.casefold() for line in lines})


class FakeProblemTable:
    """In-memory table for tests and the fake bot."""

    def __init__(self, rows: Iterable[Mapping[str, Any]] = ()):
        self.pages = [{"values": dict(r), "lines": []} for r in rows]
        self.calls: list[str] = []

    def _page(self, page_id: str) -> dict[str, Any]:
        return self.pages[int(page_id, 16) - 1]

    @property
    def created(self) -> list[dict[str, Any]]:
        return [p["values"] for p in self.pages]

    def rows(self) -> list[dict[str, Any]]:
        return [dict(p["values"]) for p in self.pages]

    def page_rows(self) -> list[tuple[str, dict[str, Any]]]:
        return [(f"{n + 1:032x}", dict(p["values"])) for n, p in enumerate(self.pages)]

    def create(self, props: Mapping[str, Any], lines: Iterable[str] = ()) -> str:
        self.calls.append("create")
        self.pages.append({"values": dict(props), "lines": list(lines)})
        return f"{len(self.pages):032x}"

    def update(self, page_id: str, props: Mapping[str, Any]) -> None:
        self.calls.append("update")
        self._page(page_id)["values"].update(props)

    def lines(self, page_id: str) -> list[tuple[str, str]]:
        self.calls.append("lines")
        return [(f"{page_id}:{n}", t) for n, t in enumerate(self._page(page_id)["lines"])
                if t is not None]

    def add_lines(self, page_id: str, lines: Iterable[str]) -> None:
        self._page(page_id)["lines"] += list(lines)

    def set_line(self, block_id: str, text: str) -> None:
        page, n = block_id.split(":")
        self._page(page)["lines"][int(n)] = text

    def delete_line(self, block_id: str) -> None:
        page, n = block_id.split(":")
        self._page(page)["lines"][int(n)] = None

    def missing_columns(self) -> list[str]:
        return []
