# History

Why this project's code is the way it is. The code has no comments; the reasons live here.

<!--
HOW TO USE THIS FILE
- One section per area of the code, named for the decision, not the date.
- Each section starts with the files it covers, then the reasons: what was tried,
  what broke, and why the current shape won.
- Add a section in the same change that makes a non-obvious decision.
- Facts only: no release notes, no test reports — those live elsewhere.
-->

## medbot phase 1: why it is shaped this way

`src/python/medbot/`, `config/`, `tests/e2e/`, `tests/fixtures/`, `evals/`, `docs/packet/`

- Asked for (2026-12-07): a medical bot connected to mail and calendar that knows the user's insurance, FSA, providers
  and medical records, and fills forms, schedules care, files FSA reimbursements and handles calls and email. The user
  chose "Packet first", then "FSA reimbursements" as phase 1, "Tiered" autonomy (money and calls need their OK),
  "Unclaimed FSA $" as the one metric, "Just me" as scope, and "built with development repo and template-py". The
  packet, its decisions and both review passes are in `docs/packet/`.
- The build was then authorized through the In Flight board with the rule "logins, secrets and money" go to the user
  and everything else is decided with the sensible default. The packet's open questions were settled that way, taking
  the tightening pass's first option each time: approval is a local CLI step per draft (T1.9, T1.11); phase 1 sends no
  email (T1.10); Watch reads status mail only (T1.12); the claim unit is one charge, amount from the EOB, else the
  receipt (T1.8); a date of service outside a claimable plan year is needs-user (T1.13); declined dollars leave the
  metric and needs-user dollars stay in it (T1.19); eligibility follows IRS Publication 502 categories (T1.21).
- Submission stops at a package in `outbox/` because the FSA administrator and its portal were not named, and the
  portal needs the user's login. The metric counts a claim as claimed only when the administrator's own mail confirms
  it (development directive 01: proof comes from the real surface, not a local ledger).
- The pipeline is deterministic code, not a model: parsing reads labeled lines and eligibility reads provider
  categories and keywords. That is cheap and repeatable, and every case it cannot settle becomes needs-user rather than
  a guess (directive 19). A model extractor is the next step once real mail shows what the labels miss.
- The runtime judge is a separate process that receives only `{draft, documents, oracles}` and refuses anything else,
  so it can never see the producer's reasoning (packet EJ.1). The producer classifies by provider category; the judge
  reads the full documents, which is how a dentist's teeth-whitening receipt is caught (EJ.4 test). A judge FAIL goes
  to the user, not back to a redraft: the producer is deterministic, so redrafting would repeat the same draft.
- The judge reuses the producer's line parsers (`extract.py`) and keyword list (`eligibility.py`). A parser bug would
  hit both; the frozen judge fixtures and the eval cases are the guard against it.
- `draft_hash` covers every claim field and each attachment's sha256, so an edit after judging changes the hash and
  `approve` refuses it (E1.1). `charge_id` is a hash of the export file and the transaction id, so re-running over the
  same export never creates a second charge.
- The goal checker was frozen three times, each time with the implementation moved aside so every check was red.
  The first freeze (a22223cfab6573fc) held a wrong E2.1 witness trace that submitted a claim with no approval row. The
  second (0a5fff64129ebcfd) fixed that trace, but the frozen tests still carried `# type: ignore` comments the
  no-comments rule rejects, an unused import and a mutable class attribute; those lint-only fixes changed no
  assertion and made the third freeze (be5865020f53c09a), taken with the FRs set back to in progress.
- FR-1 to FR-10 were numbered directly in this first change: the repo had no other workstream to collide with.
  `tests/e2e/test_fr_register.py` maps each FR to the tests that prove it, because the frozen tests name FRs in
  lowercase function names that the FR-coverage check does not read.
- `medbot cleanse` and `tests/conformance/test_clean_separation.py` are directive 15's audit: SSNs, Luhn-valid card
  numbers, personal email addresses and the profile's own names, over the tree and the full history. Its canary file is
  excluded from the scan by name in `config/cleanse.toml`.
- The cloud session that built phase 1 could not create this repo: every create route was refused (template generate
  403 at the session proxy, org create 404 because djdk-inc is a user account, user create 403 for the GitHub App).
  The work waited as a git bundle on a headless side branch until the user created the empty repo on 2026-12-08;
  main was pushed from the bundle's template-py start, and phase 1 landed on top of it through `land`.
- The first `land` went red: the history scan reads every ref, and GitHub's Dependabot branches on the new repo quote
  a `@github.com` service address in their release notes. `github.com` joined the allowed email domains in
  `config/cleanse.toml`: GitHub's own addresses are never the user's personal data, and bot branches arrive unasked.

## Isolated parallel execution

`scripts/worktree.py`, `scripts/land.py`

- Development directive 16, written after a day of parallel Stylist work ran in one shared tree (2026-12-03): a PRODUCT.md register row was clobbered, a merge-conflict marker was committed, FR numbers collided, agents staged each other's files, and one workstream's uncommitted changes broke another's test runs.
- Each workstream gets its own session, branch (`work/<name>`), and worktree (`../<repo>-worktrees/<name>`). Landing is one sequential step: lock, rebase onto `main`, fast-forward, gate once on the merged result, push only on green. FR numbers are allocated by the landing step from an `FR-NNN` placeholder, so a number exists exactly once.

## Local releases

`scripts/release.py`, `.github/workflows/ci.yml`

- A release path that depends on a single external CI is a single point of failure: on 2026-12-03 a GitHub billing flag froze a full day of finished Stylist work at the old build. Releases are therefore cut locally — bump, build, gate, tag, push, `gh release create` — and the workflow is kept only as a manual mirror that re-runs the gate.

## Per-run test scratch and hostile fixtures

`tests/conftest.py`, `tests/rendering/hostile_media.py`, `tests/rendering/test_hostile_media.py`

- The same 2026-12-03 run filled the shared 512 MB `/tmp` until test failures were disk failures, not code failures. Every pytest run now gets its own `work/test-tmp/<run>` as `TMPDIR`, removed at session end.
- The hostile fixtures exist because the day's visible defects passed every structural test: the tests asserted boxes, never that media paints or fails the way real media fails. They live in an optional module (`tests/rendering/`, marker `rendering`) because not every Python project renders a surface; projects that do keep them, projects that don't delete the folder and the marker.

## Zero-prompt environment

`.claude/settings.json`, `scripts/setup.py`, `scripts/audit.py`, `tools/binaries.toml`, `lefthook.toml`, `.github/workflows/ci.yml`

