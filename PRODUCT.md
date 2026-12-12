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
- `medbot init` creates the data home: `profile.toml` copied from the example, and empty `charges/`, `mail/` and
  `secrets/` (mode 700). It never writes a token and refuses a home that already has a `profile.toml`:
  *"medbot: data home <path> already has a profile.toml; nothing was changed"*. It prints the next steps.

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

Phase 2 (FR-11 to FR-17, `packet.md`): medical history sheet, follow-up cadences, booking drafts with calendar holds, patient portals and appointment mail, provider services and network status, prescription pickup, read-only dry run. Later: end-to-end automation that sends approved kinds of message without a per-message approval. Not built yet: form filling, calls and email to
providers (packet decision D2), and submitting through the administrator's portal or API once its access is known.

---

## Feature requests

The owner publishes feature requests here and sticks an agent on them. This section is the queue; `HISTORY.md` is where
finished work explains itself. Format, numbering and pickup rules are in `AGENTS.md`.

### Queue

### FR-1: Find off-FSA medical charges

- **Outcome:** every medical charge paid off-FSA becomes a candidate; FSA-card charges are excluded; others ignored.
- **Acceptance:**
  - `tests/e2e/test_fsa_flow.py::test_fr1_fr2_fr3_a_run_finds_documents_and_classifies_every_off_fsa_medical_charge`
  - `tests/e2e/test_fsa_flow.py::test_fr1_a_missing_data_home_fails_loudly_with_its_name`
  - `tests/e2e/test_oracles.py::test_fr1_e2_2_a_charge_paid_by_fsa_card_drafted_fails`
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a); proven by the node ids under Acceptance, each run as `FR-1: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **Source:** packet D0, D2.

### FR-2: Match documentation and the claim amount

- **Outcome:** each candidate is matched to its EOB or receipt; the claimed amount is the documented one.
- **Acceptance:**
  - `tests/e2e/test_fsa_flow.py::test_fr1_fr2_fr3_a_run_finds_documents_and_classifies_every_off_fsa_medical_charge`
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a); proven by the node ids under Acceptance, each run as `FR-2: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **Source:** packet D2, tightening T1.8.

### FR-3: Classify eligibility

- **Outcome:** ineligible services are never drafted; unknown merchants go to the user.
- **Acceptance:**
  - `evals/run.py`
  - `tests/e2e/test_fsa_flow.py::test_fr1_fr2_fr3_a_run_finds_documents_and_classifies_every_off_fsa_medical_charge`
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a); proven by the node ids under Acceptance, each run as `FR-3: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **Source:** packet D2, tightening T1.21, T1.22.

### FR-4: Blind runtime judge

- **Outcome:** a separate process grades each draft from outputs only, names defects, and routes FAILs back.
- **Acceptance:**
  - `tests/e2e/test_judge.py::test_fr4_ej1_the_judge_refuses_input_carrying_producer_reasoning`
  - `tests/e2e/test_judge.py::test_fr4_ej1_ej3_the_pipeline_judges_blind_in_a_separate_process`
  - `tests/e2e/test_judge.py::test_fr4_ej2_the_judge_passes_the_witness_and_fails_each_frozen_bad_draft`
  - `tests/e2e/test_judge.py::test_fr4_ej4_a_fail_names_the_oracle_with_expected_and_actual`
  - `tests/e2e/test_judge.py::test_fr4_ej4_a_judge_fail_routes_the_draft_back_as_needs_user_with_the_defect`
  - `tests/e2e/test_oracles.py::test_fr4_e1_2_an_approval_request_without_a_judge_pass_fails`
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a); proven by the node ids under Acceptance, each run as `FR-4: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **Source:** packet Eval EJ.

### FR-5: Per-draft approval before any claim leaves

