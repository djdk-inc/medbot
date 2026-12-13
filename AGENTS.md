# Project instructions

This file is the agent brief for this repo. It holds the actual rules.
`CLAUDE.md` is a one-line shim pointing here; never put real content in it.

## What this project is

medbot is a personal medical admin bot for one user. Phase 1 finds medical charges paid with a non-FSA card, matches
them to EOBs and receipts in mail, has a blind runtime judge grade each claim draft, asks the user to approve each one,
packages approved claims for the FSA administrator, and watches the administrator's mail to paid. It runs as a CLI
(`uv run medbot run`) on the user's Mac. All personal and medical data lives in the data home outside this
repo (`PRODUCT.md` section 1); tests use synthetic fixtures only. The product truth lives in `PRODUCT.md`; the reasons
behind the code live in `HISTORY.md`.

## Gate

- There is no CI (development directive 25). The pre-push hook is the merge gate.
- `git push` runs `scripts/gate` (`scripts/gate.py --pre-push`) through lefthook's pre-push hook and the shared wrapper `scripts/pre-push`. Every independent step runs at once, over what the push touches.
- Never skip it. The guard denies `--no-verify`, `LEFTHOOK=0`, `core.hooksPath` and force pushes; a skipped gate is a defect.
- `main` moves only through `land <branch...>`, the shared tool from [djdk-inc/development](https://github.com/djdk-inc/development). Never push `main`.
- A pushed, green branch is ready to land.
- A push of only deletes, notes or tags skips the gate. A green push of a clean HEAD writes the gate record
  `<git common dir>/land/gate/<sha>` that `land --auto` reads (`scripts/pre-push`, the same wrapper in every repo).

## Rules

- Read `PRODUCT.md` and `HISTORY.md` before changing behavior.
- Python only, target 3.12 in this template (the Harness pin; the general target is 3.14 — see development directive 05). Fully typed; pyright runs in strict mode. CLIs use Typer.
- Toolchain, one tool per job, no duplicates: uv (env and packages), ruff (lint and format), pyright (types), ast-grep (structural rules in `rules/`, config in `sgconfig.yml`), pytest with pytest-xdist (tests), semgrep (one vendored file, `tools/semgrep.yml`), gitleaks (secrets), pip-audit (runtime dependency CVEs, `scripts/audit.py`), zizmor (workflow security), lefthook (hooks, `lefthook.toml`). Every tool lives in `.venv/bin`; nothing is installed globally. Non-Python binaries are pinned with checksums in `tools/binaries.toml`.
- One config home: `pyproject.toml` holds ruff, pyright and pytest config. One hook file: `lefthook.toml`. Dependencies are locked in `uv.lock`; never edit it by hand.
- Code lives in `src/`, split by language: `src/python/`, `src/ts/`, and so on. `src/` holds code only — config, data, and tests live in their own top-level folders.
- No comments and no docstrings in code (enforced by the ast-grep rule in `rules/no-comments.yml`, with a marked `# exception: <reason>` as the only way out). Names and structure carry the meaning. Reasons go in `HISTORY.md`.
- Data is pointed to, never bundled. Data lives in its own home outside this repo; code references it by pointer (a path or location file). Only code ships in this repo. A default config may ship; the user's own config lives outside the repo and overrides the default.
- Human-edited config is TOML; machine data tables are JSONL; single structured documents stay JSON.
- A change that changes user-visible behavior updates `PRODUCT.md` in the same change.
- Feature requests live in the Feature requests section of `PRODUCT.md`. Pick one up by its number, build it end to end, and mark it done there.
- Tests on fixtures are not enough. A feature is shipped only when its **Live** line in `PRODUCT.md` passes: a read-only run against the user's real logins, portals and data, on the user's machine (`PRODUCT.md` section 12). Never mark a Live line passed from a cloud session or from fixtures.
- Version: the version lives only in `pyproject.toml` (`[project] version`). It moves only at release, through `scripts/release.py` (development directive 14): `--bump minor` (`y`) when the release carries a feature, `--bump patch` (`z`) when it is only fixes. An agent never bumps `x` or names a release; the release script refuses it. Docs- or test-only changes do not bump it.
- Backup is a git commit only, and it counts only when the landing is verified: push, then read the remote HEAD back and confirm it equals the local commit. Never create `.bak` files, `backups/` folders, or archive copies in the working tree.

## Parallel workstreams

Parallel work is the default (development directive 16). Every workstream — a feature, a bug, a fix — runs in its own session, on its own branch, in its own worktree. Two workstreams sharing a tree is a defect, and so is a test run in another workstream's tree or in shared scratch.

```sh
uv run python scripts/worktree.py <name>   # branch work/<name> + worktree ../<repo>-worktrees/<name>, from main
# work and commit inside the worktree; run uv sync && uv run python scripts/setup.py there first
git push -u origin HEAD                    # the pre-push gate runs; a green push is ready to land
land work/a work/b                         # stack ready branches on origin/main, gate the combined tree, fast-forward main
```

- Landing goes through the shared `land` only: it rebases the ready branches onto `origin/main`, runs this repo's own pre-push hook on the combined tree (`git hook run pre-push`, main's ref on stdin), and fast-forwards `main` only when green. A conflicting or red branch is ejected and the rest land. A conflict goes back to the owning workstream — never resolve it by taking another workstream's files.
- `scripts/land.py` is superseded by the shared `land`. It stays only for `--register <file>`, which inserts a workstream's register row into `PRODUCT.md`, until a follow-up moves that step into `land`.
- FR numbers and version bumps are allocated at landing, never claimed mid-flight. The workstream carries its register row in a file with `FR-NNN` where the number goes; the landing step assigns the next number and inserts the row under `### Queue` in `PRODUCT.md`.
- The guard denies pushing `main` directly; `land` is the sanctioned path to `main`.