- The goal is that an agent session finishes requested work with no permission prompts. Every fix below comes from running the gate inside Claude Code's macOS sandbox (2026-12-02) and recording what failed.
- `uv tool install lefthook` writes `~/.local/share/uv`, which the sandbox can't write. lefthook is now a dev dependency, so `uv sync` puts it in `.venv/bin`.
- gitleaks and trivy were "put on PATH" by hand, so a fresh session failed its first commit. `scripts/setup.py` now downloads gitleaks from its GitHub release with `curl`, checks the published sha256, and installs it into `.venv/bin`. The versions live in `tools/binaries.toml`. `curl` uses file-based CA certificates, so it works in the sandbox.
- trivy is gone. On macOS it verifies TLS through the system keychain, which the sandbox blocks (`x509: OSStatus -26276`), and it reads `~/.docker/config.json` credential helpers, which fail too. pip-audit does the same job for a uv project, runs in Python, and works in the sandbox. It audits only runtime dependencies (`uv export --no-dev`): the dev tools carry their own transitive CVEs (semgrep's opentelemetry pins, for example), which don't ship.
- semgrep writes `~/.semgrep` on every run. `SEMGREP_SETTINGS_FILE`, `SEMGREP_LOG_FILE` and `SEMGREP_VERSION_CACHE_PATH` point it at `work/semgrep/`, set in `.claude/settings.json` and in `scripts/gate.py`'s step environment.
- `gh` is listed in `sandbox.excludedCommands`. It fails the same keychain TLS check inside the sandbox, and its allow rules keep it prompt-free outside.
- CI never passed before this change: `aquasecurity/trivy-action@0.28.0` doesn't exist (the tag is `v0.28.0`). `gitleaks/gitleaks-action` also needs a paid license key on organization accounts. CI now runs the same `scripts/setup.py` and binaries as local hooks. Actions are pinned to commit SHAs, the token is read-only, and checkout doesn't persist credentials, so zizmor reports no findings.
- Pushing workflow files with a `gh` OAuth token needs the `workflow` scope; the template's first push lacked it. README lists `gh auth refresh -s workflow` as a one-time host step. Pushing through a git credential that already has the scope works as is.
- The pre-push gates for lockfile and workflow changes used `git diff @{push}`. On a branch's first push `@{push}` doesn't resolve, the diff prints nothing, and the gate passed without running. They now use lefthook's `glob` on its own push-file list.

## Directive enforcement and the fast gate

`enforcement.toml`, `budgets.toml`, `scripts/gate.py`, `scripts/land.py`, `scripts/goal.py`, `goals/check.template.py`, `scripts/hooks/`, `tests/conformance/`, `tests/support/ports.py`, `tests/conftest.py`, `lefthook.toml`, `.github/workflows/ci.yml`, `.claude/settings.json`

- The directives were prose that the template mostly followed but did not check: the gate ran every step one after another, CI and pre-push ran the whole suite on every change, AGENTS.md told agents to bump the major version (against directive 14), and nothing failed when a directive had no enforcement at all. Development directive 03 says prose graduates to code once it is checkable; `enforcement.toml` makes that graduation visible and the conformance suite makes a missing mapping a red gate.
- The gate follows development directive 23 (2026-12-03), whose ground was four finished Stylist FRs waiting on 12-minute serial landings. Steps run concurrently, test files run slowest first across one worker per core, and selection is by path rules over the diff, not an import graph, because end-to-end tests drive a built app and import none of the code they cover. Any path no rule names runs the full suite, so a new kind of file can never skip the gate (directive 19). Measured on this template: the serial gate took 4s, the concurrent full gate 3s.
- Landing is batched: ready branches stack on `main` and one gate runs on the merged tree, because a branch's own green run proves it only against the `main` it was cut from (directive 23).
- The hooks live in the project, not in Harness, because they call this project's own gate and rules; Harness keeps the cross-project loops (scorecard, steward). The guard fails closed: a guard that cannot read its rules denies the call instead of letting it through.
- Goal checkers are written as self-contained files with their configuration embedded, so freezing the file freezes everything it checks; a checker that imported a library from the repo could change under it.
- The pre-push zizmor job runs `--offline`: hooks make no network calls (Harness shift-left rule), and the online audits failed with a 401 in a proxied session, blocking every push that touched a workflow. The online audit is not run anywhere since CI was dropped (see No CI below).

## Tests drop git's repository environment

`tests/conftest.py`, `tests/conformance/test_hooks.py`

- Git runs hooks with repository variables set: a `git push` from a linked worktree exports `GIT_DIR=<repo>/.git/worktrees/<name>` to pre-push, and commit hooks also get `GIT_INDEX_FILE`. The gate inherits them, and so does every test. Tests that `git init` a temporary repo then re-initialised the real repository instead (2026-12-05): `core.bare` became `true` in the shared config, every test commit (`start`) landed on the branch being pushed, and `.git/info/exclude` was missing from the temporary repo, so three hook tests failed only under `git push`. The same gate run by hand was green, and the branch was pushed with `--no-verify`, carrying nine empty commits.
- `tests/conftest.py` removes every name `git rev-parse --local-env-vars` prints before any test runs: git's own list of variables that point at one repository (the set it clears when it enters a submodule). A hand-kept list would miss variables that newer git versions add. Clearing them in the gate instead would leave `pytest` run from any other hook exposed.
- `test_tests_ignore_the_git_environment_of_the_hook_running_them` runs the hook tests in a child pytest with a linked worktree's variables set, then checks that worktree's branch and `core.bare` are untouched.

## No CI: the pre-push hook is the merge gate

`lefthook.toml`, `scripts/pre-push`, `scripts/gate`, `scripts/gate.py`, `scripts/setup.py`, `enforcement.toml`, `.claude/settings.json`, `.github/workflows/ci.yml`, `tests/conformance/test_no_ci.py`

- Development directive 25 (2026-12-06): there is one environment, and every tool runs on the Mac or a session VM, so a remote CI run only repeated a check the pusher had already run. The pre-push hook is the gate; a pushed branch has passed it, and `main` moves only through the shared `land`, which runs the same hook on the combined tree with main's ref on stdin.
- The hook is one lefthook job that runs `scripts/gate.py --pre-push`, not one job per tool. Selection (directive 23) is then one decision over the pushed diff, read from the hook's stdin: the remote sha, or `origin/<default>` for a new branch. Every step the manual `ci.yml` lists (sync, setup, gate, `uv lock --check`, gitleaks, semgrep, `scripts/audit.py`, zizmor) is a step of the full plan, and the steps run concurrently, so the last line names a failing step.
- The job runs through `uv run --frozen`, not `.venv/bin/python`: `land` gates in a scratch worktree that has no `.venv` on its first landing. Steps call `uv run --frozen` so no step relocks `uv.lock` while `uv lock --check` reads it; `uv sync --locked` runs first and fails on a stale lock.
- `scripts/setup.py --binaries` installs the pinned binaries without `lefthook install`, which would rewrite the hook script git is running.
- The conformance suite now runs across xdist workers too: 7.1 s serial, 3.6 s with `-n auto`, and it is the longest step after semgrep.
- The tests step runs serially (2026-12-06, quiet machine, load 7): its three files took 1.2 s in one process and 2.5 s with `-n auto --dist loadfile`, which spends more starting workers than it saves. The conformance suite stays on xdist: 3.4 s against 5.8 s serial. Neither is on the critical path; semgrep and the conformance suite are (about 6 s). A project whose test files outgrow one process puts `-n auto --dist loadfile` back.
- gitleaks scans the full history on every full run (0.6 s here), as CI did. zizmor stays `--offline`: the online audits returned 401 through the sandbox's proxy, so they are not run at all now.
- The settings deny list duplicated the guard's rules; the guard (`enforcement.toml`) is now the one list, and it adds what directive 25 asks: `--no-verify` anywhere, `core.hookspath` in any case, and any force push.
- The lefthook job runs `scripts/pre-push`, the shared wrapper that is byte-identical in every repo, and it runs `scripts/gate` (`scripts/gate.py --pre-push`). The wrapper, not the gate, passes a push of only deletes, notes or tags without gating, and on green over a clean HEAD writes `<git common dir>/land/gate/<sha>`, the record `land --auto` reads. An earlier draft did both inside `gate.py`; one shared wrapper keeps the record format the same across repos.
- `scripts/land.py` stays for its `--register` step until the shared `land` takes it over; it still pushes `main` from inside its own process, and the pre-push gate runs on that push instead of refusing it.

## HISTORY.md merges by union (2026-12-07)

`.gitattributes`

- Every change appends a section here, so whenever one in-flight branch landed, the next conflicted in this file and `land` ejected it; force push is denied, so the fix was a rebase under a new branch name. `HISTORY.md merge=union` keeps both sides' lines (development directive 25); two sections appended at once may lose the blank line between them.

## Sessions settle questions instead of asking (2026-12-07)

`.claude/settings.json`, `enforcement.toml`, `tests/conformance/test_autonomy_hooks.py`

- Development directive 26 came from mining every session transcript on the Mac (2026-11-10 to 2026-12-07). There were 754 interrupts over 1,431 human turns. 129 turns ended "Should I push / merge / land?" for work already requested. 31 of 41 questions with a "(Recommended)" option were answered by taking it or moving on.
- The hooks call the shared `autonomy` tool from djdk-inc/development, not a copy in this repo. The weekly miner updates the settled answers there, and every repo reads the same ledger.
- SessionStart installs `land` and `autonomy` with `uv tool install` when either is missing. Before this, `land` was named as the path to `main` here but was not on PATH on the Mac.

## Commands end with one JSON line; --json drops the human lines (2026-12-11)

`src/python/medbot/cli.py`, `PRODUCT.md`

- `run`, `pending` and `check` all print their human lines first and one JSON line last, so a script reads the last line of any command the same way (`tests/support/medhome.py` `last_json`). `--json` on `pending` and `check` prints only that line.
- Found while driving the CLI by hand before the first release: `medbot pending` without `--json` printed JSON too, which read like a bug. It is the same contract as `run`; PRODUCT.md now says so instead of the code changing.

## A release bump relocks and commits uv.lock (2026-12-11)

`scripts/release.py`, `tests/conformance/test_versioning.py`

- `uv.lock` records the project's own version, so bumping `pyproject.toml` changes the lock too. The first real release here (v0.1.1) committed only `pyproject.toml`; the build's `uv run` then rewrote `uv.lock`, the pushed tree failed `uv lock --check`, and the pre-push gate refused the push to `main`.
- `bump_version` writes the version to `pyproject.toml` and to the project's own `[[package]]` entry in `uv.lock`, and returns both paths, which the release commit stages. It edits the lock line rather than running `uv lock`: an offline relock needs cached package metadata, so it failed in `land`'s scratch tree on a fresh cache; the gate's `uv lock --check` still proves the edited lock matches. The test bumps a throwaway clone and asserts nothing the bump changed is left unstaged.

## FR acceptance and goals point at tests, not prose (2026-12-11)

`PRODUCT.md`, `tests/conformance/test_fr_acceptance.py`, `tests/e2e/test_fr_register.py` (removed), `goals/fsa-phase1.toml`, `scripts/goal.py`, `goals/check.template.py`, `AGENTS.md`

- David, 2026-12-11: "the goals are prose based when they should be basically just pointing to a python test that encapsulates the problem (use evals or tests)". FR acceptance read like `tests/e2e/test_fsa_flow.py` (fr5): a file plus a parenthesised gloss that no tool could run, so "done" rested on a reader matching prose to test names.
- Each acceptance line in `PRODUCT.md` is now one pytest node id, or `evals/run.py` for FR-3. `tests/conformance/test_fr_acceptance.py` parametrizes over those lines with ids `FR-NN: <line>`, runs each node id in its own pytest and requires `PASSED <node id>`, runs the eval, and fails any line that is not a node id. It invokes the existing tests rather than restating them.
- It was committed red first: on the old lines every FR case failed with "names files plus prose". The pre-push gate refused that push (gate RED, conformance), as it should; the red commit reached the remote only as history under the green one, since skipping the gate is denied.
- `tests/e2e/test_fr_register.py` kept its own FR-to-test map; with the node ids in `PRODUCT.md` that was a second home for the same set (directive 11), so it is gone. `tests/conformance/test_fr_coverage.py` only checked that some test file contained the string `FR-N`, which that map supplied; the acceptance test is the stronger check of the same thing (every shipped FR, fenced examples skipped), so it replaces it in `enforcement.toml`.
- `goals/fsa-phase1.toml` dropped its prose `outcome` paragraph and `outcomes = ["FR-1", ...]`; its outcome is the node ids and the eval. `scripts/goal.py new` replaces `--outcome '<command>'` with `--test <node id>` and `--eval '<command>'`, and refuses a goal with neither; the checker runs exactly those plus the definition-of-done checks.
- Proving the new flags found every rendered checker crashing with `NameError: json`: `render` wrote `json.loads(...)` into a template that does not import `json`, so "red first" was the crash, not the outcome. The config is now written as a Python literal.

## medbot init builds the data home, not the user (2026-12-11)

`src/python/medbot/cli.py`, `src/python/medbot/home.py`, `tests/e2e/test_init.py`

- After phase 1 landed, no data home existed on the Mac, so medbot had never run on real data. Building it by hand meant reading PRODUCT.md section 1 for five paths. `medbot init` makes the skeleton from `docs/profile.example.toml` and prints what is left, all of it the user's: their own profile values, card exports, and the Gmail token (a login and a secret, so medbot never writes one).
- It refuses a home that already has `profile.toml` instead of merging, so a second run can never overwrite edited values. `home_root()` is the path half of `resolve_home()`, so `init` honours `MEDBOT_HOME` and `data_home` the same way every other command does.

## medbot phase 2: care beyond FSA (FR-11..FR-17)

`src/python/medbot/{effects,mailbox,gcalendar,outbox,history,sheet,cadence,booking,portal,providers,directory,pickups,dryrun}.py`, `tests/phase2/`, `exam.py`, `examkit.py`, `samples.jsonl`, `fixtures.sh`

- Asked for (2026-12-11): rescheduling, follow-up cadences (dental cleaning every few months), whether a provider offers a service, in-network status, a medical history Google Sheet, patient portal read and send (providers answer through portals, not email), and prescription pickup. `packet.md` holds FR-11..FR-17 and 44 oracles in `samples.jsonl`; `exam.py run` grades them and `tests/conformance/test_fr_acceptance.py` runs each `exam.py::ON` acceptance line.
- The oracles were sharpened against read-only traces of the user's real mail, calendar, a Tebra portal and a Walgreens account; nothing was written. Portal mail arrives as contentless notifications, often through iCloud Hide My Email relays, so `mailbox.py` decodes a relay address back to the sender's domain and portal notifications are marked waiting instead of parsed. Real data stays out of the repo; fixtures are synthetic and `config/cleanse.toml` allows only the synthetic relay pattern.
- Every write is an effect with a stable id (`effects.py`), so a rerun returns AlreadyApplied, never a second hold, draft or sheet row. Booking and portal sends stop at a draft in the outbox until approved; medbot never emails, phones or invites a provider.
- Google auth: a token file under `secrets/` wins; otherwise `[google] auth = "gcloud"` in `profile.toml` uses `gcloud auth application-default print-access-token`. The user chose gcloud (2026-12-11). Portal sessions are to come from the user's signed-in Chrome; until that is wired the live portal returns Failed.
- `medbot init` (FR-21, prepare = yes) was merged as the recommended default under the "logins, secrets and money" rule.
- `examkit.py` copies the repo once per oracle. The first version copied `work/` (pytest's basetemp, `tests/conftest.py`) and built a venv into every copy and never removed them, which filled the disk (~200 GB). Copies now skip `work/` and `dist/`, reuse the running venv (`UV_PROJECT_ENVIRONMENT`, `UV_NO_SYNC`) and are removed at exit; a 44/44 run now leaves no copy behind.
- `test_fr_acceptance.py` runs the exam once per pytest run, shared across xdist workers through a lock in `work/exam/`. Each worker running its own exam took the gate to 92 s against the 60 s budget in `budgets.toml`; one shared run takes it to 24 s.

## The history sheet id is a user setting (2026-12-12)

`src/python/medbot/sheet.py`, `src/python/medbot/history.py`, `config/default.toml`

- The live sheet read `history_sheet_id` from config, but no shipped config, example or doc named it, so `history add`
  failed with a bare `MedbotError` and nothing said what to set. The id is the user's own sheet, so it stays in the user
  config, outside the repo; `config/default.toml` ships the key empty so it is discoverable.
- The check stays in `LiveSheet.call`, after the Google token is resolved, so a missing login is still reported first
  (exam oracle O27).

## A directory that isn't JSON is unknown (2026-12-12)

`src/python/medbot/directory.py`

- `PublicDirectory` parsed every directory response as JSON, so an insurer's HTML search page stopped `provider-check`
  with a traceback. Reading a provider name off an HTML page could not tell in-network from out-of-network, so a page
  that isn't JSON gives `unknown`, the default the product already promises, and the source is still named.

## Network status from public FHIR directories and HTML result cards (2026-12-13)

`src/python/medbot/directory.py`, `config/directories.toml`, `tests/fixtures/directory/`

- The insurer was not known yet, so the reader had to work across insurers. Every major US insurer publishes a public
  provider directory in one shape, Da Vinci Plan-Net FHIR, under the CMS interoperability rule; Cigna's and Kaiser's
  answered with no sign-in on 2026-12-13 and carry commercial networks too. Their find-a-doctor web pages mostly render
  results with scripts, so a plain read sees no result. FHIR is the primary path; HTML result cards are a careful
  second.
- In-network needs the plan's network, because one practitioner sits in many networks of one insurer. Without it the
  answer stays `unknown`, never a guess from being listed at all.
- `out_of_network` is given only when the plan's network is known to the directory (an `Organization` search or an
  inline reference) and none of the provider's current roles carry it, so a misspelled network name reads `unknown`,
  not out of network.
- HTML: a badge counts only inside the provider's own result card. A badge on a sibling result, a page banner, a
  hedge or a question is `unknown`, because a wrong in-network answer costs the user money and `unknown` costs a call.
- `config/directories.toml` lists only directories checked to answer publicly. UnitedHealthcare's and Humana's public
  endpoints did not answer a browser read from the cloud that day, so they are not listed.
- Clean room (2026-12-13, 30 random cases from a blind case writer, a fresh executor, a blind judge): fixed a
  multi-word family name searched by its first word, an unreachable FHIR directory read as `unknown` instead of a
  Failed receipt, and `/metadata` detection that never ran. Two matching practitioners where one lists no network stay
  `unknown`: medbot can't tell which one the user means.
- Recorded pages are trimmed to the fields the reader uses. Cases built around a recorded resource (a second network,
  a second practitioner) say so in `cases.json`.

## Read-only mode skips writes at the point of writing (2026-12-12)

`src/python/medbot/readonly.py` and every module that writes

- The owner asked (2026-12-12) for acceptance against real logins, portals and data that executes nothing. A flag
  checked only at the command layer would miss writes buried in shared helpers (`append_jsonl`, `ledger.append`, the
  judge record, approval files), so each write site asks `readonly.allow(kind, target)` and records what it would have
  done instead. Live and recorded stand-ins are guarded alike, so tests prove the live path's behavior on files.
- `pipeline.run` keeps the new rows in memory in read-only mode, because it otherwise re-reads the ledger it was not
  allowed to write, and the summary would come out empty.
- The flag is an environment variable so the judge subprocess and any child process inherit it.

## The dry run reads the data home and names what it could not reach (2026-12-12)

`src/python/medbot/dryrun.py`

- A dry run that needed `--mail` and quietly skipped the live portal could not be the read-only check against real
  data the owner asked for (2026-12-12). It now defaults to the home mailbox and the home's `cadences.jsonl`, and tries
  the live portal. What it cannot reach is printed as `blocked` with the reason, because a silent skip reads as
  "nothing to do".

## Lane B: visits done by time, open slots, unclear providers, a self-hydrating history (FR-27, FR-28, FR-30, FR-34) (2026-12-12)

`src/python/medbot/{visits,slots,historysync,cloudrun,gcalendar,cadence,booking,providers,sheet,history,home,cleanse}.py`, `tests/phase2/test_{visits,slots,history_sync,providers}.py`

- The workflow workshop (2026-12-12) found proof that a visit happened too hard to get, so a confirmed appointment
  counts as done once its end date is before today. Because that can be wrong, `visit undo` revokes everything that
  followed (done mark, history row, moved due date), each as its own traced effect, and queues a booking draft. The
  revocations live in the trace so `next-due` and `due` stay derived from the calendar, not from a second copy of the
  cadences: a revoked event id never counts again.
- Booking and rescheduling pick from open slots. `--at` must be the start of an offered slot that is free on the
  calendar, refused before any write and failing closed when no slots file exists (directive 19). The clean-room run
  found holds were zero-length and blocked nothing, so a hold now spans its slot.
- FR-30's "unclear" needs a rule a reader can check, not a model call: sentences that name the service are read for
  negation first, then hedging; a page that never names it is a clear no only when it lists its services. Clean-room
  probing added the missed negations ("isn't", "unavailable", "never"), hedges, and reading visible text only.
- `history sync` merges calendar, EOB mail, visit mail and a Drive folder; one record per (kind, date, provider with
  case and spacing ignored), and its record id is shared with `visit sync`, so the two never write one visit twice.
  It runs on its own as a Cloud Run job started by Cloud Scheduler in `djdk-inc`, rendered from `[history_sync]` in
  `config/default.toml`, because the Mac is scarce (directive 33) and launchd would tie it to one machine. On Cloud
  Run Google auth comes from the metadata server (`MEDBOT_GOOGLE_AUTH=metadata`) and the sheet id from
  `MEDBOT_HISTORY_SHEET_ID`. The container has no mailbox, so mail reports `blocked` there until Gmail is read
  directly; deploying is the user's step.
- The full gate on main was red: the clean-separation scan read a diff's `index <hash>..<hash> 100644` line in an
  already-landed commit as a Luhn-valid card number. History scanning now skips git index lines; the service account
  domain is allowed.
## The live check is one registry of read steps (2026-12-12)

`src/python/medbot/live.py`, `tests/e2e/test_live_check.py`, `tests/conformance/test_live_registry.py`

- The owner asked (2026-12-12) for a nightly check against real logins, portals and data that executes nothing. Each
  FR registers one read step in `live.REGISTRY`, so lanes building other FRs add theirs beside their code, and a
  conformance test fails a done FR with neither a step nor a reason in `live.NOT_READ`: an unregistered feature would
  otherwise read as never failing (directive 19).
- `live-check` forces `MEDBOT_READ_ONLY=1` itself instead of trusting the environment, and fails a feature whose step
  asked to write, naming the write, because a read step that writes is a bug even when the write was refused.
- A missing login is caught per step, so one `NEEDS DAVID` line never hides the other features' results.
- Lane B landed first; its done FRs (FR-27, FR-28, FR-30, FR-34) got read steps at the rebase, which is the
  conformance test doing its job.
- A run on `--fixtures` reports `fixture_pass`, never `pass`, and nothing writes the **Live** lines in `PRODUCT.md`:
  only the user's Mac run can say a feature passed live (section 12).
- The nightly run belongs on the user's Mac (directive 33's exception: real logins and signed-in Chrome), as a command
  of the single root app (directive 32). Wiring the schedule is a Mac step, so no launchd or cron file ships here.

