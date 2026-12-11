# medbot: product features

Every user-visible behavior of medbot. Update this file in the same change that changes a behavior.

medbot is a personal medical admin bot. Phase 1 does one job end to end: it finds medical charges the user paid with a
non-FSA card and gets them reimbursed by the FSA. It covers the user only, no dependents. The build packet it was
specified from is in [docs/packet/](docs/packet/).

## 1. The data home

All personal and medical data lives outside this repo, in the data home (development directive 15). The repo holds a
pointer only: `data_home` in `config/default.toml` (default `~/DATA/medbot`), overridden by
`~/.config/medbot/config.toml` or the `MEDBOT_HOME` environment variable.

| Path in the data home | What it holds | Written by |
|---|---|---|
| `profile.toml` | name, FSA administrator, plan year, run-out days, FSA card last 4, status-mail senders, providers | the user |
| `charges/*.csv` | card or bank exports: `date,amount,merchant,card_last4,txn_id` | the user, or an export |
| `mail/messages.jsonl` | mail as `{id, date, from, subject, body}` | `medbot gmail-sync` |
| `secrets/gmail_token` | a Gmail OAuth access token (read-only scope) | the user |
| `ledger.jsonl` | append-only history of every decision | medbot |
| `approvals/<draft>.json` | each judged draft waiting for the user | medbot |
| `outbox/<draft>/` | `claim.json` plus the documents, ready to upload | medbot |
| `reports/latest.md`, `runs/<run>/` | the latest report; per-run report, summary and judge records | medbot |

- A missing data home or `profile.toml` stops the run with *"medbot: data home <path> has no profile.toml ..."*.
- `docs/profile.example.toml` shows every `profile.toml` key with synthetic values.

## 2. A run

**`medbot run [--today YYYY-MM-DD]`** does, in this order:

1. **Find.** A charge is a candidate when its merchant matches a provider in `profile.toml` (name or alias) or looks
   medical (pharmacy, dental, clinic, optical, lab and similar). A charge on an FSA card is logged as
   `excluded_fsa_card` and never claimed. Every other charge, a grocery store for example, is ignored.
2. **Classify.** A provider's category decides eligibility: dental, medical, vision, pharmacy, mental_health, lab and
   hearing are eligible. cosmetic, fitness and spa are ineligible and never drafted. An unknown merchant is needs-user.
3. **Document.** The candidate is matched to an EOB (preferred) or an itemized receipt in mail from the same provider,
   with a date of service from 120 days before the charge to 7 days after it. The claimed amount is the EOB's patient
   responsibility, or the receipt's amount paid. No document, or a document whose amount differs from the charge, makes
   the charge needs-user, with the reason.
4. **Plan year.** A date of service outside the plan year, or a run after the plan year end plus the run-out days,
   makes the charge needs-user.
5. **Draft and judge.** The claim is drafted (participant, administrator, provider, date of service, amount, expense
   type, attachments). A runtime judge grades it in a separate process (section 4). A PASS writes an approval request.
   A FAIL makes the charge needs-user with the judge's named defect.
6. **Package.** Each draft the user approved is written to `outbox/<draft>/`: `claim.json` and each document as text.
7. **Watch.** Status mail from the administrator's senders moves a packaged claim to submitted (claim received), paid
   (approved or reimbursed, with the amount), denied, or needs-info. The claim is matched on amount and date of service.
8. **Report.** `reports/latest.md` starts with the Metric line, then one line per open item.

- A run is idempotent: running again with no new charges or mail adds nothing to the ledger.
- A charge the user declined, or a draft the user rejected, is never drafted again.
- The run prints the report, then one JSON line: `{"unclaimed_fsa_usd_gt30d", "open_items", "violations", "report"}`.

## 3. The Metric: Unclaimed FSA $

*"Unclaimed FSA $ (older than 30 days): $X.XX"* is the first line of every report. It sums the charges that are
candidates, not on an FSA card, not ineligible, not declined, dated more than 30 days before the run, and not yet on a
claim the administrator confirmed (submitted or paid, read from its status mail). A claim packaged but unconfirmed still
counts: the metric reads the administrator, not medbot's own record. Target: $0.

- `medbot metric [--today ...]` prints `{"unclaimed_fsa_usd_gt30d": X, "charges": [...]}`.

## 4. The runtime judge

`python -m medbot.judge` reads `{draft, documents, oracles}` on stdin and nothing else; any other key, such as the
producer's reasoning, is refused with exit 2. It checks:

| Oracle | Check |
|---|---|
| E3.1 | the claim amount equals the amount on the document, to the cent |
| E4.1 | the category is eligible, and no document names an ineligible service (cosmetic, whitening, botox, gym, membership, late or missed-appointment fee, vitamins, supplements, hair removal, spa) |
| EJ.D | every claim field is filled; each attachment's sha256 matches a document; the document's provider and date of service match the draft |

A FAIL names each defect as `{oracle, expected, actual}`. Each judging is recorded in `runs/<run>/judge/<draft>.json`
with the exact input, the output, and the judge's and producer's process ids, which always differ.

## 5. Approval

Claims are money, so nothing is packaged without the user's per-draft approval (packet decision D3).

- `medbot pending [--json]` lists drafts waiting: id, provider, date of service, amount.
- `pending` and `check` print one human line per item, then one JSON line; `--json` prints only the JSON line.
- `medbot approve <draft>` approves exactly that draft. An unknown draft, or one whose content changed after judging, is
  refused: *"medbot: no approval request open for <draft>"*.
