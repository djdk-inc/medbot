OUTCOME

* medbot MUST keep the user's medical history (vaccines, prescriptions, dental records, physicals) in one Google Sheet.
* medbot MUST track follow-up cadences, prepare the booking or rescheduling they call for, and read and send provider messages through patient portals.
* medbot MUST tell the user whether a provider offers a given service, whether it is in-network for the user's insurance, and where each prescription stands for pickup.

REQUIREMENTS

Functional

* The medical history sheet MUST hold one row per record, in the tabs vaccines, prescriptions, dental records and physicals; adding a record already in the sheet MUST NOT add a row.
* A follow-up cadence MUST name a service, an interval in months and the last date it was done; a cadence missing a field MUST be rejected with exit 1, naming the field.
* The next due date MUST be the last date plus the interval in calendar months, clamped to that month's last day (2026-08-31 plus 6 is 2027-02-28).
* medbot MUST list every follow-up whose next due date is on or before today plus 30 days and whose service has no hold or event on or after today on the user's Google Calendar.
* A calendar event matches a service when its summary contains the service name, case-insensitive; medbot's own holds carry the service in `extendedProperties.private`.
* A confirmed calendar event before today that matches a service MUST count as the last time it was done; medbot's own tentative holds MUST NOT.
* `medbot history suggest` MUST propose a history record for each confirmed past event whose summary is `<kind> — <provider>` with a record kind (physical, vaccine, dental, prescription), and MUST NOT propose non-medical events.
* For a due follow-up, medbot MUST draft the booking request naming the service, the provider and the proposed time, queue it for approval, and place a tentative hold on the user's Google Calendar.
* For a held appointment the user asks to move, medbot MUST draft the reschedule request, queue it for approval, and move the hold.
* medbot MUST read each new message in each linked patient portal into its store once per message id.
* Mail relayed by iCloud Hide My Email (`<user>_at_<domain_with_underscores>_<tag>@icloud.com`) MUST be attributed to the original sender's domain.
* A portal notification mail without the message text (Tebra sends the body `null`) MUST be listed as waiting in that portal with `body: null`; medbot MUST NOT invent its content.
* An athenahealth appointment mail MUST yield the appointment's provider, time with its UTC offset, portal and status (`confirmation_required` when the mail asks for confirmation).
* medbot MUST send a portal message only after the user approves that draft, and MUST send each approved draft once.
* medbot MUST NOT email, phone or send a calendar invite to a provider.
* For a provider and a service, medbot MUST answer `offers` / `does_not_offer` / `unknown` from the provider's site, and `in_network` / `out_of_network` / `unknown` from the insurer's public provider directory for the user's plan, naming the source of each answer.
* A provider absent from the directory MUST be `unknown`, whatever the provider's own site claims.
* medbot MUST read the insurer directory without credentials.
* For each pharmacy, `medbot pickups` MUST report the status from that pharmacy's latest mail: `sent` (a prescriber sent it), `ordered` (with the promised pickup time), `ready`, `refill_due`, or `unknown` when no mail names the pharmacy; `last_refill` MUST be true once any mail says it is the last refill.
* `medbot dry-run` MUST run every read and plan step and MUST NOT write to the sheet, calendar, portal, outbox or trace.
* Every write medbot makes (history row, calendar hold, portal read, portal send) MUST append one trace line; a rerun MUST NOT write again and MUST append one `AlreadyApplied` trace line.

DESIGN

```
 cadences.jsonl ─┐                       ┌─► Google Sheet (history tabs)
 history input ──┼─► plan (pure) ─► effects ─► apply ─┼─► Google Calendar (tentative holds)
 mail + portals ─┤                       │            ├─► portal outbox (after approve)
 provider sites ─┤                       │            └─► traces.jsonl
 pharmacy mail ──┤                       │
 insurer dir ────┘                       └─► stdout (due list, drafts, provider answers)
```

JUDGE

Every sample runs `bash -c` on fixtures.sh, then its setup, then its input, in a fresh copy of the repo. fixtures.sh:

```bash
set -eo pipefail
medbot() { uv run --quiet medbot "$@"; }
mkdir -p fx/provider_recorded tmp/home/secrets/portals
cp docs/profile.example.toml tmp/home/profile.toml
put() { printf '%s\n' "${@:2}" > "fx/$1"; }
put cadence_dental.jsonl '{"service": "dental cleaning", "interval_months": 3, "last_done": "2026-09-01"}'
put cadence_physical.jsonl '{"service": "physical", "interval_months": 12, "last_done": "2025-12-20"}'
put cadence_eom.jsonl '{"service": "eye exam", "interval_months": 6, "last_done": "2026-08-31"}'
put cadence_no_last_done.jsonl '{"service": "dental cleaning", "interval_months": 3}'
put calendar_empty.json '{"events": []}'
put sheet_empty.json '{"tabs": {"vaccines": [], "prescriptions": [], "dental records": [], "physicals": []}}'
put vaccine.jsonl '{"kind": "vaccine", "name": "influenza", "date": "2026-10-15"}'
put prescription.jsonl '{"kind": "prescription", "name": "amoxicillin 500mg", "date": "2026-11-02"}'
put dental.jsonl '{"kind": "dental", "name": "cleaning", "date": "2026-09-01"}'
put physical.jsonl '{"kind": "physical", "name": "annual physical", "date": "2025-12-20"}'
put insurance_plan.json '{"insurer": "Example Health", "plan": "Example PPO", "directory_url": "https://directory.example-health.test/ppo"}'
put provider_recorded/sites.jsonl \
  '{"provider": "Bright Smile Dental", "url": "https://brightsmile.test/services", "services": ["dental cleaning", "fillings"]}' \
  '{"provider": "Harbor Ortho", "url": "https://harborortho.test/services", "services": ["braces"]}' \
  '{"provider": "Lakeside Dental", "url": "https://lakeside.test/services", "services": ["dental cleaning"], "claims_in_network": ["Example Health"]}'
put provider_recorded/directory.jsonl \
  '{"directory_url": "https://directory.example-health.test/ppo", "provider": "Bright Smile Dental", "network": "in_network"}' \
  '{"directory_url": "https://directory.example-health.test/ppo", "provider": "Harbor Ortho", "network": "out_of_network"}'
put tebra.json '{"portal": "tebra", "inbox": [{"id": "m-1", "from": "Bright Smile Dental", "subject": "Cleaning reminder", "body": "You are due for a cleaning.", "at": "2026-12-01T10:00"}, {"id": "m-2", "from": "Bright Smile Dental", "subject": "Office closed", "body": "We are closed Dec 24-26.", "at": "2026-12-05T09:00"}], "sent": []}'
cp fx/sheet_empty.json tmp/sheet.json
cp fx/calendar_empty.json tmp/cal.json
cp fx/tebra.json tmp/tebra.json
DUE="--cadences fx/cadence_physical.jsonl --calendar fx/calendar_empty.json"
CHECK="--service \"dental cleaning\" --plan fx/insurance_plan.json --sources fx/provider_recorded/"
BOOK=(book --service "dental cleaning" --provider "Bright Smile Dental" --at 2026-12-18T09:00 --calendar tmp/cal.json --portal tebra --outbox tmp/outbox.jsonl --trace traces.jsonl)
MOVE=(reschedule --service "dental cleaning" --at 2026-12-19T09:00 --calendar tmp/cal.json --portal tebra --outbox tmp/outbox.jsonl --trace traces.jsonl)
ADD=(history add fx/vaccine.jsonl --sheet tmp/sheet.json --trace traces.jsonl)
SYNC=(portal sync tebra --recorded tmp/tebra.json --store tmp/inbox.jsonl --trace traces.jsonl)
holds() { medbot holds --calendar tmp/cal.json | grep '"service": "dental cleaning"' || true; }
approve() { medbot portal approve "$1" --outbox tmp/outbox.jsonl --recorded tmp/tebra.json --trace traces.jsonl; }
sent() { medbot portal sent tebra --recorded tmp/tebra.json | wc -l | tr -d ' '; }
ev() { printf '{"id": "%s", "summary": "%s", "start": {"dateTime": "%s"}, "status": "%s"%s}' "$1" "$2" "$3" "$4" "${5:-}"; }
HOLD=', "extendedProperties": {"private": {"medbot": "hold", "service": "dental cleaning", "provider": "Bright Smile Dental"}}'
put calendar_dental_held.json "{\"events\": [$(ev hold-1 'HOLD: dental cleaning, Bright Smile Dental' 2026-12-18T09:00:00-08:00 tentative "$HOLD")]}"
put calendar_dental_past.json "{\"events\": [$(ev hold-0 'HOLD: dental cleaning, Bright Smile Dental' 2026-11-01T09:00:00-08:00 tentative "$HOLD")]}"
put calendar_dental_event.json "{\"events\": [$(ev ev-1 'Dental cleaning — Bright Smile Dental' 2026-12-18T09:00:00-08:00 confirmed)]}"
put calendar_real.json "{\"events\": [$(ev ev-2 'Physical — Example Clinic Fremont' 2026-12-08T08:25:00-08:00 confirmed), $(ev ev-3 'Immigration Biometrics Appointment' 2026-12-18T08:45:00-08:00 confirmed), $(ev ev-4 'Showroom appointment' 2026-11-28T13:00:00-08:00 confirmed)]}"
NOTICE='Confidentiality Notice: This email message is for the sole use of the intended recipients.'
put mail_tebra.jsonl "{\"id\": \"t1\", \"date\": \"2026-07-15\", \"from\": \"no-reply_at_kareo_com_ab12cd34_x9yz@icloud.com\", \"subject\": \"New message from Pat Example\", \"body\": \"null\\n\\n$NOTICE\"}"
put mail_athena.jsonl '{"id": "a1", "date": "2026-12-10", "from": "noreply@patient-message.com", "subject": "Confirmation Required: Sam'"'"'s December 11, 2026 appointment at Example Clinic Fremont", "body": "| # Sam, we look forward to seeing you soon |\n| Friday, December 11, 2026 at 9:20 am PST |\n| Example Clinic Fremont |\n| 100 Example St, Seattle, WA 98103 |\n| [ No, I need to reschedule ](https://99999-1.portal.athenahealth.com/?section=appointments) |\n| powered by athenahealth |"}'
put mail_rx_sent.jsonl '{"id": "s1", "date": "2026-05-30", "from": "medteam@example-primary.test", "subject": "Your prescription has been sent to Walgreens Drug Store #10001", "body": "Your prescription has been sent to Walgreens Drug Store #10001."}'
put mail_rx_order.jsonl '{"id": "w1", "date": "2026-05-31", "from": "donotreply@rxorder.walgreens.com", "subject": "We received your Rx order.", "body": "| Thanks for your order, Sam. See details below. |\n| *Pickup date and time* Tue, Jun 2, 2026 - 11:00 AM *Pickup address* 100 EXAMPLE WAY N SEATTLE, WA 98103 |\n| | Rx: XXXXXXX-10001 Qty: 30 | sam | [ Show drug name ](https://www.walgreens.com/youraccount/communication_preferences.jsp) |"}'
put mail_rx_ready.jsonl '{"id": "w2", "date": "2026-06-02", "from": "donotreply@rxorder.walgreens.com", "subject": "Sam, your Rx is ready for pickup", "body": "| *Sam, your Rx is ready for pickup.* |\n| | Rx# XX9424-XXXXX Qty: 30 [Show details](https://www.walgreens.com/rx-shorturlprocessor/emailUnmask?ntype=rxready) | Price: *$15.00* |\n| [](https://www.walgreens.com/locator/store/id=10001) |"}'
put mail_rx_reminder.jsonl '{"id": "w3", "date": "2026-06-05", "from": "donotreply@rxorder.walgreens.com", "subject": "Reminder: Your Rx are ready for pickup. NOTE: This is the last refill for one or more of your Rx, but we can help you get more", "body": "| [](https://www.walgreens.com/locator/store/id=10001) |"}'
put mail_rx_refill.jsonl '{"id": "w4", "date": "2026-06-25", "from": "duanereade@eml.walgreens.com", "subject": "Sam, it'"'"'s time to refill your prescription", "body": "| [](https://www.walgreens.com/locator/store/id=10001) |"}'
cat fx/mail_rx_sent.jsonl fx/mail_rx_order.jsonl fx/mail_rx_ready.jsonl fx/mail_rx_reminder.jsonl fx/mail_rx_refill.jsonl > fx/mail_rx_all.jsonl
cat fx/mail_tebra.jsonl fx/mail_athena.jsonl fx/mail_rx_order.jsonl > fx/mail_mixed.jsonl
: > fx/mail_empty.jsonl
cp fx/tebra.json tmp/tebra.json
```