## Lane A: reconciled charges, PDF and scanned EOBs, two claims, and a throwaway sandbox (FR-23..FR-26, 2026-12-12)

`src/python/medbot/{reconcile,sources,extract,pipeline,judge,oracles,ledger,approvals,payers,gmail,attachments,sandbox,sandbox_worker,sandbox_cloud}.py`, `tests/e2e/test_{reconcile,attachments,claims,sandbox}.py`

- Asked for at the workflow workshop (2026-12-12) so W1 runs end to end: a payment can show up as a card row, an
  email receipt or both, EOBs arrive as PDFs and scans, and the user owes both an insurance claim and an FSA claim.
- **One charge per payment (FR-23).** A card row's id no longer includes the export's file name, so a renamed or
  overlapping export cannot create a second charge. Email receipts are charges too; a receipt and a card row merge when
  amount and merchant (processor prefixes like `SQ *` stripped, profile aliases applied) agree within 3 days. Matching
  is one-to-one, closest date first. Known ledger candidates are anchors, so a card row arriving after its receipt
  reuses the receipt's charge instead of adding a second candidate. Existing data homes get new card-row ids; the
  anchor maps them back to the old candidate when amount, merchant and date agree.
- **Attachments are opened only in the sandbox (FR-24, FR-26).** `gmail-sync` fetches each attachment once, with the
  new message, by GET only, and keeps the bytes under `mail/attachments/`. A run reads them through `sandbox.py`: a
  fresh temp dir per job, a separate worker process whose sockets are refused except to a per-job allowlisting proxy
  (attachments get no network at all), JSON back, the dir removed after. Each job is logged in
  `runs/<run>/sandbox.jsonl`. OCR is rapidocr-onnxruntime: a pip dependency with bundled models, so it installs
  through `uv.lock` on the Mac and in the cloud alike, where tesseract would need a system package outside the
  toolchain. OCR drops spaces ("Date ofservice:"), so the label patterns allow optional whitespace. OCR also splits the
  provider line; the parser keeps every reading (the label's value, then with each following unlabeled line, up to
  three lines) and a document names a provider when any reading matches, since joining greedily would glue on the
  address lines receipts print under the name. An unreadable
  attachment makes the charge needs-user, naming the file, never a guessed amount.