- **Outcome:** nothing is packaged without the user approving that exact draft.
- **Acceptance:**
  - `tests/e2e/test_fsa_flow.py::test_fr5_nothing_is_packaged_without_approval_and_approval_packages_exactly_that_draft`
  - `tests/e2e/test_fsa_flow.py::test_fr5_approving_an_unknown_or_changed_draft_is_refused`
  - `tests/e2e/test_fsa_flow.py::test_fr5_pending_prints_human_lines_then_one_json_line_and_json_flag_prints_only_json`
  - `tests/e2e/test_oracles.py::test_fr5_e1_1_packaging_without_approval_fails_and_the_approved_witness_passes`
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a); proven by the node ids under Acceptance, each run as `FR-5: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **Source:** packet D3.

### FR-6: Watch the administrator's status mail

- **Outcome:** claims move to submitted, paid, denied or needs-info from the administrator's mail.
- **Acceptance:**
  - `tests/e2e/test_fsa_flow.py::test_fr6_fr7_status_mail_moves_the_claim_and_the_metric_reads_the_administrator`
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a); proven by the node ids under Acceptance, each run as `FR-6: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **Source:** packet D0 ("watches them"), tightening T1.12.

### FR-7: The Metric and the report

- **Outcome:** every run reports Unclaimed FSA $ older than 30 days, read from administrator confirmations, and every
  open item.
- **Acceptance:**
  - `tests/e2e/test_fsa_flow.py::test_fr6_fr7_status_mail_moves_the_claim_and_the_metric_reads_the_administrator`
  - `tests/e2e/test_fsa_flow.py::test_fr7_fr8_declined_charges_leave_the_metric_and_are_never_redrafted`
  - `tests/e2e/test_fsa_flow.py::test_fr7_a_charge_outside_the_claimable_plan_year_is_needs_user`
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a); proven by the node ids under Acceptance, each run as `FR-7: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **Source:** packet D4.

### FR-8: No duplicates, declines stick

- **Outcome:** repeated runs add nothing; declined charges and rejected drafts are never drafted again.
- **Acceptance:**
  - `tests/e2e/test_fsa_flow.py::test_fr8_repeated_runs_add_no_duplicate_rows`
  - `tests/e2e/test_fsa_flow.py::test_fr7_fr8_declined_charges_leave_the_metric_and_are_never_redrafted`
  - `tests/e2e/test_oracles.py::test_fr8_e2_1_a_claimed_charge_drafted_again_fails`
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a); proven by the node ids under Acceptance, each run as `FR-8: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **Source:** tightening T1.6, T1.17.

### FR-9: Gmail sync

- **Outcome:** receipts, EOBs and status mail flow from Gmail into the data home, once per message.
- **Acceptance:**
  - `tests/e2e/test_gmail_sync.py::test_fr9_gmail_sync_appends_plain_text_messages_once`
  - `tests/e2e/test_gmail_sync.py::test_fr9_gmail_sync_without_a_login_names_the_missing_token`
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a); proven by the node ids under Acceptance, each run as `FR-9: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **Source:** packet D0 ("connected to mail").

### FR-10: No personal data in the repo

- **Outcome:** the tree and history hold no personal item; tests run on synthetic fixtures.
- **Acceptance:**
  - `tests/conformance/test_clean_separation.py::test_fr10_e5_1_this_repo_holds_no_personal_item_in_tree_or_history`
  - `tests/conformance/test_clean_separation.py::test_fr10_e5_1_a_planted_identifier_in_history_is_named_and_a_clean_repo_passes`
  - `tests/conformance/test_clean_separation.py::test_fr10_text_scan_flags_card_numbers_and_personal_email_but_not_synthetic_ones`
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a); proven by the node ids under Acceptance, each run as `FR-10: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **Source:** development directive 15.

### FR-11: Medical history sheet

- **Outcome:** vaccines, prescriptions, dental records and physicals live in one Google Sheet, one row per record, in their own tabs; past medical calendar events are suggested as records.
- **Acceptance:**
  - `exam.py::O9`
  - `exam.py::O10`
  - `exam.py::O11`
  - `exam.py::O27`
  - `exam.py::O34`
- **Status:** done (2026-12-11); proven by `exam.py run` (44/44 oracles), each line run by `tests/conformance/test_fr_acceptance.py`
- **Source:** phase 2 packet (`packet.md`), 2026-12-11.