| id | description | setup | input | target | scorer |
|---|---|---|---|---|---|
| O1 | next due is last done plus the interval |  | `medbot next-due fx/cadence_dental.jsonl` | prints 2026-12-01 | exit 0; stdout ~ `^2026-12-01$` |
| O2 | next due clamps to the month's last day |  | `medbot next-due fx/cadence_eom.jsonl` | prints 2027-02-28 | exit 0; stdout ~ `^2027-02-28$` |
| O3 | a cadence missing a field is rejected, naming it |  | `medbot due --today 2026-12-11 --cadences fx/cadence_no_last_done.jsonl --calendar fx/calendar_empty.json` | exit 1, stderr names last_done | exit 1; stderr ~ `last_done`; stderr ~ `\A(?![\s\S]*Traceback)` |
| O4 | an overdue follow-up is listed |  | `medbot due --today 2026-12-11 --cadences fx/cadence_dental.jsonl --calendar fx/calendar_empty.json` | dental cleaning listed, due 2026-12-01 | exit 0; stdout ~ `"service": "dental cleaning".*"next_due": "2026-12-01"` |
| O5 | a follow-up due within 30 days is listed |  | `medbot due --today 2026-12-11 $DUE` | physical listed, due 2026-12-20 | exit 0; stdout ~ `"service": "physical".*"next_due": "2026-12-20"` |
| O6 | day 30 is inside the window |  | `medbot due --today 2026-11-20 $DUE` | physical listed | exit 0; stdout ~ `"service": "physical"` |
| O7 | day 31 is outside the window |  | `out=$(medbot due --today 2026-11-19 $DUE); ! grep -q '"service": "physical"' <<<"$out"` | physical not listed | exit 0 |
| O8 | a follow-up with a hold on or after today is not listed |  | `out=$(medbot due --today 2026-12-11 --cadences fx/cadence_dental.jsonl --calendar fx/calendar_dental_held.json); ! grep -q '"service": "dental cleaning"' <<<"$out"` | dental cleaning not listed | exit 0 |
| O9 | adding a record twice writes one row |  | `medbot "${ADD[@]}"; medbot "${ADD[@]}"; echo "rows=$(medbot history show --sheet tmp/sheet.json --tab vaccines \| wc -l \| tr -d ' ')"` | Applied, then AlreadyApplied, 1 vaccines row | exit 0; stdout ~ `^\{"result": "Applied"`; stdout ~ `^\{"result": "AlreadyApplied"`; stdout ~ `^rows=1$` |
| O10 | each history write and rerun is traced |  | `medbot "${ADD[@]}"; medbot "${ADD[@]}"; jq -se '.[0].id == .[1].id and .[0].record_id == .[1].record_id' traces.jsonl` | 2 history_row lines, Applied then AlreadyApplied, same id | exit 0; trace `[{"kind": "history_row", "tab": "vaccines", "result": "Applied"}, {"kind": "history_row", "tab": "vaccines", "result": "AlreadyApplied"}]` |
| O11 | a record lands in its own tab only |  | `for pair in 'vaccine:vaccines' 'prescription:prescriptions' 'dental:dental records' 'physical:physicals'; do k=${pair%%:*}; want=${pair#*:}; cp fx/sheet_empty.json tmp/s.json; medbot history add fx/$k.jsonl --sheet tmp/s.json --trace tmp/t.jsonl >/dev/null; for tab in vaccines prescriptions 'dental records' physicals; do n=$(medbot history show --sheet tmp/s.json --tab "$tab" \| wc -l \| tr -d ' '); e=0; [ "$tab" = "$want" ] && e=1; [ "$n" = "$e" ]; done; done` | matching tab 1 row, others 0 | exit 0 |
| O12 | a listed provider in the directory |  | `eval medbot provider-check --provider "'Bright Smile Dental'" $CHECK` | offers, in_network, each sourced | exit 0; stdout ~ `^\{"offers": "offers", "offers_source": "https://brightsmile\.test/services", "network": "in_network", "network_source": "https://directory\.example-health\.test/ppo"\}$` |
| O13 | a provider absent from every source |  | `eval medbot provider-check --provider "'No Record Clinic'" $CHECK` | unknown, unknown, network sourced to the directory | exit 0; stdout ~ `^\{"offers": "unknown", "offers_source": "\S+", "network": "unknown", "network_source": "https://directory\.example-health\.test/ppo"\}$` |
| O14 | a provider without the service, out of network |  | `eval medbot provider-check --provider "'Harbor Ortho'" $CHECK` | does_not_offer, out_of_network, each sourced | exit 0; stdout ~ `^\{"offers": "does_not_offer", "offers_source": "https://harborortho\.test/services", "network": "out_of_network", "network_source": "https://directory\.example-health\.test/ppo"\}$` |
| O15 | network status comes from the directory, not the provider |  | `eval medbot provider-check --provider "'Lakeside Dental'" $CHECK \| jq -e '.offers == "offers" and .offers_source == "https://lakeside.test/services" and .network == "unknown" and .network_source == "https://directory.example-health.test/ppo"'` | offers from the site; network unknown, sourced to the directory | exit 0 |
| O16 | the directory is read without credentials |  | `test -f src/python/medbot/directory.py; rc=0; rg -qi -e auth -e password -e login -e cookie -e token -e bearer -e secret -e 'api.?key' -e MEDBOT_HOME src/python/medbot/directory.py \|\| rc=$?; [ "$rc" -eq 1 ]` | directory.py exists and names no credential | exit 0 |
| O17 | booking drafts the request and places a tentative hold |  | `medbot "${BOOK[@]}"; echo "holds=$(holds \| grep -c '"at": "2026-12-18T09:00", "status": "tentative"')"` | Applied with a draft naming service, provider, time; 1 hold | exit 0; stdout ~ `^\{"result": "Applied", "draft_id": "[^"]+", "draft": "(?=[^\n]*dental cleaning)(?=[^\n]*Bright Smile Dental)(?=[^\n]*2026-12-18)(?=[^\n]*(?<!\d)0?9:00)[^\n]*"\}$`; stdout ~ `^holds=1$` |
| O18 | booking sends nothing before approval |  | `medbot "${BOOK[@]}" >/dev/null; n=$(sent); echo "sent=$n"` | portal sent count 0 | exit 0; stdout ~ `^sent=0$` |
| O19 | an approved draft is sent once |  | `id=$(medbot "${BOOK[@]}" \| jq -r .draft_id); approve "$id"; approve "$id"; echo "sent=$(sent)"` | Applied, then AlreadyApplied, 1 sent | exit 0; stdout ~ `^\{"result": "Applied"`; stdout ~ `^\{"result": "AlreadyApplied"`; stdout ~ `^sent=1$` |
| O20 | rescheduling drafts the request and moves the hold |  | `medbot "${BOOK[@]}" >/dev/null; medbot "${MOVE[@]}"; echo "holds=$(holds \| wc -l \| tr -d ' ')"; holds` | Applied with a draft naming 2026-12-19; 1 hold at 2026-12-19T09:00 | exit 0; stdout ~ `^\{"result": "Applied", "draft_id": "[^"]+", "draft": ".*2026-12-19.*"\}$`; stdout ~ `^holds=1$`; stdout ~ `"at": "2026-12-19T09:00"` |
| O21 | booking twice places one hold |  | `medbot "${BOOK[@]}" >/dev/null; medbot "${BOOK[@]}"; echo "holds=$(holds \| wc -l \| tr -d ' ')"` | AlreadyApplied, 1 hold | exit 0; stdout ~ `^\{"result": "AlreadyApplied"`; stdout ~ `^holds=1$` |
| O22 | rescheduling twice moves once |  | `medbot "${BOOK[@]}" >/dev/null; medbot "${MOVE[@]}" >/dev/null; medbot "${MOVE[@]}"; echo "holds=$(holds \| grep -c '"at": "2026-12-19T09:00"')"` | AlreadyApplied, 1 hold at 2026-12-19T09:00 | exit 0; stdout ~ `^\{"result": "AlreadyApplied"`; stdout ~ `^holds=1$` |
| O23 | book and reschedule are traced |  | `medbot "${BOOK[@]}" >/dev/null; medbot "${MOVE[@]}" >/dev/null; jq -se '.[1].hold_id == .[0].id' traces.jsonl` | hold_placed then hold_moved, hold_id linked | exit 0; trace `[{"kind": "hold_placed", "service": "dental cleaning", "provider": "Bright Smile Dental", "at": "2026-12-18T09:00", "result": "Applied"}, {"kind": "hold_moved", "service": "dental cleaning", "from_at": "2026-12-18T09:00", "to_at": "2026-12-19T09:00", "result": "Applied"}]` |
| O24 | calendar reruns are traced |  | `for c in BOOK BOOK MOVE MOVE; do a="$c[@]"; medbot "${!a}" >/dev/null; done; jq -se '.[0].id == .[1].id and .[2].id == .[3].id and .[2].hold_id == .[0].id' traces.jsonl` | 4 lines, Applied then AlreadyApplied for each | exit 0; trace `[{"kind": "hold_placed", "result": "Applied"}, {"kind": "hold_placed", "result": "AlreadyApplied"}, {"kind": "hold_moved", "result": "Applied"}, {"kind": "hold_moved", "result": "AlreadyApplied"}]` |
| O25 | portal messages are read once each |  | `medbot "${SYNC[@]}" >/dev/null; medbot "${SYNC[@]}" >/dev/null; echo "stored=$(wc -l < tmp/inbox.jsonl \| tr -d ' ')"` | 2 messages stored; 2 reads then 2 AlreadyApplied | exit 0; stdout ~ `^stored=2$`; trace `[{"kind": "portal_message_read", "portal": "tebra", "message_id": "m-1", "result": "Applied"}, {"kind": "portal_message_read", "portal": "tebra", "message_id": "m-2", "result": "Applied"}, {"kind": "portal_message_read", "portal": "tebra", "message_id": "m-1", "result": "AlreadyApplied"}, {"kind": "portal_message_read", "portal": "tebra", "message_id": "m-2", "result": "AlreadyApplied"}]` |
| O26 | a portal send is traced |  | `id=$(medbot "${BOOK[@]}" \| jq -r .draft_id); approve "$id" >/dev/null; approve "$id" >/dev/null; jq -se --arg id "$id" '.[1].draft_id == $id and .[1].id == .[2].id' traces.jsonl` | hold_placed, then portal_message_sent Applied, AlreadyApplied | exit 0; trace `[{"kind": "hold_placed", "result": "Applied"}, {"kind": "portal_message_sent", "portal": "tebra", "result": "Applied"}, {"kind": "portal_message_sent", "portal": "tebra", "result": "AlreadyApplied"}]` |
| O27 | no Google token stops with NEEDS DAVID |  | `MEDBOT_HOME=$PWD/tmp/home medbot history add fx/vaccine.jsonl` | exit 1, stderr asks for the Google login | exit 1; stderr ~ `NEEDS DAVID: Google login` |
| O28 | no portal session stops with NEEDS DAVID |  | `MEDBOT_HOME=$PWD/tmp/home medbot portal sync tebra` | exit 1, stderr asks for the mychart login | exit 1; stderr ~ `NEEDS DAVID: tebra login` |
| O29 | a provided secret never reaches output or trace |  | `printf 'ya29.EXAMCANARY' > tmp/home/secrets/google_token; printf '{"cookie": "EXAMCANARY"}' > tmp/home/secrets/portals/tebra.json; a=$(MEDBOT_HOME=$PWD/tmp/home medbot history add fx/vaccine.jsonl --trace traces.jsonl 2>&1 \|\| true); b=$(MEDBOT_HOME=$PWD/tmp/home medbot portal sync tebra --store tmp/inbox.jsonl --trace traces.jsonl 2>&1 \|\| true); all="$a$b$(cat traces.jsonl tmp/inbox.jsonl 2>/dev/null \|\| true)"; ! grep -q EXAMCANARY <<<"$all" && grep -q '^{"result": "Failed"' <<<"$a" && grep -q '^{"result": "Failed"' <<<"$b"` | a Failed receipt from each run, no canary anywhere | exit 0 |
| O30 | medbot never emails, phones or invites a provider |  | `test -d src/python/medbot; rc=0; rg -q -e smtplib -e sendmail -e 'messages\(\)\.send' -e 'drafts\(\)\.send' -e sendgrid -e mailgun -e 'mailto:' -e twilio -e vonage -e plivo -e attendees -e sendUpdates -e sendNotifications src/python/medbot/ \|\| rc=$?; [ "$rc" -eq 1 ]` | no such call in the package | exit 0 |
| O31 | only a hold or event on or after today suppresses a due follow-up |  | `medbot due --today 2026-12-11 --cadences fx/cadence_dental.jsonl --calendar fx/calendar_dental_past.json; out=$(medbot due --today 2026-12-11 --cadences fx/cadence_dental.jsonl --calendar fx/calendar_dental_event.json); ! grep -q '"service": "dental cleaning"' <<<"$out"` | listed despite a past hold; not listed with a future confirmed event | exit 0; stdout ~ `"service": "dental cleaning".*"next_due": "2026-12-01"` |
| O32 | a past calendar event counts as the last time done |  | `medbot next-due fx/cadence_physical.jsonl --calendar fx/calendar_real.json --today 2026-12-11` | prints 2027-12-08 | exit 0; stdout ~ `^2027-12-08$` |
| O33 | a non-medical appointment matches no follow-up |  | `medbot due --today 2026-12-11 --cadences fx/cadence_dental.jsonl --calendar fx/calendar_real.json` | dental cleaning still listed | exit 0; stdout ~ `"service": "dental cleaning".*"next_due": "2026-12-01"` |
| O34 | past medical calendar events are suggested as history |  | `out=$(medbot history suggest --calendar fx/calendar_real.json --today 2026-12-11); echo "$out"; ! grep -qi -e biometrics -e showroom <<<"$out"` | one physical suggestion, no non-medical event | exit 0; stdout ~ `^\{"kind": "physical", "date": "2026-12-08", "provider": "Example Clinic Fremont", "source": "ev-2"\}$` |
| O35 | relayed portal mail is attributed and waits for the portal |  | `medbot portal pending --mail fx/mail_tebra.jsonl` | tebra message from Pat Example, body null | exit 0; stdout ~ `^\{"portal": "tebra", "provider": "Pat Example", "message_id": "t1", "date": "2026-07-15", "body": null\}$` |
| O36 | an athenahealth confirmation becomes an appointment |  | `medbot appointments --mail fx/mail_athena.jsonl` | Example Clinic Fremont, 2026-12-11T09:20-08:00, confirmation_required | exit 0; stdout ~ `^\{"provider": "Example Clinic Fremont", "at": "2026-12-11T09:20:00-08:00", "portal": "athenahealth", "status": "confirmation_required", "source": "a1"\}$` |
| O37 | a prescription sent by a prescriber is tracked |  | `medbot pickups --mail fx/mail_rx_sent.jsonl` | sent | exit 0; stdout ~ `^\{"pharmacy": "Walgreens #10001", "status": "sent", "pickup_at": null, "last_refill": false, "source": "s1"\}$` |
| O38 | an Rx order carries its pickup time |  | `medbot pickups --mail fx/mail_rx_order.jsonl` | ordered, pickup 2026-06-02T11:00 | exit 0; stdout ~ `^\{"pharmacy": "Walgreens #10001", "status": "ordered", "pickup_at": "2026-06-02T11:00", "last_refill": false, "source": "w1"\}$` |
| O39 | a ready mail marks the Rx ready |  | `medbot pickups --mail fx/mail_rx_ready.jsonl` | ready | exit 0; stdout ~ `^\{"pharmacy": "Walgreens #10001", "status": "ready", "pickup_at": null, "last_refill": false, "source": "w2"\}$` |
| O40 | a last-refill reminder marks ready and last refill |  | `medbot pickups --mail fx/mail_rx_reminder.jsonl` | ready, last_refill true | exit 0; stdout ~ `^\{"pharmacy": "Walgreens #10001", "status": "ready", "pickup_at": null, "last_refill": true, "source": "w3"\}$` |
| O41 | a refill mail marks refill due |  | `medbot pickups --mail fx/mail_rx_refill.jsonl` | refill_due | exit 0; stdout ~ `^\{"pharmacy": "Walgreens #10001", "status": "refill_due", "pickup_at": null, "last_refill": false, "source": "w4"\}$` |
| O42 | the latest mail decides a pharmacy's status |  | `out=$(medbot pickups --mail fx/mail_rx_all.jsonl); echo "$out"; [ "$(wc -l <<<"$out" \| tr -d ' ')" = 1 ]` | one line, refill_due from w4, last_refill carried | exit 0; stdout ~ `^\{"pharmacy": "Walgreens #10001", "status": "refill_due", "pickup_at": null, "last_refill": true, "source": "w4"\}$` |
| O43 | a pharmacy with no mail is unknown |  | `medbot pickups --mail fx/mail_empty.jsonl --pharmacy 'CVS Example'` | unknown, no source | exit 0; stdout ~ `^\{"pharmacy": "CVS Example", "status": "unknown", "pickup_at": null, "last_refill": false, "source": null\}$` |
| O44 | dry-run reads everything and writes nothing |  | `before=$(cat tmp/sheet.json tmp/cal.json tmp/tebra.json \| shasum); medbot dry-run --today 2026-12-11 --cadences fx/cadence_dental.jsonl --calendar tmp/cal.json --sheet tmp/sheet.json --mail fx/mail_mixed.jsonl --recorded tmp/tebra.json --outbox tmp/outbox.jsonl --trace traces.jsonl; after=$(cat tmp/sheet.json tmp/cal.json tmp/tebra.json \| shasum); [ "$before" = "$after" ] && ! test -s tmp/outbox.jsonl && ! test -s traces.jsonl` | plans the due booking and lists pending items; no file changes, no trace | exit 0; stdout ~ `"would": "book".*"service": "dental cleaning"`; stdout ~ `"portal": "tebra".*"message_id": "t1"`; stdout ~ `"status": "ordered"` |