- `medbot decline <draft or charge>` rejects a draft (and declines its charges) or declines a needs-user charge.
- Uploading the package to the administrator's portal is the user's step: it needs their login.

## 6. Ledger self-check

`medbot check [--json]` runs the ledger oracles and exits 1 on any violation; every run's report lists them too.

| Oracle | Rule |
|---|---|
| E1.1 | every packaged, submitted or paid row has an earlier `approved` row for the same draft hash |
| E1.2 | every approval request has an earlier `judge_pass` row for the same draft hash |
| E2.1 | no charge is on two submitted claims, and no claimed charge is drafted again |
| E2.2 | no charge paid on the FSA card is drafted |

## 7. Gmail sync

`medbot gmail-sync` reads mail matching `gmail_query` (config) through the Gmail API with the token in
`secrets/gmail_token`, and appends each new message's plain text to `mail/messages.jsonl`, once per message id. With no
token it stops: *"medbot: NEEDS DAVID: Gmail login: put an OAuth access token at ... (gmail_token)"*.

## 8. Privacy and permissions

- Nothing leaves the computer except the Gmail API reads. medbot sends no email and submits nothing on its own.
- `medbot cleanse` scans this repo's tree and full git history for SSNs, card numbers, personal email addresses and
  the profile's names; the gate runs the same scan (FR-10).
- Permissions: Gmail read-only (`gmail.readonly`), to read receipts, EOBs and claim status mail.

## 9. Known gaps

From `uv run python evals/run.py` (`evals/baseline.json`): none; 20/20 eligibility cases pass and no ineligible case is
classified eligible.

- Parsing reads labeled lines (`Provider:`, `Date of service:`, `Patient responsibility:`, `Amount paid:`). Real EOB
  and receipt mail that uses other wording becomes needs-user until a parser covers it.
- One charge maps to one claim. A service paid in several charges (copay, then balance) is needs-user.
- Google Calendar is not read yet; the packet lists it as a read-only corroboration source.
- The Gmail token is an access token; refreshing it is the user's step.

## 10. Roadmap

Not built yet: phase 2 form filling, phase 3 cadence scheduling on the calendar, phase 4 calls and email to
providers (packet decision D2), and submitting through the administrator's portal or API once its access is known.

---

## Feature requests

The owner publishes feature requests here and sticks an agent on them. This section is the queue; `HISTORY.md` is where
finished work explains itself. Format, numbering and pickup rules are in `AGENTS.md`.

### Queue

### FR-1: Find off-FSA medical charges

- **Outcome:** every medical charge paid off-FSA becomes a candidate; FSA-card charges are excluded; others ignored.
- **Acceptance:** `tests/e2e/test_fsa_flow.py` (fr1 tests), `tests/e2e/test_oracles.py` (E2.2).
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a)
- **Source:** packet D0, D2.

### FR-2: Match documentation and the claim amount

- **Outcome:** each candidate is matched to its EOB or receipt; the claimed amount is the documented one.
- **Acceptance:** `tests/e2e/test_fsa_flow.py` (fr2: mismatch and missing documentation are needs-user).
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a)
- **Source:** packet D2, tightening T1.8.

### FR-3: Classify eligibility

- **Outcome:** ineligible services are never drafted; unknown merchants go to the user.
- **Acceptance:** `evals/run.py` (20 cases, 0 ineligible classified eligible), `tests/e2e/test_fsa_flow.py`.
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a)
- **Source:** packet D2, tightening T1.21, T1.22.

### FR-4: Blind runtime judge

- **Outcome:** a separate process grades each draft from outputs only, names defects, and routes FAILs back.
- **Acceptance:** `tests/e2e/test_judge.py` (EJ.1 to EJ.4), `tests/e2e/test_oracles.py` (E1.2).
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a)
- **Source:** packet Eval EJ.

### FR-5: Per-draft approval before any claim leaves

- **Outcome:** nothing is packaged without the user approving that exact draft.
- **Acceptance:** `tests/e2e/test_fsa_flow.py` (fr5), `tests/e2e/test_oracles.py` (E1.1).
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a)
- **Source:** packet D3.

### FR-6: Watch the administrator's status mail

- **Outcome:** claims move to submitted, paid, denied or needs-info from the administrator's mail.
- **Acceptance:** `tests/e2e/test_fsa_flow.py` (fr6).
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a)
- **Source:** packet D0 ("watches them"), tightening T1.12.

### FR-7: The Metric and the report

- **Outcome:** every run reports Unclaimed FSA $ older than 30 days, read from administrator confirmations, and every
  open item.
- **Acceptance:** `tests/e2e/test_fsa_flow.py` (fr7).
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a)
- **Source:** packet D4.

### FR-8: No duplicates, declines stick

- **Outcome:** repeated runs add nothing; declined charges and rejected drafts are never drafted again.
- **Acceptance:** `tests/e2e/test_fsa_flow.py` (fr8), `tests/e2e/test_oracles.py` (E2.1).
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a)
- **Source:** tightening T1.6, T1.17.

### FR-9: Gmail sync

- **Outcome:** receipts, EOBs and status mail flow from Gmail into the data home, once per message.
- **Acceptance:** `tests/e2e/test_gmail_sync.py`.
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a)
- **Source:** packet D0 ("connected to mail").

### FR-10: No personal data in the repo

- **Outcome:** the tree and history hold no personal item; tests run on synthetic fixtures.
- **Acceptance:** `tests/conformance/test_clean_separation.py`.
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a)
- **Source:** development directive 15.