## Environment

A Claude Code session here runs with no permission prompts. That holds when:

- `.claude/settings.json` is committed: toolchain hosts allowed, local port binding on (the gate's server tests bind `127.0.0.1`), `gh` run outside the sandbox, and the guard hook that denies pushes to `main` and skipping the gate.
- The SessionStart hook has run `uv sync` and `scripts/setup.py` on every session start, so every tool is in `.venv/bin` and the pre-push gate is installed (under 1 s when it already is).
- Every tool works inside the sandbox. Tools that would write to the home folder keep their state in `work/` (semgrep). Go tools that fetch over TLS on macOS fail certificate checks in the sandbox (`x509 OSStatus -26276`), so they are not used locally; `gh` is the exception and runs outside the sandbox.
- The one-time host steps in README are done.

## Testing

`scripts/gate.py` is the gate, and the pre-push hook runs it. Done means it passes.

```sh
uv sync
uv run python scripts/setup.py
uv run python scripts/gate.py --full      # everything, every independent step at once
uv run python scripts/gate.py             # only what the diff vs origin/main touches (--base REF, --dry-run)
uv run python scripts/gate.py --pre-push  # what the hook runs: the pushed refs on stdin set the base
uv run python scripts/audit.py            # runtime dependency CVEs (a full-gate step)
```

The gate is fast by construction (development directive 23):

- `uv sync --locked` and `scripts/setup.py --binaries` run first. Then every step runs at once: check, lint (ruff check and format), pyright, ast-grep, the conformance suite, the tests, the evals, `uv lock --check`, gitleaks (full history), semgrep, `scripts/audit.py` and zizmor (`--offline`). A failing step fails the gate, and the last line names it. The test files run across one xdist worker per core with `--dist worksteal`, dealt slowest first from `work/test-timings.json` (per test) so each worker starts on one of the longest tests. The full gate's conformance suite runs on two workers with `--dist loadfile`, so the one shared exam run keeps one worker and the other files share the second. In the full gate each writes every node's outcome to `work/gate/<step>-report.json`, tagged with the run's `MEDBOT_GATE_RUN`; the conformance step leaves out `test_fr_acceptance_node_passes`, and the `acceptance` step runs it after them, proving each FR acceptance node id from those reports instead of running it twice, running only node ids no report covers, and failing on a missing or stale report. Files named `perf` or `budget` run alone after, because they measure the machine.
- The base is the remote sha the pre-push hook reads on stdin, or `origin/<default>` for a new branch or no stdin. A remote sha this clone lacks runs everything.
- Test servers bind port 0 or take `free_port()` (`tests/support/ports.py`); a fixed port or a random window fails `tests/conformance/test_ports.py`.
- The gate runs what the diff touches: documents only run nothing; a changed test file runs that file; `evals/` runs the evals; anything else, including any path no rule names, runs everything (fails closed, directive 19). Every run prints `selection: none | partial | full`.
- A full run over `gate.full_seconds` in `budgets.toml` is red, named, never averaged away (directives 13, 20).

## Enforcement

The directives in [djdk-inc/development](https://github.com/djdk-inc/development) are enforced by code wherever code can check them. `enforcement.toml` is the one map from each directive to the hook, rule, script or test that enforces it, or to the reason it is still prose. `tests/conformance/test_enforcement.py` fails the gate when a directive has no entry, a mechanism path is missing, or a prose-only entry gives no reason.

- Claude Code hooks (`.claude/settings.json`, code in `scripts/hooks/`):
  - PreToolUse `guard.py`: denies skipping the git hooks (`--no-verify`, `LEFTHOOK=0`, `core.hooksPath`), any force push, pushing `main` (only `land` moves it), `gh repo delete`, edits on the `main` branch, and edits to a frozen goal checker. Its Bash rules live in `enforcement.toml` under `[[guard.bash]]`, the one deny list. If it cannot read its rules it denies (fails closed).
  - PostToolUse `after_edit.py`: ruff-fixes and formats each edited Python file and runs ast-grep on it; what is left comes back to the session at once.
  - Stop `stop_gate.py`: a turn cannot end with the gate red on the tree's diff, or with the goal named in `work/goal` red or tampered. It holds one round; a second stop is let through so a blocked session can say what it lacks.
  - Stop and PreToolUse (AskUserQuestion) `autonomy hook stop|ask`, from the shared `autonomy` tool (development directive 26). A turn that ends asking approval for work already requested is held once. So is a question answered in development's `autonomy/decisions.toml`. A question that offers a "(Recommended)" option is answered with it. Only a `NEEDS DAVID:` line reaches David. SessionStart installs `land` and `autonomy` when either is missing.
- Goals (development directive 01) point at tests, never at prose: `uv run python scripts/goal.py new <name> --test '<pytest node id>'... --eval '<command>'...` refuses a goal with no `--test` or `--eval`, writes a self-contained checker from `goals/check.template.py` to `~/workspace/goal-checks/<name>-<time>/`, records its sha256, and runs it to prove it red first. The checker runs exactly those node ids (each must report `PASSED <node id>`) and eval commands, plus the definition of done: tree clean, everything pushed, the work branch landed and deleted, and the full gate green on a fresh clone of `main`. Hold the session to it with `/goal`, and `echo <dir> > work/goal` so the Stop hook runs it too.
- FR acceptance is node ids, not prose: each `**Acceptance:**` line in `PRODUCT.md` is one pytest node id (or `evals/run.py`), and `tests/conformance/test_fr_acceptance.py` runs each one as `FR-NN: <line>`, failing any line that is files plus prose.
- Conformance suite (`tests/conformance/`): the enforcement map, the hooks' decisions, gate selection, every ast-grep rule rejecting a canary, every shipped FR's acceptance node ids run and passing, every budget read by a check, one home for the version, budgets and directive map, OS-assigned ports, and a release refusing an `x` bump.

- End-to-end tests that mirror actual user behavior are the tests kept long-term. Unit tests cover non-obvious pure logic only; delete tests that restate config, constants, or library behavior.
- Evals (`evals/`) drive the built project as a user would. Expected values describe correct behavior, so known gaps stay visible in `evals/baseline.json`. A case that regresses fails the gate; when a case starts passing, update the baseline in the same change.
- Every user-reported bug becomes a test or eval case that fails before the fix.
- Test runs never share scratch: `tests/conftest.py` gives every run its own `work/test-tmp/<run>` directory as `TMPDIR` (and as pytest's temp root), removed when the session ends. Tests stage files under `TMPDIR`, never the shared system temp.
- Hostile fixtures for rendered surfaces live in the optional `tests/rendering/` module (marker `rendering`, exercised by `tests/rendering/test_hostile_media.py`): a media server that errors twice then serves, errors forever, lists a file that is absent, serves a zero-byte file, and serves extreme-length text. It runs out of the box; delete the folder and the marker if the project has no rendered surface.

## Releases

Releases are cut locally, in one command. There is no CI.

```sh
uv run python scripts/release.py --bump patch   # fixes only
uv run python scripts/release.py --bump minor   # the release carries a feature
uv run python scripts/release.py --dry-run      # print the plan, change nothing
```

- `scripts/release.py` refuses a dirty tree, a non-`main` branch, or a HEAD that differs from `origin/main`. It bumps the version in `pyproject.toml` (development directive 14: `y` for a feature, `z` for fixes; an agent never bumps `x` or names a release), builds, runs the gate, zips `dist/` into `release/`, commits the bump, tags `v<x.y.z>`, pushes, and publishes the GitHub Release with `gh release create` (`--notes <file>` for notes, generated notes otherwise). The push is verified by reading the remote HEAD back, and the release by reading it back.
- `.github/workflows/ci.yml` is a manual mirror only (`workflow_dispatch`; `gh workflow run ci`). It never runs on push, pull request or schedule, and nothing waits on it (development directive 25). Deleting it changes nothing about how code lands or releases ship.
- Never replace a published release artifact.
