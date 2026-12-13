# medbot: product features

Every user-visible behavior of medbot. Update this file in the same change that changes a behavior.

medbot is a personal medical admin bot. It covers the user only, no dependents.

- **Phase 1** (sections 2 to 7) finds medical charges the user paid with a non-FSA card and gets them reimbursed by the
  FSA. Its build packet is in [docs/packet/](docs/packet/).
- **Phase 2** (section 8) handles care beyond the FSA: a medical history sheet, follow-up cadences, booking drafts with
  calendar holds, patient portals, provider and network checks, prescription pickup and a dry run. Its packet is
  [`packet.md`](packet.md).

Tests on fixtures are not enough. A feature counts as shipped only when it has also run against the user's real
logins, portals and data in read-only mode (section 12).

## 1. The data home

All personal and medical data lives outside this repo, in the data home (development directive 15). The repo holds a
pointer only: `data_home` in `config/default.toml` (default `~/DATA/medbot`), overridden by
`~/.config/medbot/config.toml` or the `MEDBOT_HOME` environment variable.

| Path in the data home | What it holds | Written by |
|---|---|---|
| `profile.toml` | name, FSA administrator, optional insurance payer and member id, plan year, run-out days, FSA card last 4, status-mail senders (exact addresses, or domains that also cover their subdomains), providers | the user |
| `charges/*.csv` | card or bank exports: `date,amount,merchant,card_last4,txn_id` | the user, or an export |
| `mail/messages.jsonl` | mail as `{id, date, from, subject, body, attachments}` | `medbot gmail-sync` |
| `mail/attachments/<message>/` | each mail attachment's bytes, fetched once | `medbot gmail-sync` |
| `secrets/gmail_token` | a Gmail OAuth access token (read-only scope) | the user |
| `secrets/google_token` | a Google OAuth access token for Calendar and Sheets (optional, see below) | the user |
| `secrets/portals/<portal>.json` | a patient portal session (`tebra`, `athenahealth`) | the user |
| `ledger.jsonl` | append-only history of every decision | medbot |
| `approvals/<draft>.json` | each judged draft waiting for the user | medbot |
| `outbox/<draft>/` | `claim.json` plus the documents, ready to upload | medbot |
| `reports/latest.md`, `runs/<run>/` | the latest report; per-run report, summary and judge records | medbot |
| `rx/status.json` | recorded prescription status, read by `run` for pickup nudges (optional) | the user, or a recording |

- A missing data home or `profile.toml` stops the run with *"medbot: data home <path> has no profile.toml ..."*.
- `docs/profile.example.toml` shows every `profile.toml` key with synthetic values.
- A charges CSV may start with a UTF-8 byte-order mark (Excel and bank exports often do). A CSV, `profile.toml` or
  `mail/messages.jsonl` that is not UTF-8 text (a cp1252 or Latin-1 export with an `é`, say) stops with
  *"medbot: <file>: not UTF-8 text (byte 0x.. on line <n>); save it as UTF-8 and run again"*: medbot never guesses
  the encoding, because cp1252, Latin-1 and Mac Roman read the same bytes as different text. A CSV missing `date`,
  `amount` or `merchant` stops with *"medbot: <file>: missing column <name> (needs date,amount,merchant)"*. A CSV
  `date` is `YYYY-MM-DD` or `M/D/YYYY` in ASCII digits and nothing else: any other value (an impossible day, a time
  after it, trailing text, a 5-digit year, `20260902`, full-width digits) stops with *"medbot: <file>: row <n>: bad
  date <value>"*, and a bad amount names the file too. A `profile.toml` plan-year date that is not exactly
  `YYYY-MM-DD` (so not `20260101` or `2026-W01-1`) stops with *"medbot: profile.toml: [fsa] <key> must be YYYY-MM-DD,
  got <value>"*. In mail, a `Date of service:` or `Date paid:` label, or a message `date`, in any other form reads as
  no date, and the usual needs-user paths apply.
- A mail's `attachments` entry is a `{name, path}` object or a plain path string. A path is read relative to `mail/`,
  else to the data home (never `secrets/` or outside it). A path that resolves nowhere is an unreadable attachment
  (section 2), and when its mail names no charge's provider, `run` stops with *"medbot: mail message <id>: attachment
  ..."*. A `messages.jsonl` line that is not JSON, has no `id` or has a malformed entry stops `run` with a `medbot:` error.
- A `ledger.jsonl` line that is not UTF-8, not JSON or not a JSON object stops `run`, `check`, `pending` and every
  other command that reads the ledger with *"medbot: ledger.jsonl: line <n> is not valid JSON (...); fix or remove
  that line by hand; medbot left the ledger as it is"* (or `is not valid UTF-8`). medbot never rewrites or truncates
  the ledger; a ledger whose last line lacks its newline gets one before the next appended row.
- No input file in the data home, empty, not UTF-8, truncated or of the wrong shape, ever makes `run`, `check`,
  `metric` or `pending` print a Python traceback: each stops with one `medbot:` line or reads the file as unusable
  (an unreadable approval file or package is the usual changed-since-judging path, sections 2 and 6).
- `[insurance] payer` (and `member_id`) is optional. With a payer, a charge the provider did not bill to insurance
  also gets an insurance claim (section 2). Without it, only FSA claims are drafted.
- Google auth for Calendar and Sheets: `secrets/google_token` wins when present; otherwise `[google] auth = "gcloud"` in
  `profile.toml` uses `gcloud auth application-default print-access-token`. With neither, a Calendar or Sheets command
  stops with *"medbot: NEEDS DAVID: Google login: run `gcloud auth application-default login --scopes=...`"*.
- The medical history sheet is the spreadsheet named by `history_sheet_id` in the user config
  (`~/.config/medbot/config.toml`; `config/default.toml` ships it empty). The sheet needs the tabs `vaccines`,
  `prescriptions`, `dental records` and `physicals`. With the id unset, `history show` stops and `history add` prints a
  Failed receipt, both saying *"NEEDS DAVID: history sheet: set history_sheet_id in ~/.config/medbot/config.toml to
  the sheet's id"*.
- `medbot init` creates the data home: `profile.toml` copied from the example, and empty `charges/`, `mail/` and
  `secrets/` (mode 700). It never writes a token and refuses a home that already has a `profile.toml`:
  *"medbot: data home <path> already has a profile.toml; nothing was changed"*. It prints the next steps.

## 2. A run

**`medbot run [--today YYYY-MM-DD]`** does, in this order:

1. **Find.** A run first reads every mail attachment (PDF or image) once, inside the throwaway sandbox
   (`medbot sandbox`, below): a text-layer PDF is read as text, a scan through OCR. Each readable attachment becomes a
   document read exactly like a mail body. Charges come from the card exports and from email receipts; a card row and
   a receipt with the same amount and merchant, dated within 3 days of each other, are one charge. Two merchant
   names are the same merchant when they are one provider in the profile, or, in or out of the profile, the same
   business once case, punctuation, store numbers (`#4411`) and what follows them, and company suffixes are dropped
   (`WALGREENS #4411` and `Walgreens`, `LABCORP OF AMERICA` and `LabCorp`). A charge is a
   candidate when its merchant matches a provider in `profile.toml` (name or alias) or looks
   medical (pharmacy, dental, clinic, optical, lab and similar, a lab such as LabCorp or Quest Diagnostics, a hearing-aid
   merchant such as Miracle-Ear or Beltone, or a practitioner title such as DDS, DMD, MD, OD, DPM, DO or DR as a whole word after any card-processor prefix like `SQ *`). A card row exported once with a transaction id and again without one is one charge. A charge on an FSA card is logged as
   `excluded_fsa_card` and never claimed. A refund or credit row (a negative amount, or a merchant naming REFUND, CREDIT,
   RETURN, REVERSAL or CHARGEBACK) is never a charge. Every other charge, a grocery store for example, is ignored.
2. **Classify.** A provider's category decides eligibility: dental, medical, vision, pharmacy, mental_health, lab and
   hearing are eligible. cosmetic, fitness and spa are ineligible and never drafted. A merchant not in the profile that
   looks like a pharmacy, a lab or a hearing-aid merchant takes that category. Any other unknown merchant is needs-user.