### FR-12: Follow-up cadences and the due list

- **Outcome:** each follow-up's next due date is known (a past confirmed visit counts), and every one due within 30 days with nothing on the calendar is listed.
- **Acceptance:**
  - `exam.py::O1`
  - `exam.py::O2`
  - `exam.py::O3`
  - `exam.py::O4`
  - `exam.py::O5`
  - `exam.py::O6`
  - `exam.py::O7`
  - `exam.py::O8`
  - `exam.py::O31`
  - `exam.py::O32`
  - `exam.py::O33`
- **Status:** done (2026-12-11); proven by `exam.py run` (44/44 oracles), each line run by `tests/conformance/test_fr_acceptance.py`
- **Source:** phase 2 packet (`packet.md`), 2026-12-11.

### FR-13: Booking and rescheduling drafts with calendar holds

- **Outcome:** a due follow-up gets a drafted request queued for approval and a tentative calendar hold; a move redrafts and moves the hold; medbot never emails, phones or invites a provider.
- **Acceptance:**
  - `exam.py::O17`
  - `exam.py::O18`
  - `exam.py::O20`
  - `exam.py::O21`
  - `exam.py::O22`
  - `exam.py::O23`
  - `exam.py::O24`
  - `exam.py::O30`
- **Status:** done (2026-12-11); proven by `exam.py run` (44/44 oracles), each line run by `tests/conformance/test_fr_acceptance.py`
- **Source:** phase 2 packet (`packet.md`), 2026-12-11.

### FR-14: Patient portals and appointment mail

- **Outcome:** portal messages (Tebra first, then athenahealth) are read once each, relayed and contentless notifications are attributed and marked waiting, appointment mail becomes appointments, and a drafted message is sent once, only after approval; the user's session never leaks.
- **Acceptance:**
  - `exam.py::O19`
  - `exam.py::O25`
  - `exam.py::O26`
  - `exam.py::O28`
  - `exam.py::O29`
  - `exam.py::O35`
  - `exam.py::O36`
- **Status:** done (2026-12-11); proven by `exam.py run` (44/44 oracles), each line run by `tests/conformance/test_fr_acceptance.py`
- **Source:** phase 2 packet (`packet.md`), 2026-12-11.

### FR-15: Provider services and network status

- **Outcome:** for a provider and a service, medbot says whether the provider offers it (from its site) and whether it is in-network (from the insurer's public directory, unknown by default), naming each source.
- **Acceptance:**
  - `exam.py::O12`
  - `exam.py::O13`
  - `exam.py::O14`
  - `exam.py::O15`
  - `exam.py::O16`
- **Status:** done (2026-12-11); proven by `exam.py run` (44/44 oracles), each line run by `tests/conformance/test_fr_acceptance.py`
- **Source:** phase 2 packet (`packet.md`), 2026-12-11.

### FR-16: Prescription pickup

- **Outcome:** for each pharmacy, medbot says whether a prescription was sent, ordered (with its pickup time), ready or due for refill, and flags the last refill; a pharmacy with no mail is unknown.
- **Acceptance:**
  - `exam.py::O37`
  - `exam.py::O38`
  - `exam.py::O39`
  - `exam.py::O40`
  - `exam.py::O41`
  - `exam.py::O42`
  - `exam.py::O43`
- **Status:** done (2026-12-11); proven by `exam.py run` (44/44 oracles), each line run by `tests/conformance/test_fr_acceptance.py`
- **Source:** phase 2 packet (`packet.md`), 2026-12-11.

### FR-17: Read-only dry run

- **Outcome:** medbot can walk every read and plan step against live mail, calendar and portals while writing nothing, so real traces sharpen the oracles.
- **Acceptance:**
  - `exam.py::O44`
- **Status:** done (2026-12-11); proven by `exam.py run` (44/44 oracles), each line run by `tests/conformance/test_fr_acceptance.py`
- **Source:** phase 2 packet (`packet.md`), 2026-12-11.
