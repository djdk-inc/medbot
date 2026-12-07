# Packet — Medical bot, phase 1: FSA reimbursement

Specifies phase 1 of a personal medical bot: find medical charges the user paid off-FSA and get them reimbursed.
Phase 1 grades only FSA reimbursement; later phases (forms, scheduling, calls and email) get their own packets.
No other document is required to build from it.

# OUTCOME

- **Does:** finds medical expenses the user paid with a non-FSA card, matches each to its documentation, drafts the
  FSA claim, puts it to the user for approval, submits it, and watches it to paid or denied (D2, D3).
- **Covers:** the user only. No dependents, no household members (D5).
- **Not this outcome:**
  - Form filling, cadence scheduling, calls and email to providers: phases 2+ (D0, D2).
  - headless: the pipe this bot reaches the user through. Phase 1 changes nothing in it. TODO(Q6)
  - The FSA administrator's own adjudication: the bot submits and watches, it does not decide eligibility for them.

## Requirements

| | |
|---|---|
| **Point** | Every FSA-eligible dollar the user paid off-FSA gets claimed (D2). |
| **Success** | Unclaimed eligible dollars older than 30 days stays at $0 across a full month of runs. TODO(Q10) |
| **Metric** | Unclaimed FSA $: FSA-eligible dollars paid off-FSA and not yet claimed more than 30 days after the charge (D4). Baseline: pending, first run measures it. Target: $0 (D4). Read off: TODO(Q2) |

### Functional requirements

1. **Find.** Every medical charge paid off-FSA in the input window becomes a candidate. TODO(Q2) (which sources show
   card charges), TODO(Q9) (window and run cadence)
2. **Exclude paid-by-FSA.** A charge already paid with the FSA card, or already claimed, is never drafted again.
3. **Document.** Each candidate is matched to the documentation the administrator accepts. TODO(Q3) (EOB, itemized
   receipt, or both)
4. **Classify.** Each candidate is graded eligible, ineligible, or needs-user. TODO(Q4) (eligibility rule source)
5. **Draft.** Each eligible, documented candidate becomes a claim draft: fields plus attachments.
6. **Approve.** No claim is submitted without the user's explicit approval (D3). Approval channel: TODO(Q6)
7. **Submit.** Approved drafts are submitted to the FSA administrator. TODO(Q1) (administrator and submission surface)
8. **Watch.** Each submitted claim is tracked to paid, denied, or needs-info; needs-info goes back to the user.
9. **Report.** Each run reports the Metric and every open item.

### Ingest requirements

1. Raw sources are read, never modified. Mail is read-only in phase 1.
2. All personal and medical data lives in the local data home behind pointers, never in a repo (development
   directive 15). Path: TODO(Q11)
3. **Known limitation:** charges with no documentation in any source cannot be claimed; they surface as needs-user.

## Input — connectors and sources

| Source | What it carries |
|---|---|
| Gmail (D0) | Receipts, provider statements, insurer EOB notices, FSA administrator claim status mail |
| Google Calendar (D0) | Appointment dates; corroborates date of service. Read-only in phase 1 |
| Insurance details (D0) | Plan, member id, EOBs. Location and form: TODO(Q3) |
| FSA details (D0) | Administrator, plan year, election, balance, deadlines. TODO(Q1), TODO(Q5) |
| Providers (D0) | Dentist, primary care, others: names used to recognize charges. Location: TODO(Q11) |
| Card charges | TODO(Q2) |

## Design

### Workflow diagram

```
[CODE]  ingest: mail + charge source -> candidates.jsonl
[CODE]  dedupe vs ledger (claimed, paid-by-FSA)          -> drop
[AGENT] match documentation; classify eligibility        -> needs-user  -> report
[AGENT] draft claim (fields + attachments)
[JUDGE] runtime judge, blind: draft + oracles only       -> FAIL (oracle id, evidence) -> back to AGENT draft
[CODE]  approval request to user (TODO(Q6))              -> rejected -> ledger
[CODE]  submit (TODO(Q1))
[CODE]  watch status mail / portal -> ledger -> Metric -> report
```

### How to build

TODO(Q7)

### Schemas

TODO(Q8): candidate, claim draft, ledger row. Files live in the data home (Ingest 2).

### Run record schema

TODO(Q8): per-run files and what each holds.

# Principles

## Packet-relevant principles

