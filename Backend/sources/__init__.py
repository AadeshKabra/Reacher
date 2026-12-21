"""In-house source layer: the planner's tasks are run here. See README Phase 1.

    results = await run_tasks([Task(kind="company_site", target="nvidia.com", hints=["ML"]), ...])

Each task goes to the module for its kind; all tasks run at the same time, each within
its own time budget. Kinds without a module yet come back with error "SourceNotBuilt".
"""
from __future__ import annotations

import asyncio

from sources.base import Found, PersonRecord, SourceFn, Task, TaskKind, TaskResult

__all__ = ["Found", "PersonRecord", "SourceFn", "Task", "TaskKind", "TaskResult",
           "BUILT_KINDS", "run_tasks", "parse_tasks"]

MAX_TASKS = 5

# Task kinds that have a source module. The planner prompt only offers these.
BUILT_KINDS = ("company_site", "job_board", "web_query", "openalex", "github_org")


def _source(kind: str) -> SourceFn | None:
    # Imported here, not at the top, so importing `sources` for its types stays cheap
    # and a broken source module can't break the others.
    if kind == "company_site":
        from sources.company_site import run
    elif kind == "job_board":
        from sources.job_board import run
    elif kind == "web_query":
        from sources.web import run
    elif kind == "openalex":
        from sources.openalex import run
    elif kind == "github_org":
        from sources.github import run
    else:
        return None
    return run


def parse_tasks(raw: list) -> list[Task]:
    """Validate the planner's tasks one by one: a bad task is dropped, not the whole plan.

    Also drops duplicates (same kind and target) and keeps at most MAX_TASKS.
    """
    out: list[Task] = []
    seen: set[tuple[str, str]] = set()
    for item in raw or []:
        try:
            task = item if isinstance(item, Task) else Task.model_validate(item)
        except Exception:
            continue
        key = (task.kind, task.target.lower())
        if task.kind == "openalex":
            # An alumni search ("University of Maryland" hint) and a topic search for the same
            # company find different people, so both may stay (warm_paths.py adds the first).
            key += (tuple(sorted(h.lower() for h in task.hints)),)
        if key in seen:
            continue
        seen.add(key)
        out.append(task)
    return out[:MAX_TASKS]


async def _run_one(task: Task) -> TaskResult:
    run = _source(task.kind)
    if run is None:
        return TaskResult(task=task, error="SourceNotBuilt")
    try:
        return await run(task)
    except Exception as e:                    # sources shouldn't raise; this is a backstop
        return TaskResult(task=task, error=type(e).__name__)


async def run_tasks(tasks: list[Task]) -> list[TaskResult]:
    """Run all tasks in parallel. Results come back in the same order as the tasks."""
    tasks = parse_tasks(tasks)
    if not tasks:
        return []
    return list(await asyncio.gather(*(_run_one(t) for t in tasks)))