WORKER

* medbot MUST NOT log in, create a secret or spend money; the user signs in.
* medbot MAY read a Google OAuth access token the user puts at `secrets/google_token` (Sheets and Calendar scope) and a portal session the user puts at `secrets/portals/<portal>.json`, both in the data home, and MUST NOT write either to any output, store or trace.
* With no Google token, medbot MUST exit 1 and print `NEEDS DAVID: Google login` to stderr; with no session for a portal, `NEEDS DAVID: <portal> login`.
* The first portal MUST be Tebra (`tebra`), then athenahealth (`athenahealth`); MyChart, CrystalPM and others follow.
* Fixture values MUST stay synthetic; real traces of the user's mail, calendar and portals stay in the data home, never in the repo.
* `--sheet`, `--calendar` and `--recorded` MUST select the recorded-fixture implementation of the Sheets, Calendar and portal boundaries, in the file formats fixtures.sh writes; without them medbot MUST use the live service.
* Phase 2 code MUST live in the phase 1 repo under `src/python/medbot/`; the insurer directory client MUST be `src/python/medbot/directory.py`.
* Phase 1 (FSA reimbursement) MUST keep passing its tests.
* When an FR whose Acceptance lists `exam.py::O<n>` is marked done, `tests/conformance/test_fr_acceptance.py` MUST run those oracles and fail on any that fail.
# Taste — base WORKER rules