- **Insurance and FSA (FR-25).** An EOB that says the provider did not bill insurance yields two drafts, insurance
  for the amount billed and FSA for the patient responsibility, each judged and approved on its own; absent that line
  the provider is taken to have billed (the old one-claim behavior). `claim_kind` is part of the draft hash, E2.1 and
  the Metric count claims per kind, and only FSA claims leave Unclaimed FSA $. `medbot submit` goes through one adapter
  per payer; the recorded backend stands in for tests, and the live submit stays the user's step (it needs their login).
- **Cloud sandbox.** `sandbox_cloud.render` defines the Cloud Run job in project djdk-inc: all egress through the VPC,
  deny-all egress except to a Secure Web Proxy whose allowlist holds the one site. Deploying it needs GCP credentials,
  so it is the owner's step; the test reads the rendered config.
- The test step of the gate runs on xdist (`-n auto --dist loadfile`): the new end-to-end files pushed the
  single-process run to 61 s, over `gate.full_seconds`; with xdist the full gate is 34 s.
- The FR-10 history scan read git's `index <hash>..<hash> 100644` diff lines as card numbers whenever a 7-digit
  abbreviated hash and the file mode passed Luhn, which depends on the clone. Lane B landed the fix first; lane A keeps
  its test (`test_fr10_git_diff_index_lines_in_history_are_not_card_numbers`).