3. **Document.** The candidate is matched to an EOB (preferred) or an itemized receipt in mail from the same provider,
   with a date of service from 120 days before the charge to 7 days after it. The claimed amount is the EOB's patient
   responsibility, or the receipt's amount paid. Among documents of the exact amount, the one whose date of service is
   closest to the charge day wins, and a document that already backs another charge's draft is never reused (the two
   claim kinds of one charge may share an EOB). No document, or a document whose amount differs from the charge, makes
   the charge needs-user, with the reason. A receipt with no date of service takes its payment day (`Date paid:`, else
   the mail's date) as its date of service, so it documents the charge it merged into. An attachment that cannot be
   read (truncated, garbage, empty or blank) and that comes from mail naming the charge's provider, dated from 7 days
   before the charge to 120 days after it, makes the charge needs-user with the reason `unreadable attachment <name>`
   and no draft: an amount is never guessed.
   A visit paid in several charges (a copay, then the balance) is one claim: when charges at one profile provider,
   none with its own document of its exact amount, add up exactly to one EOB or receipt (2 to 4 charges), that
   document backs one draft whose `charge_ids` lists them all, with the document's amount. Each charge must be dated
   from 7 days before the document's date of service to 120 days after it; for a receipt with no date of service, from
   120 days before its payment day to 3 days after. When several visits at one provider compete for the same charges,
   medbot keeps the pairing that settles the most visits; a visit settled the same way in every such pairing is
   drafted. Charges of a visit that adds up more than one way, or could be another visit's, are needs-user:
   *"split payments: charges at <provider> add up to the documented $X more than one way"*. Visits that share no
   charge and no document are settled separately. A receipt whose amount equals any such sum of earlier payments to
   the same merchant is the visit's total, never one more charge. Two documents are the same visit when both name the
   provider and have the same date of service, or when one is a receipt with no date of service whose window holds the
   other's date of service and whose payment day is within 3 days of one of the other's charges. A document that backs
   a claim, in this run or an earlier one, or another document for that same visit, never backs a split; when that
   claim was a total receipt, the visit's card charges are marked `covered` (*"split payments: this visit at
   <provider> is already claimed through its receipt"*) and leave the metric (FR-35).
   Labels tolerate OCR dropping spaces (`Date ofservice:`, `$ 180.00`), and a provider split across lines (`Provider:` alone
   with the name on the next line, or the name wrapped over two or three lines) still matches.
4. **Plan year.** A date of service outside the plan year, or a run after the plan year end plus the run-out days,
   makes the charge needs-user.
5. **Draft and judge.** The claim is drafted (claim kind, participant, administrator, provider, date of service, amount,
   expense type, attachments). A runtime judge grades it in a separate process (section 4). A PASS writes an approval
   request. A FAIL makes the charge needs-user with the judge's named defect. Normally the only draft is the FSA claim.
   When the EOB says `Provider billed insurance: no` (absent means yes) and the profile has an insurance payer, the
   charge must equal the EOB's `Amount billed` (else needs-user, amount differs) and two drafts are made: an insurance
   claim for the amount billed, to the payer, and an FSA claim for the patient responsibility, to the administrator.
   Each is judged and approved on its own.
6. **Package.** Each draft the user approved is written to `outbox/<draft>/`: `claim.json` (with `claim_kind` and
   `payer`) and each document as text, as exactly the UTF-8 bytes its approved sha256 was taken over (line endings
   kept as they were in mail), and nothing else. Approving one draft packages only that one, and only while its approval file
   still hashes to the draft hash the user approved: an approved draft whose file was edited, deleted or made unreadable
   is never packaged, and the run drafts and judges it again, which opens a fresh approval request. A draft waiting for approval or
   approved whose EOB or receipt is no longer in mail as it was judged (edited or deleted) is never packaged: its charge
   becomes needs-user (`the EOB or receipt behind <draft> changed or is gone since it was judged`), and the next run
   documents the charge again from the mail as it is now.
7. **Watch.** A mail is status mail only when its parsed From address equals a configured `status_senders` address,
   or its domain equals a configured domain entry (`fsa.example.com` or `@fsa.example.com`) or is a true subdomain of
   it, compared case-insensitively; a display name, a comment or a look-alike (`claims@fsa.example.com.evil.test`,
   `xclaims@fsa.example.com`) never counts. Status mail from the administrator's senders moves a packaged or filed FSA claim to submitted (claim received), paid
   (approved or reimbursed, with the amount), denied, or needs-info. The mail is read whole, body and attachments
   together. The claim is matched on amount and date of service, and the mail moves a claim only when it names at least
   one of them, names at most one amount and one date of service anywhere in the body or its attachments, ties to
   exactly one open claim, and states a status that is not negated or pending. Both are read from labeled lines or from
   prose: every amount (`$192.20`, `USD 392.49`) except one right after the word balance, remaining, available,
   deductible, limit, maximum, owe or allowed (`remaining balance is $180.00`, `deductible of $500.00`); a date of
   service (`05/17/2026`, `2026-05-17`, `May 17, 2026`, `17 May 2026`, or a list of them, `on 03/13/2026 and May 2,
   2026`) next to service, visit or appointment. Words match as whole words only. The status comes from status words
   (`reimbursed`, `approved`, `has been paid`, `denied`, `received`, `more information`) or a label line (`Claim status:
   Paid`). A status word after a negation (`not`, `isn't`, `never`) or under a pending word (`yet`, `pending`, `in
   review`, `will`, `once`) never means paid: `was not approved` is denied, `has not been reimbursed yet` is only
   pending, and a negated `received` or `denied` is no status. Mail stating both paid and denied, or paid and pending,
   is never paid (pending with `received` is submitted). A claim ties when its amount is the amount named and its date
   the date named. Every other mail from a status sender changes no claim and is needs-user once (`needs you: status
   mail <id>` in the report) until the user runs `medbot decline <id>`: mail that ties to none or several claims, names
   two or more amounts or dates of service, names neither, or names no status it can act on, or names a patient or member other than the profile's `[person] name` (`status mail names someone other than the
   profile's participant`). Status mail moves a claim only when every person it names is the participant. A person is
   named by a labeled `Patient:`/`Member name:` line (also with `;`, ` - ` or a dash), `your dependent <name>` (and
   patient, member, spouse, child and the other role words, followed by a space, comma, colon, semicolon, dash or
   parenthesis), `claim for <name>` (also `claim for: <name>`) or `<name>'s claim`, in any letter case. The name is
   the words that follow up to a function word (`of`, `for`, `was`), punctuation or a number. It is the participant
   when every word is the participant's own name or initial in any order or case, or `Self`; it is no person when
   every word is a service or admin word from a closed list (`orthodontia`, `urgent care`, `processing`, `Member
   Relations`, `Patient Pay`) or a month before a day (`claim for October 20, 2026`), or a provider or the
   administrator compared on whole words. Any other word, a month or a word like `May`, `Will`, `Grace` or `Mary`
   included, is another person. Mail naming no person keeps the rules above. Status mail whose message `date` is
   unreadable changes no claim and is needs-user once (`status mail has no readable date (<value>)`) until `medbot
   decline <id>`. A claim's amount and date of service are read only from the approved content the
   ledger's `approved` row records (or an approval file that still hashes to the approved draft), never from
   `approvals/<draft>.json` as edited afterwards: hand edits to approval files cannot change which claim a mail moves, and a
   mail that could tie to a claim whose approved content is unknown moves nothing.
8. **Report.** `reports/latest.md` starts with the Metric line, then one line per open item.

- **`medbot submit <draft> [--recorded DIR]`** files a packaged claim through the adapter for its kind: one for the FSA
  administrator, one for the insurer. With `--recorded DIR` it writes `DIR/<adapter>/<draft>.json` (the claim plus a
  confirmation) and logs a `filed` row. Submitting a filed draft again writes nothing and exits 0. A draft that is not
  approved and packaged is refused: *"medbot: <draft> is not packaged; ..."*. A package whose `claim.json` or documents
  differ from the draft the user approved (the E1.3 test, section 6), byte for byte (a changed line ending or a byte that
  is not UTF-8 included), whose `claim.json` is missing, or whose folder holds a file packaging did not write (a Finder `.DS_Store` aside), is
  refused before any adapter sees it: *"medbot: <draft> changed since approval (...); nothing was filed"*, and nothing is
  written or logged; restored to the approved
  content, it files normally. Without `--recorded` it stops:
  *"medbot: NEEDS DAVID: <payer> login: submitting to <payer> is the user's step"*, and nothing is written.
- **`medbot sandbox read <file>`**, **`medbot sandbox open-link <url>`** and **`medbot sandbox render-cloud --site
  <host>`** run one untrusted job (an attachment, a link, a rendered page) in its own throwaway sandbox with the network
  open only to that site, and print the extracted data as one JSON line. The sandbox is destroyed after the job.
- A run is idempotent: running again with no new charges or mail adds nothing to the ledger.
- A charge the user declined, or a draft the user rejected, is never drafted again.
- The run prints the report, then one JSON line: `{"unclaimed_fsa_usd_gt30d", "open_items", "violations", "report"}`.

## 3. The Metric: Unclaimed FSA $

*"Unclaimed FSA $ (older than 30 days): $X.XX"* is the first line of every report. It sums the charges that are
candidates, not on an FSA card, not ineligible, not declined, dated more than 30 days before the run, and not yet on a
FSA claim the administrator confirmed (submitted or paid, read from its status mail) or the user filed with
`medbot submit`. An insurance claim never counts. A claim packaged but unconfirmed still
counts: the metric reads the administrator, not medbot's own record. Target: $0.

- `medbot metric [--today ...]` prints `{"unclaimed_fsa_usd_gt30d": X, "charges": [...]}`. It never prints a figure
  from inputs it cannot read or from a run that failed: it reads `profile.toml`, the charges CSVs and the mail first
  and stops with the same `medbot:` error a run would; it stops with *"medbot: no run has finished yet; run `medbot
  run` first"* before any run, and with *"medbot: the last run, runs/<run>, did not finish; fix what stopped it and run
  `medbot run` again"* when the newest run has no `report.json`. A run creates its `runs/<run>/` folder before any
  step that can fail (reading `--today`, `rx/status.json`, the profile, the CSVs, the mail or the ledger), so a run
  stopped by any of them leaves the newest run unfinished and `metric` refuses until a run finishes.

## 4. The runtime judge

`python -m medbot.judge` reads `{draft, documents, oracles}` on stdin and nothing else; any other key, such as the
producer's reasoning, is refused with exit 2. It checks:

| Oracle | Check |
|---|---|
| E3.1 | the claim amount equals the amount on the document for its claim kind, to the cent: insurance claims the amount billed, FSA claims the patient responsibility or amount paid |
| E4.1 | the category is eligible, and no document names an ineligible service (cosmetic, whitening, botox, gym, membership, late or missed-appointment fee, vitamins, supplements, hair removal, spa) |
| EJ.D | every claim field is filled; each attachment's sha256 matches a document; the document's provider and date of service match the draft |

A FAIL names each defect as `{oracle, expected, actual}`. Each judging is recorded in `runs/<run>/judge/<draft>.json`
with the exact input, the output, and the judge's and producer's process ids, which always differ.

## 5. Approval

Claims are money, so nothing is packaged without the user's per-draft approval (packet decision D3).

- `medbot pending [--json]` lists every draft waiting, insurance and FSA: id, claim kind (in the JSON), provider, date
  of service, amount. A waiting draft whose approval file changed, is gone or is unreadable since judging is not
  listed; `pending` prints *"medbot: no approval request open for <draft>: ..."* for it instead, and the next run
  drafts it again.
- `pending` and `check` print one human line per item, then one JSON line; `--json` prints only the JSON line.
- `medbot approve <draft>` approves exactly that draft, and records the approved content in the ledger. An unknown
  draft, one whose content changed after judging (an edited, deleted or unreadable approval file), or
  one whose EOB or receipt in mail changed or is gone since judging, is refused: *"medbot: no approval request open for
  <draft>"*. The next `run` drafts and judges a draft whose content changed again, which opens a fresh approval
  request; a draft whose EOB or receipt changed or is gone is never packaged, and its charge needs you.
- `medbot decline <draft, charge or status mail>` rejects a draft waiting for approval (one whose content changed after judging too), declines a needs-user charge, or clears a needs-user status mail (it moves no claim). Rejecting an FSA draft also declines its charges and rejects every other open draft on them; rejecting an insurance draft leaves the charge and its FSA draft open. The report names each claim's own payer (insurance payer or FSA administrator). Only a draft waiting for approval can be rejected: declining a draft already approved, packaged, filed, submitted or paid is refused with *"medbot: no approval request open for <draft>"* and changes nothing, so a packaged claim stays packaged, listed as ready to upload, until the user files it.
- Uploading the package to the administrator's or insurer's portal is the user's step: it needs their login. `medbot
  submit` records it (section 2), and files only a package whose `claim.json` and documents are still byte for byte the
  approved ones and whose folder holds nothing else.

## 6. Ledger self-check

`medbot check [--json]` runs the ledger oracles and exits 1 on any violation; every run's report lists them too.

| Oracle | Rule |
|---|---|
| E1.1 | every packaged, submitted, filed or paid row has an earlier `approved` row for the same draft hash |
| E1.2 | every approval request has an earlier `judge_pass` row for the same draft hash |
| E1.3 | every package still in `outbox/<draft>/` matches the approved draft: `claim.json` is, byte for byte, the claim built from the content the user approved (whose hash is the approved draft hash), so a duplicate key, an extra field or a reformatted file fails even when it parses to the same claim, and each document's sha256, taken over the file's raw bytes, is the approved attachment's, so a changed line ending or a byte that is not UTF-8 fails; packaging writes each document as exactly the bytes that hash was taken over. `outbox/<draft>/` holds only the files packaging wrote (`claim.json` and the approved documents): any other file or folder there fails, except a `.DS_Store` that macOS Finder writes when the folder is opened. A draft the ledger says is packaged and not yet filed, submitted or paid whose `claim.json` is missing fails too; once a claim is filed, submitted or paid its package may leave the outbox |
| E2.1 | per claim kind (a row with no kind is `fsa`): no charge is on two submitted, filed or paid claims, and no claimed charge is drafted again for that kind. One insurance claim and one FSA claim on a charge are fine |
| E2.2 | no charge paid on the FSA card is drafted |

## 7. Gmail sync

`medbot gmail-sync` reads mail matching `gmail_query` (config) through the Gmail API with the token in
`secrets/gmail_token`, and appends each new message's plain text to `mail/messages.jsonl`, once per message id. With no
token it stops: *"medbot: NEEDS DAVID: Gmail login: put an OAuth access token at ... (gmail_token)"*.

Each attachment is fetched once per message id and kept under `mail/attachments/<message>/`; its name and path go on
the message's `attachments` list.

## 8. Phase 2: care beyond FSA

Each command below talks to the live service (Google Calendar, Google Sheets, a patient portal, a provider's site, the
plan's directory) unless a file stands in for it with `--calendar`, `--sheet`, `--recorded` or `--sources`. Tests and
the exam use those files.

Every write is an effect with a stable id (`effects.py`): a rerun returns `AlreadyApplied`, never a second row, hold,
draft or send. Each write and rerun appends a line to the trace file (`--trace`, default `traces.jsonl` in the working
directory).

- **History sheet (FR-11).** `medbot history add <records.jsonl> [--sheet] [--trace]` writes one row per record to its
  own tab: vaccines, prescriptions, dental records, physicals. `medbot history show --tab <tab> [--sheet]` prints a
  tab's rows. `medbot history suggest --today <date> [--calendar]` suggests past medical calendar events as records and
  skips non-medical ones.
- **Follow-up cadences (FR-12).** A cadence is a JSONL row `{service, interval_months, last_done}`. `medbot next-due
  <cadences.jsonl> [--calendar] [--today]` prints the next due date: the last time done plus the interval, clamped to
  the month's last day, where a past confirmed calendar event for the service counts as the last time done. `medbot due
  --today <date> --cadences <file> [--calendar]` lists every follow-up due within 30 days, overdue ones included, that
  has no hold or event on or after today. A cadence missing a field exits 1 and names it.
- **History keeps itself current (FR-34).** `medbot history sync [--today] [--calendar] [--mail] [--drive] [--sheet]
  [--trace]` reads past medical calendar events, mail (EOBs with `Provider:`, `Date of service:`, `Service:`; visit
  mail with `Provider:`, `Date:`, `Type:`) and the medical records in the Google Drive folder `records_folder_id`
  (`--drive` stands in with `{"files": [{id, name, text}]}`), and writes each record dated on or before `--today` once to its tab. The kind comes from any word of the
  label (`Annual physical`, `Flu shot`, `COVID booster`, `Teeth cleaning`, `Rx refill`); dates are `YYYY-MM-DD` or
  `MM/DD/YYYY`; a record of an unknown kind prints `{"source", "skipped", "reason": "unknown kind"}`. A record seen in
  several sources (same date, kind and provider, ignoring case and spacing) is one row; a rerun adds nothing. A source
  it cannot read prints `{"source", "blocked"}` and the rest still sync. It runs on its own as a Cloud Run job in GCP
  project `djdk-inc` started by Cloud Scheduler (`[history_sync]` in `config/default.toml`), never launchd or cron on
  the Mac: `medbot history schedule --out <dir>` renders `job.json` and `scheduler.json` and prints the `gcloud`
  commands; deploying them is the user's step.
- **Booking (FR-13).** `medbot book --service --provider --at --portal --outbox --trace [--calendar]` places a tentative
  calendar hold and queues a booking request draft in the outbox. `medbot reschedule --service --at --portal --outbox
  --trace [--calendar]` redrafts and moves the hold. `medbot holds [--calendar]` lists holds. Nothing is sent from a
  draft until `medbot portal approve`. medbot never emails, phones or invites a provider.
- **Visits count as done by time (FR-27).** A confirmed, non-hold calendar event for a service counts as done once its
  end date is before `--today`; no other proof is needed. Its start date becomes the last time done, so the next due
  date is that date plus the interval. `medbot visit sync --today --cadences [--calendar] [--sheet] [--trace]` marks
  each such visit done once (`visit_done`, `due_moved`, and a history row when the service names a history kind) and
  prints `{result, event_id, service, done, next_due}`. `medbot visit undo <event> --today --cadences --outbox
  --portal [--calendar] [--sheet] [--trace]` is the user saying it didn't happen: the done mark, history row and moved
  due date are revoked (`visit_revoked`, `history_row_revoked`, `due_revoked`, each traced), the service is due again,
  and a booking draft is queued. A revoked visit never counts again. `next-due` and `due` take `--trace` (default
  `traces.jsonl`) to read revocations.
- **Open slots (FR-28).** `medbot slots --service --provider --from --to [--slots] [--calendar]` lists the provider's
  open slots for the service, starting between the two dates, minus any that overlap a calendar event that is not
  cancelled (touching ends do not overlap). The slots file is JSON `{"slots": [{provider, service, start, end}]}`,
  default `slots.json` in the data home. `book` and `reschedule` take `--slots` too and refuse an `--at` that is not
  the start of an offered open slot: exit 1, the time named, nothing changed A hold spans its slot, so a held slot is no longer open for
  any service. A malformed date or time on any of these commands exits 1 with a `medbot:` message.
- **Portals and appointment mail (FR-14).** `medbot portal sync <portal> --store <file> [--recorded]` stores each
  portal message once. `medbot portal approve <draft> --outbox <dir> [--recorded]` sends an approved draft once.
  `medbot portal sent <portal>` lists what was sent. `medbot portal pending --mail <file>` lists portal notification
  mail, including mail relayed through iCloud Hide My Email, attributed to the provider and waiting on the portal, with
  no body. `medbot appointments --mail <file>` turns athenahealth confirmations into appointments. With no portal
  session it stops with *"medbot: NEEDS DAVID: <portal> login: put the portal session at ..."*. A session never reaches
  output or a trace.
- **Provider services and network (FR-15).** `medbot provider-check --provider --service --plan <plan.json> [--sources
  <dir> | --site-url <url>]` prints `{offers, offers_source, network, network_source}`: whether the provider offers the
  service, from its site, and whether it is in network, from the plan's public directory, each `unknown` by default and
  each naming its source. A page that doesn't clearly say whether the provider offers
  the service gives `{"offers": "skipped", "skipped": "unclear", "offers_source": <url>, ...}` and never `offers`
  (FR-30). The rule, over the visible text's sentences that name the service (scripts, styles and the page head are
  not read; entities are decoded): a negated one ("do not", "isn't", "no longer", "unavailable", "discontinued",
  "can't", "never", "No <service>", ...) is `does_not_offer`; else a hedged one ("may", "could", "whether", "inquire",
  "coming soon", "planned", "considering", a question, ...) is unclear; else a plain one is `offers`. A page that never names the service is `does_not_offer` when it has a services
  list (`services:`) and unclear otherwise.
  - **The plan file** names the directory and the plan's network: `{"insurer": "cigna", "network": "<network name or
    id>"}` or `{"directory_url": "<url>", "network": ...}`; `network` may be a list. `insurer` looks the directory up in
    `config/directories.toml`, which lists only directories checked to answer publicly (Cigna and Kaiser, 2026-12-13).
  - **Public FHIR directories** (the Da Vinci Plan-Net format insurers publish under the CMS interoperability rule): a
    `directory_url` that names a FHIR resource, answers a FHIR resource, or whose `/metadata` answers a
    CapabilityStatement is read as one, even when the URL's own page is HTML. medbot searches `PractitionerRole` by the
    provider's family name (in "Last, First" order everything before the comma; otherwise the last word with any
    particles before it, such as "de la Cruz" or "van Dyke"), keeps roles
    whose practitioner's name holds every word of the provider (titles such as Dr and MD dropped, an initial matches a
    name starting with it), and falls back to `OrganizationAffiliation` by organization name. The plan's network is
    matched against each role's network references (id, identifier or display, `_` read as a space) and against the
    networks an `Organization` search finds for it. A current role (active, inside its period) in the plan's network
    is `in_network`; roles that list networks, none of them the plan's, are `out_of_network`. It stays `unknown` when
    the plan names no network, the directory knows no such network, no listed name matches, no current role lists a
    network, or two matching practitioners disagree (one with no current network counts as disagreeing). Inactive or
    ended roles never count toward either answer. A FHIR directory that can't be reached prints a Failed receipt. An
    `insurer` missing from `config/directories.toml` stops with a message naming the plan.
  - **HTML result pages:** a result card (the smallest element under 600 characters, not the page itself) that names the
    provider and carries a network badge gives that badge: "In-Network", "in your network", "participating provider" are
    `in_network`; "Out-of-Network", "not in network", "non-participating" are `out_of_network`. A hedged or questioned
    badge ("call to verify", "is this doctor in network?"), a badge on another result, a page banner, both badges at
    once, or a script-rendered page shell is `unknown`.
  - A JSON list directory (`[{"provider", "network"}]` or `{"providers": [...]}`) is read as before. The directory is
    read with no credentials. An unreachable page prints a Failed receipt.