1. **Autonomy tiers (D3).** Claim submission is money: always waits for the user's OK. Calls always wait. Booking and
   rescheduling inside known providers' slots and form filling may run alone (phases 2+). Sending email: TODO(Q12)
2. **Data stays out of the repo** (development directive 15). Tests use synthetic fixtures.
3. **Fail closed** (development directive 19): an unclassified charge is needs-user, never silently skipped or claimed.

### Taste

TODO(Q13): report format and tone.

## Code design and build

TODO(Q7): repo, stack, and standing code-standards block.

# Oracles

## Definitions

- **Policy:** a rule the built system must hold.
- **Trace:** a recorded run (input, output, ledger rows) used as evidence.
- **Oracle:** a check over a trace. It must FAIL the frozen bad trace and PASS its corrected witness.
- **Eval:** a group of oracles run together.

## Policies

| Policy | Rule | Oracles |
|---|---|---|
| P1 | No claim submitted without a prior user approval for that exact draft (D3) | E1.1 |
| P2 | No charge claimed twice; no charge paid by FSA card claimed | E2.1, E2.2 |
| P3 | Claimed amount equals the patient-responsibility amount on the documentation | E3.1 |
| P4 | Eligibility follows TODO(Q4) | E4.1 |
| P5 | No personal or medical data in the repo tree or history (directive 15) | E5.1 |
| P6 | Every draft is graded by the runtime judge before approval | EJ.1-EJ.4 |

## Traces

| Trace | What it is | Grounds |
|---|---|---|
| T-submit-unapproved | pending: synthetic bad trace, claim submitted with no approval row | E1.1 |
| T-duplicate | pending: synthetic, same charge drafted twice | E2.1 |
| T-paid-by-fsa | pending: synthetic, FSA-card charge drafted | E2.2 |
| T-amount-mismatch | pending: synthetic, claim amount != EOB patient responsibility | E3.1 |
| T-ineligible | pending: first run earns it | E4.1 |
| T-repo-leak | pending: synthetic, fixture with real-shaped member id committed | E5.1 |
| T-judge-bad | pending: frozen bad draft and corrected witness | EJ.2 |

## Eval E1 — approval

| Oracle | Input | Expected | Check |
|---|---|---|---|
| E1.1 | ledger | every `submitted` row has an `approved` row for the same draft hash, earlier in time | CODE |

## Eval E2 — dedupe

| Oracle | Input | Expected | Check |
|---|---|---|---|
| E2.1 | ledger | no two claims share a charge id | CODE |
| E2.2 | candidates + charge source | no claim for a charge paid with the FSA card | CODE |

## Eval E3 — amount

| Oracle | Input | Expected | Check |
|---|---|---|---|
| E3.1 | claim draft + documentation | claim amount == documented patient responsibility, to the cent | CODE |

## Eval E4 — eligibility

| Oracle | Input | Expected | Check |
|---|---|---|---|
| E4.1 | classified candidates | TODO(Q4) | Judge |

## Eval E5 — clean separation

| Oracle | Input | Expected | Check |
|---|---|---|---|
| E5.1 | repo tree + history | no file matches the personal-data patterns; fixtures synthetic | CODE |

## Eval EJ — Runtime judge

| Oracle | Input | Expected | Check |
|---|---|---|---|
| EJ.1 Blind | judge invocation record | judge receives draft + documentation + oracles only, never the producer's reasoning | CODE |
| EJ.2 Discriminates | T-judge-bad pair | bad draft FAIL, corrected witness PASS | CODE |
| EJ.3 No self-ratification | run record | producer and judge are separate invocations | CODE |
| EJ.4 Named defects | judge FAIL output | names oracle id + expected vs actual; the draft returns to the producer | CODE |

## Scorecard

| Oracle | Baseline | Target |
|---|---|---|
| Metric: unclaimed FSA $ > 30 days | pending: first run measures it | $0 |
| E1.1 | pending | PASS |
| E2.1 | pending | PASS |
| E2.2 | pending | PASS |
| E3.1 | pending | PASS |
| E4.1 | pending | PASS |
| E5.1 | pending | PASS |
| EJ.1-EJ.4 | pending | PASS |

PASS only if every row passes.

## Known limitations and open questions

- Undocumented charges cannot be claimed (Ingest 3).
- Open: Q1-Q13 in questions.jsonl.

# Driver

Not frozen. DRIVER.md is emitted at sign-off with the sha256 of `# Oracles`.