- The live check (FR-22) has a read step for each of FR-23 to FR-26: reconciliation over the home's charges and mail,
  each mail attachment read through the sandbox, a payer adapter for every pending draft, and one empty sandbox job
  that must leave no directory behind.
- With FR-23 to FR-26 counted as done, `tests/conformance/test_fr_acceptance.py` spawned one pytest per node id and
  took the full gate to 69 s. It now runs every acceptance node id in one shared pytest run per session (`-n auto`,
  shared across xdist workers through a lock in `work/acceptance/`, the same way the exam is shared), and each case
  asserts its node id passed. A mutant in `sandbox_cloud.py` still fails exactly its FR-26 case. The FR-25 and FR-26
  tests build each identical home once per session and copy it per test. The full gate is 55 s.
- `gate.full_seconds` is 90 s, up from 60 s, by David's decision (2026-12-13). The 55 s above was measured on the Mac;
  on a 4-core cloud VM main's own full gate takes 70.5 s and lane C's takes 69-74 s, so every cloud push and land
  failed the budget with all other steps green.
- Round 2 of FR-5 and FR-6 (2026-12-13) took the cloud VM's full gate to 126-150 s. The conformance step re-ran all
  171 acceptance node ids, nearly all the same tests the tests step ran, concurrently and on the same 4 cores, and
  `--dist loadfile` left `test_fsa_flow.py` (about 60 s of tests) as one worker's serial chain. Now no test runs twice:
  the tests and conformance steps write each node's outcome to `work/gate/<step>-report.json` (`tests/conftest.py`),
  and an `acceptance` step after them proves every acceptance node id from those reports; a node no report covers still
  runs, and a missing report or one from another run (`MEDBOT_GATE_RUN`, a fresh id per gate) fails closed. The tests
  step uses `--dist worksteal`: the per-file built-home caches are per process, so a worker that steals a test builds
  its own copy. The full gate is about 71 s here.
