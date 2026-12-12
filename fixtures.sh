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
put slots.json '{"slots": [{"provider": "Bright Smile Dental", "service": "dental cleaning", "start": "2026-12-18T09:00", "end": "2026-12-18T10:00"}, {"provider": "Bright Smile Dental", "service": "dental cleaning", "start": "2026-12-19T09:00", "end": "2026-12-19T10:00"}]}'
cp fx/sheet_empty.json tmp/sheet.json
cp fx/calendar_empty.json tmp/cal.json
cp fx/tebra.json tmp/tebra.json
DUE="--cadences fx/cadence_physical.jsonl --calendar fx/calendar_empty.json"
CHECK="--service \"dental cleaning\" --plan fx/insurance_plan.json --sources fx/provider_recorded/"
BOOK=(book --service "dental cleaning" --provider "Bright Smile Dental" --at 2026-12-18T09:00 --slots fx/slots.json --calendar tmp/cal.json --portal tebra --outbox tmp/outbox.jsonl --trace traces.jsonl)
MOVE=(reschedule --service "dental cleaning" --at 2026-12-19T09:00 --slots fx/slots.json --calendar tmp/cal.json --portal tebra --outbox tmp/outbox.jsonl --trace traces.jsonl)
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