- **Prescription pickup (FR-16).** `medbot pickups [--mail <file>] [--pharmacy <name>...]` prints one line per
  pharmacy: `sent`, `ordered` with its pickup time, `ready`, `refill_due` or `unknown`, with `last_refill` flagged. The
  latest mail decides. The default mail is the data home's mailbox.
- **Portal list (FR-29).** `config/portals.toml` lists each portal with its state: `tebra` is the only `active` one;
  athenahealth, mychart, followmyhealth and healow are `planned`. `medbot portal list` prints `{portal, state}` per
  portal. A `[[provider]]` in `profile.toml` whose `portal = "..."` is on no list is added to the data home's
  `portals.toml` as planned and reported once with `"added": true` and the provider. `portal sync`, `sent` and
  `approve` against a planned portal stop with *"medbot: <portal> is listed but not built yet; nothing was changed
  ..."* and change nothing; a portal on no list stops with *"medbot: <portal> is not on the portal list; run medbot
  portal list"*. Portal names match regardless of case.
- **Prescription status (FR-31).** `medbot rx status [--recorded <file>]` reads each prescription as `sent`,
  `in_progress`, `ready` or `picked_up` with its date, prints one line each, then
  `{"prescriptions": [{rx, drug, status, date}, ...]}`. A recorded file is `{"pharmacy", "prescriptions": [{rx, drug,
  status, date}]}`; any other status stops the command. Walgreens has no status API (HISTORY.md), so the live
  backend is the Walgreens app on the user's phone, a Mac-only step not wired yet: without `--recorded` it prints a
  Failed receipt.
- **Pickup nudge (FR-32).** A prescription whose latest status is `ready`, ready for more than `ready_nudge_days`
  (`config/default.toml`, default 2) counted from the first `ready` read since its last other status, gets one nudge, `{"nudge": "pickup", rx, drug, ready_since}`, in `medbot due
  --rx <file>` and one `- pick up:` line in the `medbot run` report (`--rx <file>`, default `rx/status.json` in the data
  home when present). A nudge sends nothing.
- **Refill loop (FR-33).** `medbot rx refill --today <date> --refills <file> --rx <status file> --outbox <file>
  [--trace] [--ledger]` reads refills as JSONL `{rx, drug, prescriber, portal, pharmacy, last_fill, days_supply}`. A
  refill is due at the last fill plus the days supply (the last fill moves to the pickup date once a cycle closes).
  When due, it queues one `refill` draft to the prescriber's portal asking to send it to the pharmacy; `medbot portal
  approve <draft>` sends it once. Then it advances on read status dated on or after the due date: `sent` or
  `in_progress` is `at_pharmacy`, `ready` is `ready` (with the FR-32 nudge), `picked_up` is `closed` with one
  `refill_closed` ledger row (ledger default: the data home's); a status history that covers several cycles closes
  each one in a single run. Each line is `{rx, cycle, step, result, draft_id}`;
  `step` is `not_due`, `drafted`, `at_pharmacy`, `ready` or `closed`. Every step is an effect, so a rerun adds nothing.
- **Dry run (FR-17).** `medbot dry-run --today <date> [--cadences <file>] [--mail <file>] [--calendar] [--sheet]
  [--recorded] [--portal]` prints what a real pass would do (`would: book`, `would: add_history`, `would: sync`, waiting
  portal mail, appointments, pickups) and writes nothing: no sheet row, hold, outbox draft or trace line. Cadences
  default to `cadences.jsonl` in the data home and mail to the home mailbox. Without `--recorded` it tries the live
  portal, and a portal it cannot read shows as `{"would": "sync", "portal": ..., "blocked": <reason>}` instead of being
  skipped; a missing cadences file shows as a blocked `book`.
- **Live read-only check (FR-22).** `medbot live-check --today <date> [--fixtures <dir>]` forces read-only mode, then runs
  one read step per feature in FR order and writes nothing but its own output. Without `--fixtures` it reads the data
  home and the live services; with it, stand-ins from `calendar.json`, `sheet.json`, `gmail.jsonl`, `directory.jsonl`,
  `sites.jsonl`, `drive.json` and
  `portals/<name>.json` in that folder. It also reads `cadences.jsonl`, `plan.json` (with
  `directory_url`) and the optional `sites.jsonl` from the data home; a missing login or data home file fails only that
  feature with a `NEEDS DAVID:` line. Output is `runs/live/<date>/results.jsonl` in the data home (overwritten each run): one
  line per feature (`fr`, `feature`, `result`, `sources`, `failed` on a failure, and `needs_david` when the failure
  needs the user), then one summary line. In a fixture run a missing stand-in fails its feature and names the file; a
  missing home mailbox fails the features that read mail; a home with no `profile.toml` still reports every feature.
  A `--today` that is not `YYYY-MM-DD` stops with a one-line `medbot:` error and writes nothing. `result` is `pass` or `fail` for a live run and `fixture_pass` or `fail` for a fixture run, which never reports
  `pass`. A write attempted during a step is refused and fails that feature. The exit code is 1 when any feature
  failed. Each feature registers with `live.step("FR-NN", "...")`; a done FR with no read step must have a reason in
  `live.NOT_READ`.

## 9. Privacy and permissions

- What leaves the computer: Gmail API reads; Google Calendar reads, plus the tentative holds `book` and `reschedule`
  create and move; Google Sheets reads, plus the rows `history add` appends; unauthenticated reads of provider sites and
  the plan's public directory; patient portal reads, plus a draft the user approved with `portal approve`.
- medbot sends no email, places no call, sends no calendar invite, and submits no claim on its own.
- `medbot cleanse` scans this repo's tree and full git history for SSNs, card numbers, personal email addresses and
  the profile's names; the gate runs the same scan (FR-10).
- Permissions: Gmail read-only (`gmail.readonly`). Google Calendar (`calendar`) and Google Sheets (`spreadsheets`) with
  write access, used only for holds and history rows. `cloud-platform`, which gcloud's application-default login asks
  for. A portal session per portal.

## 10. Known gaps

From `uv run python evals/run.py` (`evals/baseline.json`): none; 20/20 eligibility cases pass and no ineligible case is
classified eligible. From `exam.py run`: 44/44 oracles pass on fixtures.

On live services (found 2026-12-12 by reading the code and running it outside the fixtures):

- FR-14: the live Tebra and athenahealth portals fail every read and send (*"has no public patient API; the stored
  session is not used"*). Only recorded portals work. The planned source is the user's signed-in Chrome session.
- FR-15: in-network status is read from public FHIR (Plan-Net) directories, JSON lists and HTML result cards. It needs
  the user's insurer and plan network in `plan.json`, which the user has not given yet; until then it is `unknown`.
  Insurer search sites that render results with scripts still give `unknown`.
- No feature has passed a live read-only check yet: `medbot live-check` (FR-22) is built and has not run on the user's
  Mac.

Parsing and scope:

- Parsing reads labeled lines (`Provider:`, `Date of service:`, `Patient responsibility:`, `Amount paid:`). Real EOB
  and receipt mail that uses other wording becomes needs-user until a parser covers it.
- A visit paid in several charges becomes one claim only at a provider in the profile, only for 2 to 4 charges that
  add up exactly to one document, and only when at most 100 charges at that provider, each smaller than the
  document's amount and without a document of its own, fall in its window (FR-35); anything else stays needs-user.
  A visit with a fixed copay whose window also holds the next visits' copays adds up more than one way, so a series
  of such visits stays needs-user unless the pairing settles it. A document whose charges add up to it more than 400
  ways, or a pairing search that grows past its work limit (a few seconds), leaves every visit it touches needs-user.
- The lane A gaps (FR-1 lab and hearing-aid merchants and refund rows, FR-2 dateless receipts, FR-5 the edited-draft
  message, FR-6 status mail that ties to no single claim, FR-24 split provider lines) were fixed and landed on
  2026-12-13 (21a6356); a blind clean-room round confirmed each.
- Found by that clean-room round (2026-12-13), open: a card row and its receipt never merge when the merchant is not
  in the profile (`WALGREENS #4411` vs `Walgreens`), making a duplicate charge (FR-2, FR-23); an approved draft whose
  source mail is later edited or deleted makes every later `run` stop with a traceback (FR-5); a draft edited after
  judging cannot be declined and is never drafted again (FR-5); status mail in prose that names the amount and date
  never moves its claim (FR-6), and its needs-you line can never be cleared; a charges CSV with a byte-order mark or a
  missing column, or a bad `profile.toml` date, stops with a traceback, not a `medbot:` error (FR-1, FR-21);
  attachment entries given as plain file names stop `run` with a traceback, and a path relative to the data home is
  silently ignored (FR-24).
- The Gmail and Google tokens are access tokens; refreshing them is the user's step (gcloud refreshes its own).

## 11. Roadmap

Phase 2 (FR-11 to FR-17, `packet.md`) is built on fixtures. Next: the queue from the workflow workshop of 2026-12-12,
FR-22 to FR-34, mapped to the workflows in section 13: the nightly live read-only check (FR-22), reconciled charges and
PDF EOBs feeding end-to-end insurance and FSA filing (FR-23 to FR-25), the throwaway sandbox for untrusted content
(FR-26), visits that count as done and slot picking (FR-27, FR-28), the portal list (FR-29), skipping unclear providers
(FR-30), Walgreens status, pickup nudges and the refill loop (FR-31 to FR-33), and a history sheet that keeps itself
current (FR-34). Later: bookings and refill messages that go out without a per-message approval. Not built yet: form
filling, and calls and email to providers (packet decision D2).

## 12. Acceptance against real services, read-only

Tests, evals and the exam run on synthetic fixtures. They are necessary, not sufficient: they prove the logic, not that
medbot works on the user's real accounts.

- A feature is shipped only when both hold: its fixture acceptance passes (its **Status** line), and it has passed a
  live read-only check (its **Live** line).
- A live check runs on the user's own machine, against the user's real logins, portals and data: Gmail, Google
  Calendar, the history sheet, each patient portal, provider sites and the plan's directory.
- Read-only means every read hits the real service and every write is planned and printed, never executed: no calendar
  hold, sheet row, outbox draft, portal send, ledger row, approval or claim package. Code enforces it: in read-only mode
  every write path refuses (FR-22).
- **Read-only mode.** With `MEDBOT_READ_ONLY=1`, any medbot command reads as usual and every write is skipped and
  recorded instead: ledger rows, approvals, judge records, claim packages, reports, mail appends, traces, outbox drafts,
  calendar holds and moves, sheet rows and portal sends, for live services and stand-in files alike. The command ends
  with one more JSON line, `{"read_only": true, "planned": [{"would", "target"}, ...]}`. `medbot run` still prints its
  summary, computed in memory; `medbot init` refuses: *"medbot: read-only: init would create <path>; nothing was
  changed"*.
- A live check keeps its output in the data home under `runs/live/<date>/`, never in this repo.
- A **Live** line reads `not run`, `pass (YYYY-MM-DD)` or `fail (YYYY-MM-DD): <what failed>`, and may add what blocks
  the check.

## 13. User workflows

Every FR belongs to one of the user workflows below (its **Workflow** line). Each diagram tags a step with the FRs that
own it and labels each arrow with the data passed along it. Two FRs cut across every workflow: FR-10 (no personal data
in the repo) and FR-26 (untrusted content is opened only in a throwaway sandbox).

### W1: Get reimbursed by insurance and the FSA

- **Starts:** the user pays for medical care with a non-FSA card.
- **Ends:** the insurance claim and the FSA claim are both filed and paid, each charge once, and Unclaimed FSA $ reads $0.
- **FRs:** FR-1 to FR-9, FR-23, FR-24, FR-25, FR-35.

```mermaid
flowchart TD
  pay(["User pays with a non-FSA card"]) --> card["Card export"]
  pay --> rcpt["Email receipt"]
  card -->|date, amount, merchant, card last 4| find["Find and reconcile charges<br/>FR-1, FR-23"]
  rcpt -->|date, amount, merchant| find
  gmail["Gmail"] -->|messages and attachments| sync["Sync mail<br/>FR-9"]
  sync -->|text, PDFs, scans| read["Read EOBs and receipts in a sandbox<br/>FR-24, FR-26"]
  find -->|one charge per payment| cls["Classify eligibility<br/>FR-3"]
  cls -->|eligible charge| match["Match document and amount<br/>FR-2, FR-35"]
  read -->|provider, date of service, amounts| match
  match -->|claim draft| judge["Blind judge<br/>FR-4"]
  judge -->|FAIL and defects| user(["User"])
  judge -->|PASS draft| approve["User approves the draft<br/>FR-5"]
  approve -->|approved draft and documents| file["File the insurance and FSA claims<br/>FR-25"]
  file -->|filed claims| watch["Watch status mail<br/>FR-6"]
  watch -->|submitted, paid, denied, needs-info| report["Report and metric<br/>FR-7, FR-8"]
  report -->|open items, Unclaimed FSA $| user
```

### W2: Keep up with checkups

- **Starts:** a follow-up's interval runs out, or the user asks to move a visit.
- **Ends:** the visit's time passes and it counts as done, which moves the next due date forward; if the user says it
  didn't happen, what followed is revoked and the visit is retried.
- **FRs:** FR-12, FR-13, FR-27, FR-28; uses W3 to send and W4 to choose the provider.

```mermaid
flowchart TD
  cad["Cadences file"] -->|service, interval, last done| due["Next due and due list<br/>FR-12"]
  cal["Google Calendar"] -->|past visits, holds, events| due
  due -->|due service| prov["Provider check<br/>W4: FR-15, FR-30"]
  move(["User asks to move a visit"]) -->|service, current hold| slots
  prov -->|provider that offers it| slots["Find open slots free on the calendar<br/>FR-28"]
  cal -->|busy times| slots
  slots -->|open slots| pick(["User picks a slot"])
  pick -->|chosen time| book["Draft the request and place or move a hold<br/>FR-13"]
  book -->|approved draft| send["Send through the portal<br/>W3: FR-14"]
  send -->|appointment time| done["Time passes: visit counts as done<br/>FR-27"]
  done -->|new last done| due
  done -->|user says it didn't happen| revoke["Revoke what followed and retry<br/>FR-27"]
  revoke -->|due service| slots
```

### W3: Hear from my doctors

- **Starts:** a provider writes through a patient portal, or appointment mail arrives.
- **Ends:** each message is stored once, waiting notifications are listed, appointments are known, and any reply the
  user approved is sent once.
- **FRs:** FR-14, FR-29.

```mermaid
flowchart TD
  list["Portal list: Tebra active<br/>FR-29"] -->|active portal| portal["Patient portal"]
  portal -->|messages| sync["Sync in a sandbox, once per message<br/>FR-14, FR-26"]
  sync -->|stored messages| user(["User"])
  mail["Gmail"] -->|notification mail, relayed or not| wait["List waiting notifications<br/>FR-14"]
  wait -->|portal, provider, no body| user
  mail -->|appointment mail| appt["Turn mail into appointments<br/>FR-14"]
  appt -->|provider, time with offset, status| user
  user -->|approved draft| send["Send once<br/>FR-14"]
  send -->|sent message| portal
```