## Lane C: portal list, Walgreens status, pickup nudge, refill loop (FR-29, FR-31, FR-32, FR-33) (2026-12-12)

`config/portals.toml`, `src/python/medbot/portal.py`, `src/python/medbot/rx.py`, `src/python/medbot/cadence.py`,
`src/python/medbot/report.py`, `tests/phase2/test_portal_list.py`, `tests/phase2/test_rx.py`, `tests/phase2/test_refill.py`

- Asked for in the workflow workshop (2026-12-12) and built as lane C. Every FR was pinned to red tests before any code.
- **Portal list (FR-29).** Only Tebra is wired, but providers keep naming other portals. A shipped list with a state per
  portal (`active` or `planned`) makes "listed, not built yet" a stop that changes nothing, instead of a half-working
  sync. A provider's portal that is on no list is added to the data home's `portals.toml`, not to the repo, because the
  provider list is the user's data (directive 15).
- **Walgreens has no prescription status API (FR-31).** Research on 2026-12-12: the Walgreens developer portal's Rx API
  (Refill and Transfer) only returns a checkout `landingUrl` and a callback saying how checkout ended (`done`,
  `cancel`, `error`); it reports nothing on fill status, and it needs an API key and affiliate id. The portal's other
  products are photo, offers and rewards. Status reaches the patient through the Walgreens app, the website, and SMS,
  email or push notifications. Sources: https://developer.walgreens.com/api/rx/rest, https://developer.walgreens.com,
  https://apis.io/apis/walgreens/walgreens-refills-api/ (unofficial catalog, may be stale). The current API version
  was not confirmed (docs are undated). So the live backend is the Walgreens app on the user's phone, a Mac-only step:
  the status interface, a recorded-fixture backend and the app adapter stub are built; the stub prints a Failed receipt
  until the phone step is wired.
- **Nudge, not message (FR-32).** A refill ready longer than `ready_nudge_days` (default 2) shows one line in the report
  and the due list, deduped by prescription. It sends nothing, because the reminder is for the user, not the pharmacy.
- **Refill loop (FR-33).** The trace is the loop's memory: the cycle is keyed by its due date (last fill plus days
  supply, where the last fill moves to the pickup date once a cycle closes), and each step (drafted, at pharmacy, ready,
  closed) is an effect, so a rerun adds nothing. A status dated before the cycle's due date belongs to the previous fill
  and is ignored. The request to the prescriber is a portal draft that waits for `medbot portal approve`, so nothing
  reaches a provider without approval.
- Landing was blocked (2026-12-13): on the 4-core cloud VM the full gate takes 70.5 s on main alone and 71–74 s
  with lane C, over the 60 s `gate.full_seconds` budget. The conformance FR-acceptance run re-runs every acceptance
  node id that the tests step already runs, and the VM is CPU-bound. The budget is a decision, not a knob, so lane C
  waits rather than raising it. The FRs stay open until the branch lands.
- The clean-room passes (three rounds, fresh agents given only the FR text and CLI help) found: a rerun after a
  status change that added steps, repeated refill rows running two loops, a nudge dated from a ready read before an
  earlier pickup, a status history that closed only one cycle, read-only refill looping on one cycle, case-sensitive
  portal names, and tracebacks on malformed files. Each became a failing test first.
- `live.py` now registers read steps for FR-29, FR-31, FR-32 and FR-33, and FR-14's live read opens only the portals
  the list marks active.
- Marking FR-29 and FR-31 to FR-33 done turned `test_fr_acceptance.py` red on 23 lines that pass: most lane C
  acceptance tests are parametrized, pytest prints them as `PASSED node[case]`, and the runner counted only exact
  `PASSED node` lines. A node now passes when its cases passed and none failed or errored
  (`test_a_parametrized_node_passes_only_when_every_case_passes`). The status edit landed red because a PRODUCT.md-only
  diff runs no gate steps (directive 23).

## Every dependency comes from one approved set (FR-3 of djdk-inc/development)

- The full gate runs `mirror check .`, which refuses any lock entry outside development's approved set (`mirror/approved.jsonl`); requests 2.34.2 and semgrep 1.188.0 bumped for their advisories. mcp and wcmatch stay where semgrep pins them, accepted with reasons in the approved set.

## A receipt with no date of service is dated by its payment (FR-2)

