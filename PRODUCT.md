# <Project name>: product features

Every user-visible behavior of <project name>. Update this file in the same change that changes a behavior.

<!--
HOW TO USE THIS FILE
- Replace every <placeholder> with the project's real content, then delete this comment.
- One numbered section per feature area, in the shape of section 1 below.
- State defaults, limits, and edge cases as rules a reader can test.
- A feature is not done until its section here matches what shipped.
-->

## 1. <First feature>

**<Feature name>** (<how the user triggers it>) does <what it does>, in this order: <step 1>, <step 2>, <step 3>.

- Default: <default value>. Range / limits: <limits>.
- Edge case: <what happens at the boundary>.
- The user then sees *"<exact success message>"* or *"<exact failure message>"*.

## 2. Settings

- Every on/off setting has one named default. Only settings the user changed are stored; the rest follow the default, so a later release can change a default for them.
- Changes save at once, and the user sees *"Saved."*

## 3. Privacy and permissions

- <What leaves the user's machine: ideally "Nothing leaves your computer.">
- Permissions this project needs, and why:
  - `<permission>`: <reason>

## 4. Known gaps

From `uv run python evals/run.py` (`evals/baseline.json`):

- <Gap the evals currently record, or "None recorded yet.">

## 5. Roadmap

Not built yet.

- **<Roadmap item>**: <what it would do, and what it needs before it can start>.

---

## Feature requests

The owner publishes feature requests here and sticks an agent on them. This section is the queue; `HISTORY.md` is where finished work explains itself.

### Format

Copy this block for each request. Write `FR-NNN` in place of the number: the landing step (`scripts/land.py --register`, until the shared `land` takes over that step) allocates the next free number, so no two workstreams claim the same one (development directive 16).

```md
### FR-NNN: <short title>

- **Outcome:** <the user-visible result, in one sentence>
- **Why:** <the problem it solves, with the evidence or report that raised it>
- **Acceptance:**
  - <checkable condition 1>
  - <checkable condition 2>
- **Status:** proposed | in progress | done | dropped
- **Source:** <link or pointer to the originating report, issue, or conversation>
```

### Agent pickup instructions

An agent picking up a feature request:

1. Read this file, `AGENTS.md`, and `HISTORY.md` first.
2. Take the lowest-numbered request with status `proposed`, unless the owner names one.
3. Set its status to `in progress` in the same change that starts the work.
4. Build it end to end: code, tests or evals that fail before and pass after and name the FR (`tests/conformance/test_fr_coverage.py` fails a `done` FR no test or eval names), and the numbered section above updated to describe the shipped behavior.
5. On completion, set the status to `done`, and add the reasoning to `HISTORY.md` — the code carries no comments, so the reasons live there.
6. Push the branch. There is no CI: the pre-push hook is the gate, and it is never skipped. A pushed, green branch is ready to land, and `main` moves only through the shared `land <branch...>`.
7. A request you cannot finish stays `in progress` with one line under it saying what blocks it. Never silently drop one; `dropped` needs the owner's word and a reason.

### Queue

<!-- New feature requests go here, in the format above. -->