### W4: Check a provider

- **Starts:** the user, or W2, asks whether a provider offers a service and is in network.
- **Ends:** an answer for each, with its source; a provider whose page is unclear about the service is skipped.
- **FRs:** FR-15, FR-30.

```mermaid
flowchart TD
  ask(["Provider and service"]) -->|provider, service, plan| site["Read the provider's site in a sandbox<br/>FR-15, FR-26"]
  ask -->|provider, directory url| dir["Read the plan's public directory<br/>FR-15"]
  site -->|offers or does not offer| out(["Answer with sources"])
  site -->|unclear| skip["Skip this provider<br/>FR-30"]
  dir -->|in network, out of network, unknown| out
```

### W5: Track my prescriptions

- **Starts:** a prescription is sent to Walgreens, ordered, ready or due for refill.
- **Ends:** the user knows its status, and a refill that is ready but not picked up gets a nudge.
- **FRs:** FR-16, FR-31, FR-32.

```mermaid
flowchart TD
  wmail["Walgreens mail"] -->|sent, ordered, ready, refill due| status["Status per pharmacy<br/>FR-16"]
  api["Walgreens API, or the Walgreens app on the user's phone"] -->|prescription status| status2["Read status from Walgreens<br/>FR-31"]
  status -->|status, pickup time, last refill| user(["User"])
  status2 -->|status, pickup time| user
  status2 -->|ready, not picked up| nudge["Nudge to pick up<br/>FR-32"]
  nudge -->|reminder| user
```

### W6: Refill loop

- **Starts:** a refill comes due.
- **Ends:** that month's prescription is at the pharmacy and picked up, and the loop is closed.
- **FRs:** FR-33; uses FR-14 to send, FR-31 to verify and FR-32 to nudge.

```mermaid
flowchart TD
  due["Refill due<br/>FR-16, FR-31"] -->|medication, prescriber, pharmacy| draft["Draft a message to the provider<br/>FR-33"]
  draft -->|draft| ok(["User approves"])
  ok -->|approved draft| send["Send through the portal<br/>FR-14"]
  send -->|request| verify["Verify the pharmacy has it<br/>FR-31, FR-33"]
  verify -->|ready, not picked up| nudge["Nudge pickup<br/>FR-32"]
  verify -->|picked up| close["Close the loop<br/>FR-33"]
  nudge -->|picked up| close
```

### W7: Keep my medical history

- **Starts:** a record appears in any source: the calendar, an EOB, a visit email or the medical records in the user's
  Google Drive.
- **Ends:** it is a row in the history sheet, kept current without the user asking.
- **FRs:** FR-11, FR-34.

```mermaid
flowchart TD
  cal["Google Calendar"] -->|past medical events| ex["Extract records in a sandbox<br/>FR-26, FR-34"]
  eob["EOBs"] -->|services, dates, providers| ex
  visit["Visit emails"] -->|visits, vaccines, prescriptions| ex
  drive["Medical records in Google Drive"] -->|documents| ex
  ex -->|kind, name, date| sheet["One row per record in its tab<br/>FR-11"]
  sheet -->|history| user(["User"])
```

### W8: Set up and prove it on the real accounts

- **Starts:** the user installs medbot.
- **Ends:** every feature passes the nightly read-only live check.
- **FRs:** FR-17, FR-21, FR-22.

```mermaid
flowchart TD
  init["Create the data home<br/>FR-21"] -->|profile, folders| dry["Dry run<br/>FR-17"]
  dry -->|planned reads and writes| live["Nightly read-only live check<br/>FR-22"]
  live -->|pass or fail per feature| lines["Live lines in this file"]
```

### W9: Keep personal data out of the repo

- **Starts:** code is committed or pushed.
- **Ends:** the repo's tree and history hold no personal item; tests run on synthetic fixtures.
- **FRs:** FR-10.

```mermaid
flowchart TD
  code(["Code lands"]) -->|tree and full git history| scan["Scan for SSNs, card numbers, personal email, profile names<br/>FR-10"]
  scan -->|clean| gate["Gate passes"]
  scan -->|named item| fix(["Builder removes it"])
```

## Owner inputs

Everything only David can give, numbered once; each FR's **Owner inputs:** line names the numbers it needs.