- A clean-room pass found a dateless receipt merged into its card charge but never chosen as its document, so the
  charge sat undocumented. Such a receipt now takes its payment day (`Date paid:`, else the mail's date), the same day
  reconcile pairs it on, as its date of service: a receipt is paid at the point of service, and the judge's EJ.D check
  still binds any receipt that does state a date.
## Status mail moves a claim only when it ties to exactly one (FR-6)

- A status mail with neither an amount nor a date of service no longer counts as tying to the lone open claim, and one that ties to none is flagged rather than retried later: the administrator also mails about claims filed outside medbot, and guessing marked the wrong claim paid. Each flagged mail is a message-level `needs_user` row (no charge id), consumed once.

## An empty data home never passes the live check (FR-22)

- The first live check on the Mac (2026-12-12) ran against a data home with no `profile.toml` and reported pass for
  FR-5, FR-7 and FR-8: approvals and the ledger read as empty lists, so nothing was checked. Those steps now require
  the profile first, like FR-1, and fail with NEEDS DAVID on an empty home.
## Card rows merge with receipts from merchants not in the profile (FR-23)

- Card descriptors carry store numbers, cities and truncation (`WALGREENS #4411`, `LABCORP OF AMERICA`) that a receipt's provider line lacks. Two names are one business when, after dropping the processor prefix, punctuation, everything from the first store-number token on and trailing company suffixes, their words are equal or the shorter (5+ letters) is the leading words of the longer. Leading words, not any substring, so `CEDAR FAM DENTAL` and `Cedar Family Medicine` stay apart; the amount and 3-day window still bound every merge.
- Prose status mail (2026-12-13): every claim-word amount and every service-word date in the mail is a candidate, and a claim ties when its amount and date are each among them; uniqueness across open claims, not picking one value, is what keeps a wrong claim from moving. A flagged mail clears by `medbot decline <id>` (section 5's one resolve verb), not by a later mail moving some claim: an ambiguous mail names no single claim to wait on.
## Hand-added attachment entries (FR-24)

- An attachment path falls back from `mail/` to the data home because hand-added mail names files from the home, but never into `secrets/`, so a mail entry cannot feed a token to the sandbox. A missing file whose mail names no charge's provider stops `run` instead of warning: it would otherwise be invisible, and the entry stays wrong until the user fixes it.
- A profile holding only `[google] auth = "gcloud"` crashed 14 live steps with a bare `KeyError: 'fsa'`. The profile
  loader now names the missing `[fsa]` plan-year keys with NEEDS DAVID.
- The same run reached Gmail and Calendar and got 403 `ACCESS_TOKEN_SCOPE_INSUFFICIENT`: an application-default login
  without `--scopes` grants only cloud-platform, email and openid.

## A draft whose EOB or receipt changed after judging is never packaged (FR-5)

- The judge graded the document's exact text (its sha256), so a later edit or delete in mail voids the grade: the run
  writes a `source_changed` draft row and makes the charge needs-user rather than packaging stale text or stopping, and
  `approve` re-reads only that draft's own documents to refuse it at once. The next run re-documents the charge from
  mail as it is now; a mail restored byte for byte gives the same draft hash, which is never redrafted, so the user
  declines the charge instead.

## A draft edited after judging is drafted again (FR-5)

- A run treats an open approval request whose file no longer matches its judged hash (or is gone) as stale: it rebuilds that charge's drafts and keeps only the rows for the stale hash, so another draft already moving on the same charge is never touched. `decline` reads the request and its claim kind from the ledger, not the edited file.
- The same holds for an approved draft not yet packaged, and `package` itself only writes a draft whose file hashes to the approved hash. The `approved` row carries the approved draft body, so `check` (E1.3) can verify an outbox package against the approved hash even after the approval file is edited or deleted; an older package with no body falls back to the approval file and is flagged when that no longer matches.

## Status mail is read whole and negation-aware (FR-6)

- A status mail's body and attachments are tied as one document, so an amount or date in any part makes the mail ambiguous. Not-claim words (balance, owe, allowed and the rest) excuse an amount only when they sit right before it, with at most filler words (`of`, `is`, `amount`) between; a whole-sentence look-back let `owe` inside `lower` and `allowed` hide a real claim amount. `was not approved` reads as denied (a definite refusal the user then sees); any other negated or pending paid word reads as pending, which moves nothing unless the mail also says received.
- Status matching reads each claim's amount and date from the ledger's `approved` body (or an approval file that still hashes to it), because a hand-edited approval file once moved the wrong twin claim; a claim whose approved content can't be established blocks the mail rather than being guessed. A mail naming a patient or member other than the profile's person moves nothing: the name is read only from claim-subject contexts (labels, `your dependent <name>`, `claim for <name>`, `<name>'s claim`), never a salutation, so `Dear Valued Member` or `Member Services` cannot flag ordinary mail.
- Status senders are matched on the parsed From address (exact address, or a configured domain and its true subdomains), never as a substring, after a look-alike domain moved a claim to paid. Names are matched in any letter case, so a word cannot be told from a name by its shape. A stop-word list that ended a name at `may` or `will` let `claim for May Chen` move our claim, and a substring provider check let `Mary` match `Primary Care`. So a name runs from the word after the role or `claim for` up to a function word, punctuation or a number, the first word always counts, months and name-like words (`May`, `Grace`, `June`) are never filler, only a closed list of service and admin words reads as no person, and providers match on whole words. Short function words that are also surnames (`an`, `to`, `do`) are filler only when not written as a capitalised name. An unknown word reads as a person: needs-you rather than a moved claim.

## Dates are read only in their documented forms; the Metric refuses a failed run (FR-1, FR-7, FR-21)

- `date.fromisoformat` and regex `search` coerced junk (`20260101`, `2026-02-28x`, a 5-digit year, full-width digits), so every user-file date now goes through one ASCII full-match reader. Of the two choices for `medbot metric` after a failed run, it stops instead of showing the last good figure: a run's `report.json` is written only on success, so the newest run without one is a failed run, and the ledger alone cannot tell a stale figure from a current one.

## Package integrity compares bytes, and a missing package awaiting submit is a violation (FR-5)

- E1.3 compared the parsed `claim.json` with the approved claim, so a duplicate `amount` key parsed to the approved value while the bytes left for a manual upload said otherwise. The package is now compared byte for byte with what packaging writes (`claim_text`), which also refuses extra fields and reformatting; the format has not changed since FR-5. A deleted `claim.json` is flagged only while the draft's latest state is `packaged`, because once filed, submitted or paid the package has done its job and may leave the outbox.
## Broken input files stop with one `medbot:` line, never a traceback (FR-7)

- A non-UTF-8 CSV, profile or mail file is refused, not decoded as cp1252 or Latin-1: the same bytes are different text in each, and a wrong guess silently changes merchant names that charge ids and provider matches hang on. `run` now creates its run folder before any step that can fail, so the Metric's "newest run has no report.json" test covers every failure, not just the ones inside the pipeline.

## Tests launch medbot through a fork server, and never reach the network (gate time)

`tests/support/medrun.py`, `tests/support/medfork.py`, `tests/e2e/test_cli_runner.py`, `tests/e2e/test_live_check.py`

- The full gate ran 88-92 s against the 90 s budget on a 4-core VM. About 1,000 test calls each started `python -m medbot`, and each paid ~230 ms of interpreter start, imports and Typer's pydantic setup before ~20 ms of work. `run_medbot` now hands each call to one fork server per test worker that has already imported `medbot.cli`; every call is still its own process (forked, with its own argv, environment, cwd and stdin/stdout/stderr, real exit code and traceback), so isolation is unchanged. An in-process CliRunner was rejected because it shares module state, `sys.exit` and stdio with the test. `test_cli_runner.py` holds the stand-in to byte-identical output and exit codes against a fresh process. Module-level reads of the environment at import (Typer's `TYPER_USE_RICH`) see the worker's environment, not the call's; no test sets them. `test_smoke.py` still launches the installed `medbot` entry point.
- The live-check tests in live mode fetched `https://directory.example.com` (rejected by the cloud proxy, resolved on the Mac) and ran the real `gcloud`, which on a logged-in Mac returns a real token. The plan now points at a recorded directory page by `file://` URI and a stub `gcloud` that fails sits first on `PATH`, so the live path runs with no network.
- Documents were hashed after newline translation (`read_text`), so a CRLF edit passed and a byte that is not UTF-8 gave a traceback; a document whose mail body had CRLF failed its own fresh package. Packaging now writes each document as the exact UTF-8 bytes its approved sha256 covers and E1.3 hashes raw bytes. Any other entry in `outbox/<draft>/`, file or folder (a Finder `.DS_Store` included), fails E1.3, because the folder is what the user uploads by hand.
## A visit paid in several charges is one claim (FR-35) (2026-12-13)

- A copay at the desk and a balance after the EOB each matched the EOB on provider but not on amount, so both went to
  the user as "amount differs". Drafts already carried `charge_ids` as a list, so the ledger, approvals, decline,
  status mail and the metric needed no change; only the matching groups charges.
- Grouping runs only over charges with no document of their own exact amount, at a profile provider, 2 to 4 charges,
  and only when the sum is exact. A payment with its own receipt stays its own claim even when an EOB covers the visit:
  the narrower default, so a receipt that already matches is never folded into a bigger claim.
- When charges add up to a document more than one way, or a charge fits two visits, nothing is drafted: a wrong group
  is money claimed against the wrong visit, and the user can sort it in one look. Same fail-closed rule as status mail
  (FR-6).
- A lone email receipt that equals exactly one sum of earlier same-merchant payments is the visit's total, not a new
  payment, so it is dropped as a charge but kept as a document. Without that, a total receipt plus the split card rows
  would claim the visit twice.
- The judge is unchanged: it never sees charges, only the draft and its document, and the amount still has to equal the
  document's.
- Clean-room round 1 (blind executor on 4 randomized homes, separate judge) met all 26 planted cases and found two
  holes, both fixed: one EOB could back a whole payment's claim and a split in the same run (a document claimed by a
  payment of its exact amount now never backs a split), and a total receipt stayed a charge when the payments added up
  more than one way (any matching sum now makes it the visit's total). The judge's 17 cases joined the eval.
- Clean-room round 2 (4 new randomized homes) found three more: one unclear visit blocked other visits that shared a
  possible charge, so medbot now keeps the pairing of visits to charges that settles the most visits and drafts only
  the visits every such pairing agrees on; a total receipt with no date of service missed the earlier payments, so its
  window runs back 120 days from its payment day; and a second document for a visit a whole payment already claims
  (same provider, date of service and amount) could back a split, which it no longer does.
- Clean-room round 3 (4 new randomized homes, 26 planted cases all met) found three holes in the judge's own edge
  cases. The visit search ran once over the whole home and gave up past 13 visits, calling every visit unclear, so
  visits that share no charge and no document are now settled separately. A visit claimed in an earlier run (a whole
  payment, or a total receipt that arrived before the balance's card row) could be claimed again as a split, so any
  document that already backs a claim, or another document for that visit, never backs a split. And a split was
  skipped when more than 16 charges at the provider fell in the window; the sum search now finds the last charge by
  amount, which handles 100. A visit that adds up one way but competes for charges now says so instead of "more than
  one way".
- Clean-room round 4 (24 planted cases all met) found two more. Nine or more visits with the same copay chained into
  one tangle and the exhaustive pairing search gave up, so nothing was drafted. The search now asks only how many
  visits the best pairing settles, with and without each visit, and when every visit shares at most one charge with
  other visits (the fixed-copay shape) it is a bipartite matching of documents to charges, which takes milliseconds
  at 30 visits; random small cases agree with brute force. And a total receipt with no date of service, claimed as a
  charge before the balance's card row arrived, let the EOB back a split of the same visit in the next run: a
  dateless receipt is now the same visit as a document whose date of service falls in the receipt's window.
- Clean-room round 5 (25 planted cases all met) found five more, all fixed. Two visits with the same amount at
  different dates were merged into one, so documents are now the same visit only on the same date of service, or for
  a dateless receipt, when its payment day is within 3 days of the other document's charges. A rerun appended new
  needs-user rows when the reason text flipped between "more than one way" and "another visit's", so both now read
  "more than one way". A total receipt claimed before the balance left the card charges as "amount differs"; they are
  now `covered` by that claim and leave the metric. A later dateless receipt was blocked by an earlier visit's claim
  for the same reason as the first finding. And visits that share two charges each (a copay plus a fee) made the
  pairing search exponential; it is now an exact layered search over documents in reverse date order, with a work
  limit past which the group fails closed, and it agrees with brute force on random small cases.
- Clean-room round 6's judge probed speed and found runs that never ended: sixty $10 charges against one $40 EOB
  (487,635 ways for one document), a year of twice-weekly visits with a $30 copay and a $15 balance, and dense copay
  plus fee series (46 to 92 seconds, all failing closed in the end). A document past 400 ways now leaves its group
  needs-user at once, and the pairing search's work limit counts its real cost and is shared by the whole run, so
  every probe ends within about 8 seconds. Some dense series that used to settle after a long search now stay
  needs-user: the cost of a run that always ends.
- Clean-room round 7 (25 planted cases all met) found two more, both fixed. The pairing search's work limit was shared
  by the whole run, so a heavy series at one provider used it up and an unrelated visit at another provider stayed
  needs-user; each group now gets its own limit. And the sum search still walked every combination of up to three
  charges per document even when nothing could add up (a year of weekday copays below their EOBs took 13 seconds);
  it now checks first whether the amounts can reach the document at all, then walks charges in amount order and
  stops as soon as a branch overshoots. That run now takes under a second, and the search agrees with brute force.