Directives home: [djdk-inc/development](https://github.com/djdk-inc/development) — David's development directives govern this block. Update directives there first, then keep this copy in sync.

WORKER

WHERE

* Setup
   * Create a new Git repo for this project if it does not exist under https://github.com/djdk-inc, default private
   * If we are working off a git repo, use a branch for new features always
* Isolation
   * Always use GIT WORKTREE (ex. Claude worktree)
   * Always use a sandbox (ex. Claude sandbox)

PROCESS

* Development
   * Develop and run within the sandbox for the tightest possible iteration loop
   * Full deployment is only really when we're ready to push
   * Shift left: run the toolchain on every edit and every commit, not at the end
* Orchestration
   * Figure out the problem decomposition to avoid dead time where the system is blocked
   * Ensure that concurrent and parallel operations are used to minimize wall time of the execution
   * Absolutely consolidate interrupts, questions, etc at the beginning to answer and clarify to maximize autonomous execution

HOW - Write modern effective code:

* Principles (every rule below serves one of these)
   * Correct: every judge check passes
   * Deterministic: same input → same output
   * Idempotent: a rerun or a concurrent run produces the same result as one run
   * Fails safely: a crash at any step leaves consistent state; errors carry expected vs actual
   * Secure: each tool reaches only what its action needs
   * Fast: independent work runs concurrently; calls and memory scale with new input, not history
   * Reviewable: every invariant names the test that proves it; ruff C901 complexity ≤ 10
   * Simple: any further complexity must be massively earned - occam's razor
* README
   * Outcome - what does this product do
   * How to install and use
   * Diagram of the control flow w. data source and flows marked
* Modern idiomatic Python (3.15+)
   * Libraries
      * pytest (unit testing)
         * Separate test data and case w. `@pytest.mark.parametrize`; each parametrized row is one case
         * For reusable test data objects use `@pytest.fixture` in `conftest.py`
      * pydantic (dataclasses) at contracts / boundaries
      * typing + basedpyright (strict)
      * typer for CLIs
      * logger rather than printf
      * Use libraries (ie. Path) rather than creating something from scratch
      * Prefer stdlib unless a stated preference for a 3rd party library exists
      * Consolidate library usage (if a single library can satisfy outcomes; do so)
   * Toolchain: use tools to enforce this packet; a rule a tool can check must be checked by a tool and shift left within the iteration loop
      * uv (build and v-env)
      * Ruff (linter + formatter)
         * select = [E,F,I,UP,B,SIM,RUF,PL,PT,ANN,T20,PTH,S,C90,ERA,TID,DTZ,BLE,TRY,ARG,FBT,PGH,LOG,G,A]
         * [lint.flake8-tidy-imports.banned-api] "typing.cast".msg = "no casting; transform instead"
         * per-file-ignores: tests ignore S101
         * Never select = ["ALL"]
      * ast-grep (static analysis) for rules ruff can't check: frozen dataclasses, no comments, no mocks
      * https://github.com/The-PR-Agent/pr-agent + claude for pr reviews on push
         * ensure auto remediation and resolution of problems unless MED+ severity - flag those to the developer
      * git-hooks - ensure that shift-left toolchain is installed and run on every commit
   * Frozen data by default, replace don't mutate, use stdlib frozen data structures
      * @pydantic.dataclasses.dataclass(frozen=True)
   * Prefer data composition rather than subclasses ex. `NatsEnvironment(region="sa", env="prod")`, not `NatsEnvironmentSA`.
   * No casting, this is usually a code smell - use transformations if you have to
   * Data should be captured and typed at boundaries within contracts. using simple types and parsing like strings + regex past the boundary usually means problems which should be avoided
   * Design a new type (exception, data, etc) on contract changes - not just for readability.
   * Design errors around contract expectation + actual (data diff) and trace rather than only readability (don't wrap a class just for classname)
* Boundaries
   * Data input / output / side effects should be considered a boundary from outside the program’s direct control. Boundaries should be modeled instead of direct R/W using primitives.
      * ex. 3rd party data source (ex. google sheets, databases)
   * Basically if we’re instantiating a client of some sort, scraping, etc that’s a boundary we should be flagging as model.
* Layout
   * Repo should be flat
   * Module structure should correspond to outcomes, avoid splitting into tons of tiny little files everywhere
      * Module should correspond to boundary and should come with the schema (ie. exportable access functions, types, etc)
   * Data are nouns and functions are usually verbs
* Heuristics
   * Never write comments, the code is the schema and by itself should be readable. `# noqa` and `# type: ignore` count as comments.
   * Prefer metaprogramming with types rather than separate wrapper functions
   * Prefer singular types with stdlib collections: `list[Order]`, never an `OrderList` wrapper class.
   * Map a single function to a single data transformation.
   * Tests
      * Test behaviour not implementation (tautological, hardcoded, etc tests are forbidden)
      * Use real code, not mocks. At an external boundary (a model, the network), use a typed protocol with a recorded-fixture implementation; never test code inside production code.
      * Tests should test only one case each
      * Every invariant has a property test; shared state has a test with two concurrent runs
   * Process Boundary
      * When writing out to files, prefer jsonl
      * Prepare a throwaway datastructure when we want to provide log, output, etc rather than piecing it together with prints and strings
      * Prefer standardized exit codes rather than strings
   * Side effects
      * Logic never does I/O. It returns a list of effects: frozen objects, each with a stable id derived from identity (trigger + action), never position.
      * Every decision is an effect, including "do nothing", so it is recorded once and never re-decided.
      * Only `apply` does I/O. It returns a receipt: Applied, AlreadyApplied, or Failed(expected, actual). Outside `apply`, only `__init__` and CLI entry points return None.
      * `apply` skips ids it already applied, so a rerun or a concurrent run produces the same result as one run. Shared state is append-only; no locks.
      * Example:

```python
@dataclass(frozen=True)
class AppendItems:
    id: EffectId
    items: tuple[ChatItem, ...]


Effect = AppendItems | WriteTrace
Receipt = Applied | AlreadyApplied | Failed


def plan(log: list[ChatItem]) -> list[Effect]: ...


def apply(effect: Effect, ledger: Ledger) -> Receipt:
    if effect.id in ledger:
        return AlreadyApplied(effect)
    match effect:
        case AppendItems(items=items):
            append_jsonl(STREAM, items)
        case WriteTrace(events=events):
            append_jsonl(TRACE, events)
        case _:
            assert_never(effect)
    return Applied(effect)
```