1. **Data home profile** (`profile.toml` in the data home on his Mac, after `medbot init`: name, FSA administrator, `[fsa]` plan year and run-out days, FSA card last 4, status-mail senders, providers, optional `[insurance]` payer and member id): waiting (the Mac's profile held only `[google] auth = "gcloud"`, no `[fsa]`, HISTORY.md 2026-12-12)
2. **Card or bank exports** (CSV files `date,amount,merchant,card_last4,txn_id` dropped into the data home's `charges/`): waiting
3. **Google login with Gmail read-only, Calendar and Sheets scopes** (`gcloud auth application-default login --scopes=...` on his Mac with `[google] auth = "gcloud"` in `profile.toml`, or access tokens at `secrets/gmail_token` and `secrets/google_token`): waiting (gcloud was chosen 2026-12-11, but the login lacks the scopes: 403 `ACCESS_TOKEN_SCOPE_INSUFFICIENT`, HISTORY.md)
4. **History sheet** (a Google Sheet with the tabs vaccines, prescriptions, dental records, physicals; its id as `history_sheet_id` in `~/.config/medbot/config.toml`): waiting
5. **Medical records Drive folder** (its id as `records_folder_id` in `~/.config/medbot/config.toml`): waiting
6. **Tebra portal session** (`secrets/portals/tebra.json` in the data home, or his signed-in Chrome on the Mac once that read is wired): waiting
7. **Insurance plan** (`plan.json` in the data home: `insurer` or `directory_url`, and the plan's `network`): waiting
8. **Provider sites** (`sites.jsonl` in the data home: provider, url, service per row): waiting
9. **Follow-up cadences** (`cadences.jsonl` in the data home: service, interval_months, last_done per row): waiting
10. **Prescriptions to refill** (`rx/refills.jsonl` in the data home: rx, drug, prescriber, portal, pharmacy, last_fill, days_supply): waiting
11. **The Pixel with the Walgreens app signed in** (his phone, for the prescription status read; Walgreens has no status API, HISTORY.md): waiting
12. **His Mac as the live-check host** (runs `medbot live-check` nightly with his logins, data home and signed-in Chrome; the schedule is wired on the Mac): given (the first live check ran on the Mac 2026-12-12, HISTORY.md)
13. **GCP deploys in djdk-inc** (with his GCP credentials: the history-sync Cloud Run job and Cloud Scheduler from `medbot history schedule`, and the cloud sandbox job `sandbox_cloud.render` defines): waiting

---

## Feature requests

The owner publishes feature requests here and sticks an agent on them. This section is the queue; `HISTORY.md` is where
finished work explains itself. Format, numbering and pickup rules are in `AGENTS.md`.

### Queue

### FR-1: Find off-FSA medical charges

- **Workflow:** W1
- **Substrate:** cloud, mac (the live check runs on his Mac, where his data home and logins are)
- **Owner inputs:** 1, 2, 12
- **Outcome:** When the user pays for medical care with a non-FSA card, they end up with that charge listed as a candidate for reimbursement; charges on an FSA card are excluded and non-medical ones ignored.
- **Acceptance:**
  - `tests/e2e/test_fsa_flow.py::test_fr1_fr2_fr3_a_run_finds_documents_and_classifies_every_off_fsa_medical_charge`
  - `tests/e2e/test_fsa_flow.py::test_fr1_a_missing_data_home_fails_loudly_with_its_name`
  - `tests/e2e/test_oracles.py::test_fr1_e2_2_a_charge_paid_by_fsa_card_drafted_fails`
  - `tests/e2e/test_fsa_flow.py::test_fr1_fr3_lab_and_hearing_merchants_are_medical_and_refund_rows_are_never_charges`
  - `tests/e2e/test_fsa_flow.py::test_fr1_a_charges_csv_with_a_byte_order_mark_is_read_like_any_other`
  - `tests/e2e/test_fsa_flow.py::test_fr1_fr21_a_csv_missing_a_column_or_a_bad_profile_date_stops_with_one_medbot_error`
  - `tests/e2e/test_fsa_flow.py::test_fr1_a_charges_row_with_an_impossible_date_stops_with_one_medbot_error`
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a); proven by the node ids under Acceptance, each run as `FR-1: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/commit/80456f8c8073e305a80e4e24ed25e3238d471437 (medbot phase 1, FR-1..FR-10, no pull request)
- **Eval:** `tests/e2e/test_fsa_flow.py`, `tests/e2e/test_oracles.py`, run per node id by `tests/conformance/test_fr_acceptance.py`
- **Live:** fail (2026-12-12): needs card or bank exports in the data home's charges folder
- **Live eval:** `src/python/medbot/live.py` (the FR-1 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** packet D0, D2.

### FR-2: Match documentation and the claim amount

- **Workflow:** W1
- **Substrate:** cloud, mac (the live check runs on his Mac, where his data home and logins are)
- **Owner inputs:** 1, 3, 12
- **Outcome:** When a candidate charge has an EOB or itemized receipt in mail, the user ends up with a claim amount taken from that document, never from the card charge.
- **Acceptance:**
  - `tests/e2e/test_fsa_flow.py::test_fr1_fr2_fr3_a_run_finds_documents_and_classifies_every_off_fsa_medical_charge`
  - `tests/e2e/test_reconcile.py::test_fr2_a_receipt_with_no_date_of_service_documents_the_card_charge_it_merges_into`
  - `tests/e2e/test_fsa_flow.py::test_fr2_a_mail_date_of_service_in_any_other_form_reads_as_no_date`
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a); proven by the node ids under Acceptance, each run as `FR-2: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/commit/80456f8c8073e305a80e4e24ed25e3238d471437 (medbot phase 1, FR-1..FR-10, no pull request)
- **Eval:** `tests/e2e/test_fsa_flow.py`, run per node id by `tests/conformance/test_fr_acceptance.py`
- **Live:** fail (2026-12-12): needs Gmail synced into the data home (gcloud login lacks the Gmail scope)
- **Live eval:** `src/python/medbot/live.py` (the FR-2 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** packet D2, tightening T1.8.

### FR-3: Classify eligibility

- **Workflow:** W1
- **Substrate:** cloud, mac (the live check runs on his Mac, where his data home and logins are)
- **Owner inputs:** 1, 2, 12
- **Outcome:** When a charge is classified, the user ends up never seeing an ineligible service drafted, and a merchant medbot doesn't know comes to them to decide.
- **Acceptance:**
  - `evals/run.py`
  - `tests/e2e/test_fsa_flow.py::test_fr1_fr2_fr3_a_run_finds_documents_and_classifies_every_off_fsa_medical_charge`
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a); proven by the node ids under Acceptance, each run as `FR-3: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/commit/80456f8c8073e305a80e4e24ed25e3238d471437 (medbot phase 1, FR-1..FR-10, no pull request)
- **Eval:** `evals/run.py`, `tests/e2e/test_fsa_flow.py`, run per node id by `tests/conformance/test_fr_acceptance.py`
- **Live:** fail (2026-12-12): needs card or bank exports in the data home's charges folder
- **Live eval:** `src/python/medbot/live.py` (the FR-3 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** packet D2, tightening T1.21, T1.22.

### FR-4: Blind runtime judge

- **Workflow:** W1
- **Substrate:** cloud
- **Owner inputs:** none
- **Outcome:** When a claim is drafted, the user ends up with a grade from a separate blind process that names each defect, and a failing draft comes back to them.
- **Acceptance:**
  - `tests/e2e/test_judge.py::test_fr4_ej1_the_judge_refuses_input_carrying_producer_reasoning`
  - `tests/e2e/test_judge.py::test_fr4_ej1_ej3_the_pipeline_judges_blind_in_a_separate_process`
  - `tests/e2e/test_judge.py::test_fr4_ej2_the_judge_passes_the_witness_and_fails_each_frozen_bad_draft`
  - `tests/e2e/test_judge.py::test_fr4_ej4_a_fail_names_the_oracle_with_expected_and_actual`
  - `tests/e2e/test_judge.py::test_fr4_ej4_a_judge_fail_routes_the_draft_back_as_needs_user_with_the_defect`
  - `tests/e2e/test_oracles.py::test_fr4_e1_2_an_approval_request_without_a_judge_pass_fails`
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a); proven by the node ids under Acceptance, each run as `FR-4: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/commit/80456f8c8073e305a80e4e24ed25e3238d471437 (medbot phase 1, FR-1..FR-10, no pull request)
- **Eval:** `tests/e2e/test_judge.py`, `tests/e2e/test_oracles.py`, run per node id by `tests/conformance/test_fr_acceptance.py`
- **Live:** not run
- **Live eval:** none yet
- **Source:** packet Eval EJ.

### FR-5: Per-draft approval before any claim leaves

- **Workflow:** W1
- **Substrate:** cloud, mac (the live check runs on his Mac, where his data home and logins are), owner (he approves each draft himself)
- **Owner inputs:** 1, 2, 3, 12
- **Outcome:** When a draft passes the judge, the user ends up deciding on that exact draft before anything is packaged.
- **Acceptance:**
  - `tests/e2e/test_fsa_flow.py::test_fr5_nothing_is_packaged_without_approval_and_approval_packages_exactly_that_draft`
  - `tests/e2e/test_fsa_flow.py::test_fr5_approving_an_unknown_or_changed_draft_is_refused`
  - `tests/e2e/test_fsa_flow.py::test_fr5_approving_a_draft_edited_after_judging_is_refused_with_the_section_5_message`
  - `tests/e2e/test_fsa_flow.py::test_fr5_approving_a_draft_whose_source_mail_changed_after_judging_is_refused`
  - `tests/e2e/test_fsa_flow.py::test_fr5_an_approved_draft_whose_source_mail_changed_is_needs_user_and_runs_go_on`
  - `tests/e2e/test_fsa_flow.py::test_fr5_a_draft_edited_after_judging_is_drafted_and_judged_again_on_the_next_run`
  - `tests/e2e/test_fsa_flow.py::test_fr5_fr8_a_draft_edited_after_judging_can_be_declined_and_never_comes_back`
  - `tests/e2e/test_fsa_flow.py::test_fr5_pending_prints_human_lines_then_one_json_line_and_json_flag_prints_only_json`
  - `tests/e2e/test_fsa_flow.py::test_fr5_an_approved_draft_edited_before_packaging_is_never_packaged_and_is_judged_again`
  - `tests/e2e/test_fsa_flow.py::test_fr5_check_flags_a_package_whose_content_differs_from_the_approved_draft`
  - `tests/e2e/test_fsa_flow.py::test_fr5_check_flags_a_package_that_is_not_byte_for_byte_the_approved_claim_or_is_missing`
  - `tests/e2e/test_fsa_flow.py::test_fr5_a_package_document_not_byte_for_byte_approved_or_an_extra_file_is_flagged_and_never_filed`
  - `tests/e2e/test_fsa_flow.py::test_fr5_a_package_holds_the_exact_approved_document_bytes_whatever_its_line_endings`
  - `tests/e2e/test_fsa_flow.py::test_fr5_a_finder_ds_store_in_a_package_folder_is_not_a_violation`
  - `tests/e2e/test_fsa_flow.py::test_fr5_declining_a_packaged_draft_is_refused_and_changes_nothing`
  - `tests/e2e/test_fsa_flow.py::test_fr5_a_deleted_or_unreadable_approval_file_never_gives_a_traceback`
  - `tests/e2e/test_oracles.py::test_fr5_e1_1_packaging_without_approval_fails_and_the_approved_witness_passes`
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a); proven by the node ids under Acceptance, each run as `FR-5: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/commit/80456f8c8073e305a80e4e24ed25e3238d471437 (medbot phase 1, FR-1..FR-10, no pull request)
- **Eval:** `tests/e2e/test_fsa_flow.py`, `tests/e2e/test_oracles.py`, run per node id by `tests/conformance/test_fr_acceptance.py`
- **Live:** not proven: passed on a data home with no ledger or drafts yet, so nothing was read (2026-12-12)
- **Live eval:** `src/python/medbot/live.py` (the FR-5 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** packet D3.

### FR-6: Watch the administrator's status mail

- **Workflow:** W1
- **Substrate:** cloud, mac (the live check runs on his Mac, where his data home and logins are)
- **Owner inputs:** 1, 3, 12
- **Outcome:** When the administrator mails about a claim, the user ends up with that claim shown as submitted, paid, denied or needs-info.
- **Acceptance:**
  - `tests/e2e/test_fsa_flow.py::test_fr6_fr7_status_mail_moves_the_claim_and_the_metric_reads_the_administrator`
  - `tests/e2e/test_fsa_flow.py::test_fr6_status_mail_that_ties_to_no_single_claim_moves_none_and_needs_the_user`
  - `tests/e2e/test_fsa_flow.py::test_fr6_status_mail_whose_amount_fits_two_claims_moves_neither`
  - `tests/e2e/test_fsa_flow.py::test_fr6_status_mail_in_prose_naming_the_amount_and_date_moves_its_one_claim`
  - `tests/e2e/test_fsa_flow.py::test_fr6_prose_status_mail_where_two_claims_share_an_amount_never_moves_the_wrong_one`
  - `tests/e2e/test_fsa_flow.py::test_fr6_a_status_mail_needs_you_line_clears_when_the_user_declines_it`
  - `tests/e2e/test_fsa_flow.py::test_fr6_status_mail_naming_two_claim_amounts_or_two_dates_moves_no_claim_and_decline_clears_it`
  - `tests/e2e/test_fsa_flow.py::test_fr6_status_sender_mail_that_changes_no_claim_surfaces_once_and_decline_clears_it`
  - `tests/e2e/test_fsa_flow.py::test_fr6_a_negated_or_pending_status_never_moves_a_claim_to_paid`
  - `tests/e2e/test_fsa_flow.py::test_fr6_any_second_claim_amount_or_date_anywhere_in_the_mail_moves_no_claim`
  - `tests/e2e/test_fsa_flow.py::test_fr6_a_labelled_claim_status_line_is_read`
  - `tests/e2e/test_fsa_flow.py::test_fr6_hand_edited_approval_files_never_change_which_claim_a_status_mail_moves`
  - `tests/e2e/test_fsa_flow.py::test_fr6_status_mail_about_another_persons_claim_moves_no_claim_and_needs_you`
  - `tests/e2e/test_fsa_flow.py::test_fr6_status_mail_naming_our_participant_or_no_person_still_moves_its_claim`
  - `tests/e2e/test_fsa_flow.py::test_fr6_status_mail_is_read_only_from_a_configured_sender_address_or_domain`
  - `tests/e2e/test_fsa_flow.py::test_fr6_another_persons_name_in_any_case_or_punctuation_moves_no_claim_and_needs_you`
  - `tests/e2e/test_fsa_flow.py::test_fr6_our_participant_named_in_any_case_still_moves_its_claim`
  - `tests/e2e/test_fsa_flow.py::test_fr6_status_mail_with_a_malformed_date_surfaces_once_and_decline_clears_it`
  - `tests/e2e/test_fsa_flow.py::test_fr6_status_mail_moves_a_claim_only_when_every_person_it_names_is_our_participant`
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a); proven by the node ids under Acceptance, each run as `FR-6: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/commit/80456f8c8073e305a80e4e24ed25e3238d471437 (medbot phase 1, FR-1..FR-10, no pull request)
- **Eval:** `tests/e2e/test_fsa_flow.py`, run per node id by `tests/conformance/test_fr_acceptance.py`
- **Live:** fail (2026-12-12): needs Gmail synced into the data home (gcloud login lacks the Gmail scope)
- **Live eval:** `src/python/medbot/live.py` (the FR-6 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** packet D0 ("watches them"), tightening T1.12.

### FR-7: The Metric and the report

- **Workflow:** W1
- **Substrate:** cloud, mac (the live check runs on his Mac, where his data home and logins are)
- **Owner inputs:** 1, 2, 3, 12
- **Outcome:** When medbot runs, the user ends up with a report that opens with Unclaimed FSA $ older than 30 days, read from the administrator's confirmations, followed by every open item.
- **Acceptance:**
  - `tests/e2e/test_fsa_flow.py::test_fr6_fr7_status_mail_moves_the_claim_and_the_metric_reads_the_administrator`
  - `tests/e2e/test_fsa_flow.py::test_fr7_fr8_declined_charges_leave_the_metric_and_are_never_redrafted`
  - `tests/e2e/test_fsa_flow.py::test_fr7_a_charge_outside_the_claimable_plan_year_is_needs_user`
  - `tests/e2e/test_fsa_flow.py::test_fr7_metric_never_reports_a_figure_from_a_failed_run_or_an_unreadable_input`
  - `tests/e2e/test_fsa_flow.py::test_fr7_metric_refuses_after_a_run_stopped_by_a_bad_prescription_status_file`
  - `tests/e2e/test_fsa_flow.py::test_fr7_a_corrupt_ledger_line_stops_run_and_check_and_the_ledger_is_never_rewritten`
  - `tests/e2e/test_input_files.py::test_fr1_fr7_every_data_home_input_broken_stops_with_a_medbot_error_and_never_a_traceback`
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a); proven by the node ids under Acceptance, each run as `FR-7: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/commit/80456f8c8073e305a80e4e24ed25e3238d471437 (medbot phase 1, FR-1..FR-10, no pull request)
- **Eval:** `tests/e2e/test_fsa_flow.py`, run per node id by `tests/conformance/test_fr_acceptance.py`
- **Live:** not proven: passed on a data home with no ledger or drafts yet, so nothing was read (2026-12-12)
- **Live eval:** `src/python/medbot/live.py` (the FR-7 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** packet D4.

### FR-8: No duplicates, declines stick

- **Workflow:** W1
- **Substrate:** cloud, mac (the live check runs on his Mac, where his data home and logins are)
- **Owner inputs:** 1, 2, 3, 12
- **Outcome:** When medbot runs again, the user ends up with no duplicate rows, and a charge they declined or a draft they rejected never comes back.
- **Acceptance:**
  - `tests/e2e/test_fsa_flow.py::test_fr8_repeated_runs_add_no_duplicate_rows`
  - `tests/e2e/test_fsa_flow.py::test_fr7_fr8_declined_charges_leave_the_metric_and_are_never_redrafted`
  - `tests/e2e/test_fsa_flow.py::test_fr5_fr8_a_draft_edited_after_judging_can_be_declined_and_never_comes_back`
  - `tests/e2e/test_oracles.py::test_fr8_e2_1_a_claimed_charge_drafted_again_fails`
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a); proven by the node ids under Acceptance, each run as `FR-8: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/commit/80456f8c8073e305a80e4e24ed25e3238d471437 (medbot phase 1, FR-1..FR-10, no pull request)
- **Eval:** `tests/e2e/test_fsa_flow.py`, `tests/e2e/test_oracles.py`, run per node id by `tests/conformance/test_fr_acceptance.py`
- **Live:** not proven: passed on a data home with no ledger or drafts yet, so nothing was read (2026-12-12)
- **Live eval:** `src/python/medbot/live.py` (the FR-8 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** tightening T1.6, T1.17.

### FR-9: Gmail sync

- **Workflow:** W1
- **Substrate:** cloud, mac (the live check runs on his Mac, where his data home and logins are)
- **Owner inputs:** 3, 12
- **Outcome:** When receipts, EOBs and status mail arrive in Gmail, the user ends up with each one in the data home exactly once.
- **Acceptance:**
  - `tests/e2e/test_gmail_sync.py::test_fr9_gmail_sync_appends_plain_text_messages_once`
  - `tests/e2e/test_gmail_sync.py::test_fr9_gmail_sync_without_a_login_names_the_missing_token`
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a); proven by the node ids under Acceptance, each run as `FR-9: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/commit/80456f8c8073e305a80e4e24ed25e3238d471437 (medbot phase 1, FR-1..FR-10, no pull request)
- **Eval:** `tests/e2e/test_gmail_sync.py`, run per node id by `tests/conformance/test_fr_acceptance.py`
- **Live:** fail (2026-12-12): the gcloud login lacks the Gmail scope (Google returns 403 ACCESS_TOKEN_SCOPE_INSUFFICIENT); rerun the login with `--scopes`, and set `[google] auth = "gcloud"` in profile.toml
- **Live eval:** `src/python/medbot/live.py` (the FR-9 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** packet D0 ("connected to mail").

### FR-10: No personal data in the repo

- **Workflow:** W9: Scan the tree and history for personal data; all workflows
- **Substrate:** cloud
- **Owner inputs:** none
- **Outcome:** When code lands, the user ends up with no personal item in the repo's tree or history; tests run on synthetic fixtures.
- **Acceptance:**
  - `tests/conformance/test_clean_separation.py::test_fr10_e5_1_this_repo_holds_no_personal_item_in_tree_or_history`
  - `tests/conformance/test_clean_separation.py::test_fr10_e5_1_a_planted_identifier_in_history_is_named_and_a_clean_repo_passes`
  - `tests/conformance/test_clean_separation.py::test_fr10_text_scan_flags_card_numbers_and_personal_email_but_not_synthetic_ones`
- **Status:** done (2026-12-07, goal check digest be5865020f53c09a); proven by the node ids under Acceptance, each run as `FR-10: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/commit/80456f8c8073e305a80e4e24ed25e3238d471437 (medbot phase 1, FR-1..FR-10, no pull request)
- **Eval:** `tests/conformance/test_clean_separation.py`, run per node id by `tests/conformance/test_fr_acceptance.py`
- **Live:** not run
- **Live eval:** none yet
- **Source:** development directive 15.

### FR-11: Medical history sheet

- **Workflow:** W7
- **Substrate:** cloud, mac (the live check runs on his Mac, where his data home and logins are)
- **Owner inputs:** 3, 4, 12
- **Outcome:** When the user adds records, they end up with one row per vaccine, prescription, dental record or physical in its own tab of one Google Sheet, and past medical calendar events offered as records.
- **Acceptance:**
  - `exam.py::O9`
  - `exam.py::O10`
  - `exam.py::O11`
  - `exam.py::O27`
  - `exam.py::O34`
  - `tests/phase2/test_history.py::test_fr11_an_unset_sheet_id_names_the_setting_and_where_it_goes`
- **Status:** done (2026-12-11); proven by `exam.py run` (44/44 oracles), each line run by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/commit/b10a7b27d8cf3dec131f028878ade35d0f14fa79 (merge of medbot phase 2, FR-11..FR-17, no pull request); follow-up fix https://github.com/djdk-inc/medbot/pull/6
- **Eval:** `exam.py` (O9, O10, O11, O27, O34), `tests/phase2/test_history.py`, run per node id by `tests/conformance/test_fr_acceptance.py`
- **Live:** fail (2026-12-12): needs history_sheet_id in the user config
- **Live eval:** `src/python/medbot/live.py` (the FR-11 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** phase 2 packet (`packet.md`), 2026-12-11.

### FR-12: Follow-up cadences and the due list

- **Workflow:** W2
- **Substrate:** cloud, mac (the live check runs on his Mac, where his data home and logins are)
- **Owner inputs:** 3, 9, 12
- **Outcome:** When a follow-up's interval runs out, the user ends up knowing its next due date (a past confirmed visit counts) and seeing every follow-up due within 30 days that has nothing on the calendar.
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
- **PR:** https://github.com/djdk-inc/medbot/commit/b10a7b27d8cf3dec131f028878ade35d0f14fa79 (merge of medbot phase 2, FR-11..FR-17, no pull request)
- **Eval:** `exam.py` (O1–O8, O31–O33), run per node id by `tests/conformance/test_fr_acceptance.py`
- **Live:** fail (2026-12-12): the gcloud login lacks the Calendar scope (403 ACCESS_TOKEN_SCOPE_INSUFFICIENT)
- **Live eval:** `src/python/medbot/live.py` (the FR-12 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** phase 2 packet (`packet.md`), 2026-12-11.

### FR-13: Booking and rescheduling drafts with calendar holds

- **Workflow:** W2
- **Substrate:** cloud, mac (the live check runs on his Mac, where his data home and logins are)
- **Owner inputs:** 3, 12
- **Outcome:** When a follow-up is due or the user asks to move a visit, they end up with a drafted request queued for their approval and a tentative hold on their calendar; medbot never emails, phones or invites a provider.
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
- **PR:** https://github.com/djdk-inc/medbot/commit/b10a7b27d8cf3dec131f028878ade35d0f14fa79 (merge of medbot phase 2, FR-11..FR-17, no pull request)
- **Eval:** `exam.py` (O17, O18, O20–O24, O30), run per node id by `tests/conformance/test_fr_acceptance.py`
- **Live:** fail (2026-12-12): the gcloud login lacks the Calendar scope (403 ACCESS_TOKEN_SCOPE_INSUFFICIENT)
- **Live eval:** `src/python/medbot/live.py` (the FR-13 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** phase 2 packet (`packet.md`), 2026-12-11.

### FR-14: Patient portals and appointment mail

- **Workflow:** W3
- **Substrate:** cloud, mac (portal sessions are to come from his signed-in Chrome; the live check runs on his Mac)
- **Owner inputs:** 3, 6, 12
- **Outcome:** When a portal message or appointment mail arrives, the user ends up with each message stored once (Tebra first, then athenahealth), relayed and contentless notifications attributed and marked waiting, appointment mail turned into appointments, and a drafted message sent once, only after approval; the user's session never leaks.
- **Acceptance:**
  - `exam.py::O19`
  - `exam.py::O25`
  - `exam.py::O26`
  - `exam.py::O28`
  - `exam.py::O29`
  - `exam.py::O35`
  - `exam.py::O36`
- **Status:** done (2026-12-11); proven by `exam.py run` (44/44 oracles), each line run by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/commit/b10a7b27d8cf3dec131f028878ade35d0f14fa79 (merge of medbot phase 2, FR-11..FR-17, no pull request)
- **Eval:** `exam.py` (O19, O25, O26, O28, O29, O35, O36), run per node id by `tests/conformance/test_fr_acceptance.py`
- **Live:** fail (2026-12-12): needs the Tebra portal session and synced mail; Chrome portal read queued
- **Live eval:** `src/python/medbot/live.py` (the FR-14 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** phase 2 packet (`packet.md`), 2026-12-11.

### FR-15: Provider services and network status

- **Workflow:** W4
- **Substrate:** cloud, mac (the live check runs on his Mac, where his data home and logins are)
- **Owner inputs:** 1, 7, 8, 12
- **Outcome:** When the user asks about a provider and a service, they end up knowing whether the provider offers it (from its site) and whether it is in network (from the insurer's public directory: a FHIR Plan-Net directory, a JSON list or an HTML result card; unknown by default), with each source named.
- **Acceptance:**
  - `exam.py::O12`
  - `exam.py::O13`
  - `exam.py::O14`
  - `exam.py::O15`
  - `exam.py::O16`
  - `tests/phase2/test_providers.py::test_fr15_an_html_directory_page_is_unknown_not_a_crash`
  - `tests/phase2/test_fr15_directory_eval.py::test_fr15_network_status_read_from_a_recorded_directory`
  - `tests/phase2/test_fr15_directory_eval.py::test_fr15_the_eval_covers_every_status_and_both_page_kinds`
- **Status:** done (2026-12-13); in-network status from public FHIR directories, HTML result cards and JSON lists, proven by `tests/phase2/test_fr15_directory_eval.py` (38 cases) and a randomized clean room (29/30, the 30th a spec gap now written down); first built 2026-12-11
- **PR:** https://github.com/djdk-inc/medbot/commit/b10a7b27d8cf3dec131f028878ade35d0f14fa79 (merge of medbot phase 2, FR-11..FR-17, no pull request); follow-up fix https://github.com/djdk-inc/medbot/pull/7; directory reader https://github.com/djdk-inc/medbot/pull/14
- **Eval:** `exam.py` (O12–O16), `tests/phase2/test_providers.py`, `tests/phase2/test_fr15_directory_eval.py` (38 directory cases in `tests/fixtures/directory/`: Cigna and Kaiser Plan-Net recorded 2026-12-13, HTML result pages synthetic, 15 added by the clean-room judge), run per node id by `tests/conformance/test_fr_acceptance.py`
- **Live:** fail (2026-12-12): needs plan.json; now with the user's insurer and plan network
- **Live eval:** `src/python/medbot/live.py` (the FR-15 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** phase 2 packet (`packet.md`), 2026-12-11.

### FR-16: Prescription pickup

- **Workflow:** W5
- **Substrate:** cloud, mac (the live check runs on his Mac, where his data home and logins are)
- **Owner inputs:** 3, 12
- **Outcome:** When pharmacy mail arrives, the user ends up knowing for each pharmacy whether a prescription was sent, ordered (with its pickup time), ready or due for refill, with the last refill flagged; a pharmacy with no mail is unknown.
- **Acceptance:**
  - `exam.py::O37`
  - `exam.py::O38`
  - `exam.py::O39`
  - `exam.py::O40`
  - `exam.py::O41`
  - `exam.py::O42`
  - `exam.py::O43`
- **Status:** done (2026-12-11); proven by `exam.py run` (44/44 oracles), each line run by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/commit/b10a7b27d8cf3dec131f028878ade35d0f14fa79 (merge of medbot phase 2, FR-11..FR-17, no pull request)
- **Eval:** `exam.py` (O37–O43), run per node id by `tests/conformance/test_fr_acceptance.py`
- **Live:** fail (2026-12-12): needs Gmail synced into the data home (gcloud login lacks the Gmail scope)
- **Live eval:** `src/python/medbot/live.py` (the FR-16 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** phase 2 packet (`packet.md`), 2026-12-11.

### FR-17: Read-only dry run

- **Workflow:** W8
- **Substrate:** cloud, mac (the dry run reads his live mail, calendar and portal, which only his Mac holds logins for)
- **Owner inputs:** 3, 6, 9
- **Outcome:** When the user asks for a dry run, they end up seeing every read and plan step against live mail, calendar and portals, with nothing written, so real traces sharpen the oracles.
- **Acceptance:**
  - `exam.py::O44`
  - `tests/phase2/test_dryrun.py::test_fr17_dry_run_uses_the_home_and_reports_the_live_portal_blocked`
- **Status:** done (2026-12-11); proven by `exam.py run` (44/44 oracles), each line run by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/commit/b10a7b27d8cf3dec131f028878ade35d0f14fa79 (merge of medbot phase 2, FR-11..FR-17, no pull request); follow-up fix https://github.com/djdk-inc/medbot/pull/9
- **Eval:** `exam.py` (O44), `tests/phase2/test_dryrun.py`, run per node id by `tests/conformance/test_fr_acceptance.py`
- **Live:** not run
- **Live eval:** none yet
- **Source:** phase 2 packet (`packet.md`), 2026-12-11.

### FR-21: Create the data home

- **Workflow:** W8
- **Substrate:** cloud, mac (his data home is on his Mac)
- **Owner inputs:** 1, 12
- **Outcome:** When the user sets up medbot, they end up with a data home holding a sample `profile.toml` and empty `charges/`, `mail/` and `secrets/`; no token is written and an existing profile is never overwritten.
- **Acceptance:**
  - `tests/e2e/test_init.py::test_init_builds_an_empty_data_home_that_runs_and_holds_no_secret`
  - `tests/e2e/test_init.py::test_init_never_overwrites_an_existing_profile`
  - `tests/e2e/test_fsa_flow.py::test_fr1_fr21_a_csv_missing_a_column_or_a_bad_profile_date_stops_with_one_medbot_error`
  - `tests/e2e/test_fsa_flow.py::test_fr21_a_profile_plan_year_date_in_any_other_form_stops_with_one_medbot_error`
- **Status:** done (2026-12-11); proven by the node ids under Acceptance, each run as `FR-21: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/commit/0a7267d7721188c7e515a70037de5132ec53ec5d (merge of prepare/yes, no pull request)
- **Eval:** `tests/e2e/test_init.py`, run per node id by `tests/conformance/test_fr_acceptance.py`
- **Live:** fail (2026-12-12): data home has no charges or mail folder yet
- **Live eval:** `src/python/medbot/live.py` (the FR-21 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** decision "prepare = yes", 2026-12-11 (`HISTORY.md`).

### FR-22: Live read-only check

- **Workflow:** W8
- **Substrate:** cloud, mac (it needs his real logins and signed-in Chrome, which no cloud session holds)
- **Owner inputs:** 12 (the host; each feature's own inputs are named on that FR)
- **Outcome:** When the nightly live check runs, the user ends up with a pass or fail per feature, with what failed, from every read step of every workflow against their real Gmail, Calendar, history sheet, portals, provider sites and directory; every write is refused and the output stays under `runs/live/<date>/` in the data home.
- **Acceptance:**
  - `tests/e2e/test_live_check.py::test_fr22_one_command_runs_every_read_step_with_read_only_forced`
  - `tests/e2e/test_live_check.py::test_fr22_output_goes_only_under_runs_live_date_ending_in_one_summary`
  - `tests/e2e/test_live_check.py::test_fr22_a_write_during_the_check_is_refused_and_fails_that_feature`
  - `tests/e2e/test_live_check.py::test_fr22_a_missing_login_fails_only_that_feature_with_needs_david`
  - `tests/conformance/test_live_registry.py::test_fr22_every_done_fr_has_a_read_step_or_a_stated_reason`
  - `tests/e2e/test_live_check.py::test_fr22_a_fixture_run_says_so_never_passes_and_leaves_product_md_alone`
  - `tests/e2e/test_live_check.py::test_fr22_the_nightly_run_is_a_command_of_the_root_app_with_no_schedule_in_the_repo`
  - `tests/e2e/test_live_check.py::test_fr22_a_home_without_a_profile_still_reports_every_feature`
  - `tests/e2e/test_live_check.py::test_fr22_an_empty_home_never_passes_approval_metric_or_ledger`
  - `tests/e2e/test_live_check.py::test_fr22_a_profile_without_its_fsa_section_names_it_with_needs_david`
  - `tests/e2e/test_live_check.py::test_fr22_a_missing_stand_in_fails_its_feature_and_names_the_file`
  - `tests/e2e/test_live_check.py::test_fr22_a_missing_mailbox_fails_the_features_that_read_mail`
  - `tests/e2e/test_live_check.py::test_fr22_a_bad_date_is_a_one_line_error_and_writes_nothing`
- **Status:** done (2026-12-12); proven by the node ids under Acceptance, each run as `FR-22: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/commit/78849e10bbabded4562282e8dd11d974ba9dcdb6 (landed through `land`, no pull request)
- **Eval:** `tests/e2e/test_live_check.py`
- **Live:** not run
- **Live eval:** `src/python/medbot/live.py` (the FR-22 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Nightly:** `medbot live-check --today <date>`, a command of the one root app (development directive 32), run
  nightly on the user's Mac: it needs the user's real logins and signed-in Chrome, which no cloud session holds. The
  schedule is wired on the Mac; this repo ships no launchd or cron job.
- **Source:** owner, 2026-12-12: tests on fixtures are not enough; it has to run against real logins, real portals and
  real data, read-only. Workflow workshop, 2026-12-12: it runs nightly.

### FR-23: Reconcile charges from card exports and email receipts

- **Workflow:** W1
- **Substrate:** cloud, mac (the live check runs on his Mac, where his data home and logins are)
- **Owner inputs:** 1, 2, 3, 12
- **Outcome:** When a payment shows up in a card export, an email receipt or both, the user ends up with one charge for
  it (same amount, same merchant, dates within a few days of each other), filed once, even across overlapping or
  renamed exports.
- **Acceptance:**
  - `tests/e2e/test_reconcile.py::test_fr23_a_card_row_and_an_email_receipt_for_one_payment_become_one_charge`
  - `tests/e2e/test_reconcile.py::test_fr23_an_email_receipt_alone_is_a_charge`
  - `tests/e2e/test_reconcile.py::test_fr23_overlapping_or_renamed_exports_yield_each_charge_once`
  - `tests/e2e/test_reconcile.py::test_fr23_overlapping_exports_without_transaction_ids_yield_each_charge_once`
  - `tests/e2e/test_reconcile.py::test_fr23_a_rerun_over_reconciled_charges_adds_nothing_to_the_ledger`
  - `tests/e2e/test_reconcile.py::test_fr23_the_same_amount_and_merchant_more_than_three_days_apart_stay_two_charges`
  - `tests/e2e/test_reconcile.py::test_fr23_two_card_rows_for_the_same_amount_and_merchant_ten_days_apart_stay_two_charges`
  - `tests/e2e/test_reconcile.py::test_fr23_the_same_row_with_and_without_a_transaction_id_is_one_charge`
  - `tests/e2e/test_reconcile.py::test_fr23_a_dentist_or_doctor_not_in_the_profile_is_still_a_candidate`
  - `tests/e2e/test_reconcile.py::test_fr23_each_receipt_documents_at_most_one_charge`
  - `tests/e2e/test_reconcile.py::test_fr23_a_street_named_dr_is_not_a_doctor`
  - `tests/e2e/test_reconcile.py::test_fr23_a_card_row_and_its_receipt_from_a_merchant_not_in_the_profile_become_one_charge`
  - `tests/e2e/test_reconcile.py::test_fr23_two_businesses_not_in_the_profile_with_the_same_amount_stay_two_charges`
- **Status:** done (2026-12-13); proven by the node ids under Acceptance, each run as `FR-23: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/commit/56c05cf0809bd9887b1bad62888dcd04cc0a2cb8
- **Eval:** `tests/e2e/test_reconcile.py`
- **Live:** fail (2026-12-12): needs Gmail synced into the data home (gcloud login lacks the Gmail scope)
- **Live eval:** `src/python/medbot/live.py` (the FR-23 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** owner, workflow workshop, 2026-12-12.

### FR-24: Read PDF and scanned EOBs

- **Workflow:** W1
- **Substrate:** cloud, mac (the live check runs on his Mac, where his data home and logins are)
- **Owner inputs:** 3, 12
- **Outcome:** When an EOB or receipt arrives as a PDF attachment or a scanned image, the user ends up with its provider,
  date of service and amounts read as if it were plain text: medbot fetches the attachment and reads scanned pages with
  OCR.
- **Acceptance:**
  - `tests/e2e/test_attachments.py::test_fr24_a_text_layer_pdf_eob_reads_like_the_plain_text_eob`
  - `tests/e2e/test_attachments.py::test_fr24_a_scanned_eob_reads_through_ocr_like_the_plain_text_eob`
  - `tests/e2e/test_attachments.py::test_fr24_an_unreadable_attachment_makes_the_charge_needs_user_never_a_guessed_amount`
  - `tests/e2e/test_attachments.py::test_fr24_gmail_sync_fetches_each_attachment_once_per_message_id`
  - `tests/e2e/test_attachments.py::test_fr24_gmail_sync_keeps_each_attachments_bytes_in_the_data_home`
  - `tests/e2e/test_attachments.py::test_fr24_gmail_sync_only_reads_from_gmail`
  - `tests/e2e/test_attachments.py::test_fr24_an_eob_whose_ocr_dropped_the_spaces_reads_like_the_plain_text_eob`
  - `tests/e2e/test_attachments.py::test_fr24_an_eob_whose_ocr_split_the_provider_line_reads_like_the_plain_text_eob`
  - `tests/e2e/test_attachments.py::test_fr24_an_attachment_path_outside_the_mail_folder_is_never_read`
  - `tests/e2e/test_attachments.py::test_fr24_a_hand_added_attachment_entry_reads_whether_a_plain_path_or_relative_to_the_data_home`
  - `tests/e2e/test_attachments.py::test_fr24_an_attachment_whose_file_resolves_nowhere_is_never_silently_dropped`
  - `tests/e2e/test_attachments.py::test_fr24_a_malformed_mail_line_stops_run_with_a_medbot_error_never_a_traceback`
- **Status:** done (2026-12-13); proven by the node ids under Acceptance, each run as `FR-24: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/commit/56c05cf0809bd9887b1bad62888dcd04cc0a2cb8
- **Eval:** `tests/e2e/test_attachments.py`
- **Live:** fail (2026-12-12): needs Gmail synced into the data home (gcloud login lacks the Gmail scope)
- **Live eval:** `src/python/medbot/live.py` (the FR-24 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** owner, workflow workshop, 2026-12-12.

### FR-25: File the insurance and FSA claims end to end

- **Workflow:** W1
- **Substrate:** cloud, mac (the live check runs on his Mac, where his data home and logins are), owner (he approves each claim, and filing with the payer is his step: it needs his login)
- **Owner inputs:** 1, 2, 3, 12
- **Outcome:** When the user pays for medical care with a non-FSA card, they end up with both the insurance claim and the
  FSA claim filed: medbot catches the charge, fetches the EOB, reads the right amounts and files both claims.
- **Acceptance:**
  - `tests/e2e/test_claims.py::test_fr25_an_unbilled_eob_ends_with_a_judged_insurance_claim_and_a_judged_fsa_claim`
  - `tests/e2e/test_claims.py::test_fr25_each_claim_waits_for_its_own_approval`
  - `tests/e2e/test_claims.py::test_fr25_an_eob_showing_the_provider_billed_insurance_yields_only_the_fsa_claim`
  - `tests/e2e/test_claims.py::test_fr25_each_claim_goes_through_its_own_payers_adapter_on_the_recorded_backend`
  - `tests/e2e/test_claims.py::test_fr25_submitting_a_claim_twice_files_it_once`
  - `tests/e2e/test_claims.py::test_fr25_a_live_submit_is_the_users_step_and_files_nothing`
  - `tests/e2e/test_claims.py::test_fr25_a_claim_not_yet_approved_is_never_submitted`
  - `tests/e2e/test_claims.py::test_fr25_a_package_changed_since_approval_is_never_filed_until_restored`
  - `tests/e2e/test_claims.py::test_fr25_e2_1_a_charge_on_two_claims_of_the_same_kind_fails_the_check`
  - `tests/e2e/test_claims.py::test_fr25_e2_1_a_charge_on_one_insurance_claim_and_one_fsa_claim_passes_the_check`
  - `tests/e2e/test_claims.py::test_fr25_an_approved_insurance_claim_is_reported_for_the_insurance_payer`
  - `tests/e2e/test_claims.py::test_fr25_declining_the_insurance_claim_leaves_the_fsa_claim_open`
  - `tests/e2e/test_claims.py::test_fr25_declining_the_fsa_claim_declines_the_charge`
  - `tests/e2e/test_claims.py::test_fr25_declining_the_fsa_claim_rejects_the_charges_other_drafts`
- **Status:** done (2026-12-13); proven by the node ids under Acceptance, each run as `FR-25: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/commit/56c05cf0809bd9887b1bad62888dcd04cc0a2cb8
- **Eval:** `tests/e2e/test_claims.py`
- **Live:** not proven: passed on a data home with no ledger or drafts yet, so nothing was read (2026-12-12)
- **Live eval:** `src/python/medbot/live.py` (the FR-25 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** owner, workflow workshop, 2026-12-12.

### FR-26: Open untrusted content only in a throwaway sandbox

- **Workflow:** W1: Read EOBs and receipts in a sandbox; all workflows
- **Substrate:** cloud, mac (the live check runs on his Mac, where his data home and logins are), owner (deploying the cloud sandbox job needs his GCP credentials)
- **Owner inputs:** 12, 13
- **Outcome:** When medbot opens untrusted content (an email attachment, a link, a patient portal), the user ends up with
  only the extracted data back: each job runs in its own throwaway cloud sandbox, as air-gapped as possible, with the
  network open only to that one site, and the sandbox is destroyed after the job.
- **Acceptance:**
  - `tests/e2e/test_sandbox.py::test_fr26_the_attachment_reader_opens_every_attachment_through_the_sandbox`
  - `tests/e2e/test_sandbox.py::test_fr26_each_job_gets_a_fresh_sandbox_that_is_gone_after_the_job`
  - `tests/e2e/test_sandbox.py::test_fr26_a_link_job_reads_its_one_allowed_site`
  - `tests/e2e/test_sandbox.py::test_fr26_a_job_reaching_any_host_but_its_allowed_site_is_refused`
  - `tests/e2e/test_sandbox.py::test_fr26_the_cloud_sandbox_is_a_cloud_run_job_in_djdk_inc_with_all_egress_through_the_vpc`
  - `tests/e2e/test_sandbox.py::test_fr26_the_cloud_sandbox_egress_allows_only_its_one_site`
  - `tests/e2e/test_sandbox.py::test_fr26_distinct_sites_render_distinct_cloud_jobs`
  - `tests/e2e/test_sandbox.py::test_fr26_render_cloud_refuses_a_malformed_site`
  - `tests/e2e/test_sandbox.py::test_fr26_render_cloud_treats_a_site_case_insensitively`
- **Status:** done (2026-12-13); proven by the node ids under Acceptance, each run as `FR-26: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/commit/56c05cf0809bd9887b1bad62888dcd04cc0a2cb8
- **Eval:** `tests/e2e/test_sandbox.py`
- **Live:** pass (2026-12-12, medbot live-check on the Mac)
- **Live eval:** `src/python/medbot/live.py` (the FR-26 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** owner, workflow workshop, 2026-12-12.

### FR-27: A visit counts as done once its time passes

- **Workflow:** W2
- **Substrate:** cloud, mac (the live check runs on his Mac, where his data home and logins are)
- **Owner inputs:** 3, 4, 9, 12
- **Outcome:** When an appointment's time passes, the user ends up with that visit counted as done and its next due date
  moved forward. When the user says it didn't happen, everything that followed from it is revoked and the visit is
  scheduled again.
- **Acceptance:**
  - `tests/phase2/test_visits.py::test_fr27_an_appointment_whose_end_has_passed_counts_as_done_and_moves_next_due`
  - `tests/phase2/test_visits.py::test_fr27_an_appointment_that_has_not_ended_before_today_does_not_count`
  - `tests/phase2/test_visits.py::test_fr27_undo_revokes_everything_derived_and_queues_a_booking_draft`
  - `tests/phase2/test_visits.py::test_fr27_rerunning_sync_adds_nothing`
  - `tests/phase2/test_visits.py::test_fr27_rerunning_undo_adds_nothing_and_a_revoked_visit_stays_revoked`
  - `tests/phase2/test_visits.py::test_fr27_a_hold_missing_its_service_does_not_stop_the_sync`
- **Status:** done (2026-12-13); proven by the node ids under Acceptance, each run as `FR-27: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/compare/2762b5f...3e11fc404fcb (work/lane-b, landed with `land`)
- **Eval:** `tests/phase2/test_visits.py`, run per node id by `tests/conformance/test_fr_acceptance.py`
- **Live:** fail (2026-12-12): the gcloud login lacks the Calendar scope (403 ACCESS_TOKEN_SCOPE_INSUFFICIENT)
- **Live eval:** `src/python/medbot/live.py` (the FR-27 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** owner, workflow workshop, 2026-12-12: proof that a visit happened is too hard to get.

### FR-28: Pick from open slots before booking or moving a visit

- **Workflow:** W2
- **Substrate:** cloud, mac (the live check runs on his Mac, where his data home and logins are)
- **Owner inputs:** 3, 12
- **Outcome:** When a follow-up is due or the user asks to move a visit, they end up choosing from the provider's open
  slots that are also free on their calendar before medbot books or moves it. Every booking waits for the user's
  approval for now; booking on its own comes later.
- **Acceptance:**
  - `tests/phase2/test_slots.py::test_fr28_slots_lists_the_providers_open_slots_minus_calendar_overlaps`
  - `tests/phase2/test_slots.py::test_fr28_book_refuses_a_time_outside_the_offered_slots_and_changes_nothing`
  - `tests/phase2/test_slots.py::test_fr28_reschedule_refuses_a_time_outside_the_offered_slots_and_changes_nothing`
  - `tests/phase2/test_slots.py::test_fr28_a_booking_from_an_offered_slot_is_a_draft_until_portal_approve`
  - `tests/phase2/test_slots.py::test_fr28_a_booked_hold_blocks_its_slot_for_every_service`
  - `tests/phase2/test_slots.py::test_fr28_a_malformed_date_or_time_is_refused_not_a_traceback`
- **Status:** done (2026-12-13); proven by the node ids under Acceptance, each run as `FR-28: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/compare/2762b5f...3e11fc404fcb (work/lane-b, landed with `land`)
- **Eval:** `tests/phase2/test_slots.py`, run per node id by `tests/conformance/test_fr_acceptance.py`
- **Live:** fail (2026-12-12): the gcloud login lacks the Calendar scope (403 ACCESS_TOKEN_SCOPE_INSUFFICIENT)
- **Live eval:** `src/python/medbot/live.py` (the FR-28 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** owner, workflow workshop, 2026-12-12.

### FR-29: A list of portals, built out as they come up

- **Workflow:** W3
- **Substrate:** cloud, mac (the live check runs on his Mac, where his data home and logins are)
- **Owner inputs:** 1, 12
- **Outcome:** When a provider uses a patient portal, the user ends up with that portal on medbot's portal list. Tebra is
  the only active portal; each new portal is added to the list and built out when it comes up.
- **Acceptance:**
  - `tests/phase2/test_portal_list.py::test_fr29_portal_list_has_tebra_as_the_only_active_portal`
  - `tests/phase2/test_portal_list.py::test_fr29_a_profile_portal_not_on_the_list_is_reported_as_added_planned`
  - `tests/phase2/test_portal_list.py::test_fr29_an_added_portal_stays_on_the_list_once`
  - `tests/phase2/test_portal_list.py::test_fr29_a_portal_command_against_a_planned_portal_stops_and_changes_nothing`
  - `tests/phase2/test_portal_list.py::test_fr29_portal_names_match_regardless_of_case`
  - `tests/phase2/test_portal_list.py::test_fr29_a_corrupt_profile_or_portal_list_stops`
- **Status:** done (2026-12-13); proven by the node ids under Acceptance, each run as `FR-29: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/commit/e0a2f4df1b4a2bc6ee850b30bc86c0abe4d6354e
- **Eval:** `tests/phase2/test_portal_list.py`
- **Live:** pass (2026-12-12, medbot live-check on the Mac)
- **Live eval:** `src/python/medbot/live.py` (the FR-29 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** owner, workflow workshop, 2026-12-12.

### FR-30: Skip a provider whose page is unclear

- **Workflow:** W4
- **Substrate:** cloud, mac (the live check runs on his Mac, where his data home and logins are)
- **Owner inputs:** 1, 8, 12
- **Outcome:** When a provider's page doesn't clearly say whether it offers a service, the user ends up with that
  provider skipped for that service.
- **Acceptance:**
  - `tests/phase2/test_providers.py::test_fr30_a_page_that_is_unclear_about_the_service_is_skipped_with_its_source`
  - `tests/phase2/test_providers.py::test_fr30_pages_that_clearly_say_yes_or_no_keep_todays_answers`
- **Status:** done (2026-12-13); proven by the node ids under Acceptance, each run as `FR-30: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/compare/2762b5f...3e11fc404fcb (work/lane-b, landed with `land`)
- **Eval:** `tests/phase2/test_providers.py` (the `test_fr30_` cases), run per node id by `tests/conformance/test_fr_acceptance.py`
- **Live:** not proven: passed with no sites.jsonl in the data home, so no provider page was read (2026-12-12)
- **Live eval:** `src/python/medbot/live.py` (the FR-30 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** owner, workflow workshop, 2026-12-12.

### FR-31: Read prescription status from Walgreens

- **Workflow:** W5
- **Substrate:** cloud, device (Walgreens has no status API, so status is read from the Walgreens app on his Pixel), mac (the live check runs on his Mac, where his data home and logins are)
- **Owner inputs:** 11, 12
- **Outcome:** When the user's prescription changes status, they end up with that status read from Walgreens, the only
  pharmacy for now: through a Walgreens API if one exists, otherwise by navigating the Walgreens app on the user's phone.
- **Acceptance:**
  - `tests/phase2/test_rx.py::test_fr31_each_status_reads_with_its_date`
  - `tests/phase2/test_rx.py::test_fr31_status_prints_one_line_per_prescription_then_a_json_line`
  - `tests/phase2/test_rx.py::test_fr31_a_status_outside_the_four_stops`
  - `tests/phase2/test_rx.py::test_fr31_the_live_backend_is_a_failed_receipt_not_a_crash`
  - `tests/phase2/test_rx.py::test_fr31_a_malformed_recording_stops`
- **Status:** done (2026-12-13); proven by the node ids under Acceptance, each run as `FR-31: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/commit/e0a2f4df1b4a2bc6ee850b30bc86c0abe4d6354e
- **Eval:** `tests/phase2/test_rx.py`
- **Live:** fail (2026-12-12): the Pixel has no Walgreens app installed, so there is no status to read; prescriptions go to CVS
- **Live eval:** `src/python/medbot/live.py` (the FR-31 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** owner, workflow workshop, 2026-12-12.

### FR-32: Nudge when a refill is ready but not picked up

- **Workflow:** W5
- **Substrate:** cloud, device (status is read from the Walgreens app on his Pixel), mac (the live check runs on his Mac, where his data home and logins are)
- **Owner inputs:** 11, 12
- **Outcome:** When a refill is ready but not picked up, the user ends up with a nudge to pick it up.
- **Acceptance:**
  - `tests/phase2/test_rx.py::test_fr32_a_ready_refill_is_nudged_only_after_ready_nudge_days`
  - `tests/phase2/test_rx.py::test_fr32_a_refill_not_waiting_at_the_counter_is_never_nudged`
  - `tests/phase2/test_rx.py::test_fr32_once_picked_up_the_nudge_is_gone`
  - `tests/phase2/test_rx.py::test_fr32_one_ready_refill_yields_one_nudge_in_the_due_list`
  - `tests/phase2/test_rx.py::test_fr32_the_report_carries_one_nudge_line_per_ready_refill`
  - `tests/phase2/test_rx.py::test_fr32_a_nudge_sends_nothing`
  - `tests/phase2/test_rx.py::test_fr32_a_ready_read_from_before_a_pickup_does_not_count`
- **Status:** done (2026-12-13); proven by the node ids under Acceptance, each run as `FR-32: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/commit/e0a2f4df1b4a2bc6ee850b30bc86c0abe4d6354e
- **Eval:** `tests/phase2/test_rx.py`
- **Live:** fail (2026-12-12): the Pixel has no Walgreens app installed, so there is no status to read; prescriptions go to CVS
- **Live eval:** `src/python/medbot/live.py` (the FR-32 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** owner, workflow workshop, 2026-12-12.

### FR-33: Refill loop

- **Workflow:** W6
- **Substrate:** cloud, device (status is read from the Walgreens app on his Pixel), mac (the live check runs on his Mac, where his data home and logins are)
- **Owner inputs:** 6, 10, 11, 12
- **Outcome:** When a refill comes due, the user ends up with that month's prescription at the pharmacy and picked up:
  medbot messages the provider to send it to the pharmacy, verifies the pharmacy has it, nudges pickup and closes the
  loop once it is picked up. The message is a draft for the user's approval for now; it sends on its own later.
- **Acceptance:**
  - `tests/phase2/test_refill.py::test_fr33_a_due_refill_drafts_one_portal_message_to_the_prescriber`
  - `tests/phase2/test_refill.py::test_fr33_a_refill_not_yet_due_drafts_nothing`
  - `tests/phase2/test_refill.py::test_fr33_the_draft_waits_for_approval`
  - `tests/phase2/test_refill.py::test_fr33_approve_sends_the_draft_once`
  - `tests/phase2/test_refill.py::test_fr33_one_draft_per_refill_cycle`
  - `tests/phase2/test_refill.py::test_fr33_the_loop_advances_on_read_status`
  - `tests/phase2/test_refill.py::test_fr33_a_status_from_before_the_cycle_does_not_advance_it`
  - `tests/phase2/test_refill.py::test_fr33_a_ready_refill_left_too_long_is_nudged`
  - `tests/phase2/test_refill.py::test_fr33_picked_up_closes_the_loop_with_one_ledger_row`
  - `tests/phase2/test_refill.py::test_fr33_the_next_cycle_drafts_again_after_pickup`
  - `tests/phase2/test_refill.py::test_fr33_a_rerun_adds_nothing`
  - `tests/phase2/test_refill.py::test_fr33_a_rerun_adds_nothing_when_the_status_moved_before_the_first_run`
  - `tests/phase2/test_refill.py::test_fr33_repeated_refill_rows_run_one_loop`
  - `tests/phase2/test_refill.py::test_fr33_the_nudge_dates_from_the_first_ready_read`
  - `tests/phase2/test_refill.py::test_fr33_a_malformed_refill_row_stops_and_writes_nothing`
  - `tests/phase2/test_refill.py::test_fr33_a_garbage_refills_line_stops`
  - `tests/phase2/test_refill.py::test_fr33_a_status_history_closes_every_cycle_it_covers`
  - `tests/phase2/test_refill.py::test_fr33_a_corrupt_trace_or_outbox_stops`
  - `tests/phase2/test_refill.py::test_fr33_read_only_plans_each_cycle_once`
- **Status:** done (2026-12-13); proven by the node ids under Acceptance, each run as `FR-33: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/commit/e0a2f4df1b4a2bc6ee850b30bc86c0abe4d6354e
- **Eval:** `tests/phase2/test_refill.py`
- **Live:** fail (2026-12-12): needs rx/refills.jsonl (current prescription not in mail or calendar); the Pixel has no Walgreens app; prescriptions go to CVS
- **Live eval:** `src/python/medbot/live.py` (the FR-33 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** owner, workflow workshop, 2026-12-12.

### FR-34: The history sheet keeps itself current

- **Workflow:** W7
- **Substrate:** cloud, mac (the live check runs on his Mac, where his data home and logins are), owner (deploying the Cloud Run job and its scheduler is his step)
- **Owner inputs:** 3, 4, 5, 12, 13
- **Outcome:** When a record appears in any source (the calendar, an EOB, a visit email, or the medical records the user
  keeps in Google Drive), the user ends up with it in the history sheet without asking, and the sheet keeps hydrating
  itself continuously.
- **Acceptance:**
  - `tests/phase2/test_history_sync.py::test_fr34_sync_writes_each_new_record_from_every_source_once_to_its_tab`
  - `tests/phase2/test_history_sync.py::test_fr34_a_record_seen_in_several_sources_is_written_once`
  - `tests/phase2/test_history_sync.py::test_fr34_a_rerun_adds_nothing`
  - `tests/phase2/test_history_sync.py::test_fr34_records_named_in_common_words_or_us_dates_are_kept`
  - `tests/phase2/test_history_sync.py::test_fr34_a_record_dated_after_today_is_not_written`
  - `tests/phase2/test_history_sync.py::test_fr34_a_visit_already_marked_done_is_not_written_again`
  - `tests/phase2/test_history_sync.py::test_fr34_the_sync_runs_as_a_scheduled_cloud_run_job_in_djdk_inc`
- **Status:** done (2026-12-13); proven by the node ids under Acceptance, each run as `FR-34: <node id>` by `tests/conformance/test_fr_acceptance.py`
- **PR:** https://github.com/djdk-inc/medbot/compare/2762b5f...3e11fc404fcb (work/lane-b, landed with `land`)
- **Eval:** `tests/phase2/test_history_sync.py`, run per node id by `tests/conformance/test_fr_acceptance.py`
- **Live:** fail (2026-12-12): needs Gmail synced into the data home (gcloud login lacks the Gmail scope)
- **Live eval:** `src/python/medbot/live.py` (the FR-34 read step), run by `medbot live-check --today <date>` on his Mac (read-only)
- **Source:** owner, workflow workshop, 2026-12-12.

### FR-35: A visit paid in several charges is one claim

- **Workflow:** W1
- **Substrate:** cloud, mac (the live check runs on his Mac, where his data home and logins are)
- **Owner inputs:** 1, 2, 3, 12
- **Outcome:** When the user pays for one visit in several charges (a copay at the desk, then the balance once the EOB
  comes), they end up with one claim for the visit's documented amount that covers every one of those charges, instead
  of each charge coming back to them as "amount differs". A receipt for the visit's total is never counted as one more
  charge, so the visit is claimed once. A payment with its own matching EOB or receipt stays its own claim. When the
  charges could add up to the visit's amount more than one way, nothing is drafted and the user is told why.
- **Acceptance:**
  - `tests/e2e/test_split_payments_edges.py::test_fr35_two_visits_whose_only_way_is_the_same_charges_draft_nothing_and_say_why`
  - `tests/e2e/test_split_payments_edges.py::test_fr35_a_visit_in_every_best_pairing_is_drafted_when_same_amount_visits_share_its_charges`
  - `tests/e2e/test_split_payments_edges.py::test_fr35_a_rerun_after_a_settled_visit_takes_one_way_of_a_competing_visit_adds_nothing`
  - `tests/e2e/test_split_payments_edges.py::test_fr35_a_rerun_after_a_split_takes_the_document_a_lone_charge_was_compared_to_adds_nothing`
  - `tests/e2e/test_split_payments_edges.py::test_fr35_a_dateless_total_receipt_before_the_balance_leaves_no_charge_of_the_visit_as_amount_differs`
  - `tests/e2e/test_split_payments_edges.py::test_fr35_a_dated_total_receipt_before_the_balance_and_the_eob_leaves_no_charge_of_the_visit_as_amount_differs`
  - `tests/e2e/test_split_payments_edges.py::test_fr35_a_later_visit_documented_only_by_a_dateless_receipt_is_claimed_after_an_earlier_visit_of_that_amount`
  - `tests/e2e/test_split_payments_edges.py::test_fr35_the_same_two_visits_in_one_run_and_across_runs_are_claimed_the_same_way`
  - `tests/e2e/test_split_payments_edges.py::test_fr35_twelve_visits_paying_a_fixed_copay_and_a_fixed_fee_are_twelve_claims_within_ten_seconds`
  - `tests/e2e/test_split_payments_edges.py::test_fr35_twenty_visits_paying_a_fixed_copay_and_a_fixed_fee_are_twenty_claims`
  - `tests/e2e/test_split_payments_edges.py::test_fr35_sixty_one_visits_six_days_apart_with_one_copay_amount_say_why_within_ten_seconds`
  - `tests/e2e/test_split_payments_edges.py::test_fr35_forty_five_fixed_copay_visits_with_one_extra_copay_draft_the_forced_visits_within_ten_seconds`
  - `tests/e2e/test_split_payments_edges.py::test_fr35_a_second_copy_of_a_dateless_total_receipt_after_the_split_claim_adds_nothing`
  - `tests/e2e/test_split_payments_edges.py::test_fr35_a_dateless_total_receipt_and_its_eob_are_one_claim_whatever_the_payment_day`
  - `tests/e2e/test_split_payments_edges.py::test_fr35_a_later_visit_with_a_dated_receipt_of_the_same_amount_is_its_own_claim`
  - `tests/e2e/test_split_payments_edges.py::test_fr35_sixty_ten_dollar_charges_and_a_forty_dollar_eob_draft_nothing_and_say_why_within_ten_seconds`
  - `tests/e2e/test_split_payments_edges.py::test_fr35_twice_weekly_visits_for_half_a_year_never_claim_a_charge_twice_within_ten_seconds`
  - `tests/e2e/test_split_payments_edges.py::test_fr35_twenty_five_copay_and_fee_visits_five_days_apart_never_claim_a_charge_twice_within_ten_seconds`
  - `tests/e2e/test_split_payments_edges.py::test_fr35_a_visit_at_another_provider_is_settled_whatever_a_tangled_series_costs`
  - `tests/e2e/test_split_payments_edges.py::test_fr35_a_year_of_weekday_copays_below_their_eobs_ends_within_ten_seconds`
  - `tests/e2e/test_split_payments.py::test_fr35_a_copay_and_a_balance_for_one_visit_become_one_claim_for_the_eob_amount`
  - `tests/e2e/test_split_payments.py::test_fr35_a_read_only_run_plans_the_one_claim_and_writes_nothing`
  - `tests/e2e/test_split_payments.py::test_fr35_the_split_claim_files_once_and_both_charges_leave_the_metric`
  - `tests/e2e/test_split_payments.py::test_fr35_a_status_mail_for_the_visit_marks_the_split_claim_paid`
  - `tests/e2e/test_split_payments.py::test_fr35_a_receipt_for_the_visit_total_is_never_one_more_charge`
  - `tests/e2e/test_split_payments.py::test_fr35_a_total_receipt_alone_documents_the_split_charges`
  - `tests/e2e/test_split_payments.py::test_fr35_a_payment_with_its_own_receipt_stays_its_own_claim`
  - `tests/e2e/test_split_payments.py::test_fr35_charges_that_add_up_more_than_one_way_draft_nothing_and_say_why`
  - `tests/e2e/test_split_payments.py::test_fr35_a_charge_at_another_provider_is_never_part_of_the_visit`
  - `tests/e2e/test_split_payments.py::test_fr35_an_unbilled_visit_paid_in_two_charges_yields_one_insurance_and_one_fsa_claim`
  - `tests/e2e/test_split_payments.py::test_fr35_a_balance_paid_in_a_later_run_joins_the_copay_in_one_claim`
  - `tests/e2e/test_split_payments.py::test_fr35_a_rerun_adds_nothing`
  - `tests/e2e/test_split_payments.py::test_fr35_declining_the_split_claim_declines_every_charge_on_it`
  - `tests/e2e/test_split_payments.py::test_fr35_three_charges_for_one_visit_become_one_claim`
  - `tests/e2e/test_split_payments.py::test_fr35_four_charges_for_one_visit_become_one_claim`
  - `tests/e2e/test_split_payments.py::test_fr35_five_charges_are_never_one_visit`
  - `tests/e2e/test_split_payments.py::test_fr35_a_charge_seven_days_before_the_visit_joins_it_and_eight_days_does_not`
  - `tests/e2e/test_split_payments.py::test_fr35_a_charge_120_days_after_the_visit_joins_it_and_121_days_does_not`
  - `tests/e2e/test_split_payments.py::test_fr35_the_ambiguous_reason_names_the_provider_and_the_documented_amount`
  - `tests/e2e/test_split_payments.py::test_fr35_a_copay_alone_is_needs_user_amount_differs`
  - `tests/e2e/test_split_payments.py::test_fr35_a_total_receipt_mailed_after_the_claim_is_never_one_more_charge_or_claim`
  - `tests/e2e/test_split_payments.py::test_fr35_a_receipt_that_is_no_sum_of_payments_stays_its_own_charge`
  - `tests/e2e/test_split_payments.py::test_fr35_a_document_backing_a_whole_payment_never_also_backs_a_split`
  - `tests/e2e/test_split_payments.py::test_fr35_a_payment_on_the_fsa_card_is_never_part_of_the_visit`
  - `tests/e2e/test_split_payments.py::test_fr35_charges_at_a_merchant_outside_the_profile_are_never_one_visit`
  - `tests/e2e/test_split_payments.py::test_fr35_metric_counts_the_split_charges_until_the_claim_is_filed`
  - `tests/e2e/test_split_payments.py::test_fr35_two_split_visits_at_one_provider_are_two_claims`
  - `tests/e2e/test_split_payments.py::test_fr35_a_charge_with_its_own_receipt_keeps_the_rest_out_of_a_split`
  - `tests/e2e/test_split_payments.py::test_fr35_a_total_receipt_is_never_one_more_charge_when_the_payments_add_up_more_than_one_way`
  - `tests/e2e/test_split_payments.py::test_fr35_a_read_only_run_leaves_every_file_byte_identical`
  - `tests/e2e/test_split_payments.py::test_fr35_an_ambiguous_visit_never_blocks_another_visit_whose_charges_add_up_one_way`
  - `tests/e2e/test_split_payments.py::test_fr35_a_total_receipt_with_no_date_of_service_is_never_one_more_charge`
  - `tests/e2e/test_split_payments.py::test_fr35_a_dateless_total_receipt_is_never_one_more_charge_when_the_payments_add_up_more_than_one_way`
  - `tests/e2e/test_split_payments.py::test_fr35_a_visit_with_a_whole_payment_and_a_total_receipt_is_claimed_once`
  - `tests/e2e/test_split_payments.py::test_fr35_competing_visits_with_one_best_pairing_are_both_drafted`
  - `tests/e2e/test_split_payments.py::test_fr35_fifteen_split_visits_in_one_run_are_fifteen_claims`
  - `tests/e2e/test_split_payments.py::test_fr35_a_split_visit_is_found_among_seventeen_undocumented_copays`
  - `tests/e2e/test_split_payments.py::test_fr35_a_whole_payment_claimed_in_an_earlier_run_keeps_its_visit_from_a_second_claim`
  - `tests/e2e/test_split_payments.py::test_fr35_a_dateless_total_receipt_mailed_after_the_claim_is_never_one_more_charge_or_claim`
  - `tests/e2e/test_split_payments.py::test_fr35_a_total_receipt_seen_before_the_balance_card_row_never_claims_the_visit_twice`
  - `tests/e2e/test_split_payments.py::test_fr35_a_dateless_receipt_window_is_120_days_before_to_3_days_after_its_payment_day`
  - `tests/e2e/test_split_payments.py::test_fr35_a_split_at_a_merchant_outside_the_profile_with_an_eob_is_never_one_claim`
  - `tests/e2e/test_split_payments.py::test_fr35_four_charges_with_mixed_card_prefixes_and_a_fifth_outside_the_window`
  - `tests/e2e/test_split_payments.py::test_fr35_visits_that_each_add_up_one_way_but_share_a_charge_say_more_than_one_way`
  - `tests/e2e/test_split_payments_more.py::test_fr35_a_fixed_copay_at_twelve_paid_up_visits_is_one_claim_per_visit`
  - `tests/e2e/test_split_payments_more.py::test_fr35_twelve_split_visits_across_two_providers_in_a_year_are_twelve_claims`
  - `tests/e2e/test_split_payments_more.py::test_fr35_a_split_visit_is_found_in_a_pool_of_one_hundred_charges`
  - `tests/e2e/test_split_payments_more.py::test_fr35_copay_then_eob_then_balance_over_three_runs_is_one_claim`
  - `tests/e2e/test_split_payments_more.py::test_fr35_a_declined_split_is_never_drafted_again_when_its_total_receipt_arrives`
  - `tests/e2e/test_split_payments_more.py::test_fr35_a_claimed_split_then_a_late_eob_copy_and_receipt_add_nothing`
  - `tests/e2e/test_split_payments_more.py::test_fr35_a_dateless_total_receipt_seen_before_the_balance_card_row_never_claims_the_visit_twice`
  - `tests/e2e/test_split_payments_more.py::test_fr35_an_eob_and_a_receipt_of_the_visit_amount_with_charges_across_runs_are_one_claim`
  - `tests/e2e/test_split_payments_more.py::test_fr35_a_visit_that_adds_up_one_way_and_competes_says_more_than_one_way`
  - `tests/e2e/test_split_payments_more.py::test_fr35_two_visits_on_one_day_at_one_provider_with_their_own_amounts_are_two_claims`
  - `tests/e2e/test_split_payments_more.py::test_fr35_one_day_visits_with_one_copay_amount_say_why_and_draft_nothing`
  - `tests/e2e/test_split_payments_more.py::test_fr35_more_than_one_hundred_charges_in_the_window_stay_needs_user`
  - `tests/e2e/test_split_payments_more.py::test_fr35_an_ambiguous_visit_settles_when_a_later_document_takes_one_of_its_ways`
  - `tests/e2e/test_split_payments_more.py::test_fr35_an_eob_and_a_forwarded_copy_of_it_back_one_claim`
  - `tests/e2e/test_split_payments_more.py::test_fr35_a_dateless_total_receipt_before_both_the_balance_and_the_eob_never_claims_the_visit_twice`
  - `tests/e2e/test_split_payments_more.py::test_fr35_nine_paid_up_visits_with_one_copay_amount_are_nine_claims`
  - `tests/e2e/test_split_payments_more.py::test_fr35_a_dated_total_receipt_before_both_the_balance_and_the_eob_never_claims_the_visit_twice`
- **Status:** open
- **PR:** none yet
- **Eval:** `tests/e2e/test_split_payments.py`, `tests/e2e/test_split_payments_more.py`,
  `tests/e2e/test_split_payments_edges.py`, on recorded mail and card exports, read-only run first
- **Live:** not run
- **Live eval:** none yet
- **Source:** owner, 2026-12-13.
