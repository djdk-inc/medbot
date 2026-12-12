<h1 align="center">medbot</h1>

<p align="center">A personal medical admin bot. Phase 1: find medical charges you paid off-FSA and get them reimbursed.</p>

## Install

macOS or Linux, Python 3.12 and uv.

1. `git clone` this repo, then `uv sync`.
2. Make the data home (default `~/DATA/medbot`, or set `MEDBOT_HOME`): copy `docs/profile.example.toml` to
   `profile.toml` there and fill it in; put card exports in `charges/*.csv`.
3. For mail, put a Gmail read-only OAuth access token in `secrets/gmail_token`, then `uv run medbot gmail-sync`.
4. For the medical history sheet, put its id in `~/.config/medbot/config.toml` as `history_sheet_id = "..."`; the sheet
   needs the tabs `vaccines`, `prescriptions`, `dental records` and `physicals`.
5. `uv run medbot run`, then `uv run medbot pending` and `uv run medbot approve <draft>`.

## What it does

- **Finds** every medical charge paid off-FSA, and skips FSA-card and non-medical charges.
- **Documents** each one from the EOB or receipt in your mail, and checks the amount and the plan year.
- **Judges** each claim draft in a separate, blind process before you see it.
- **Asks** you to approve each claim, then packages it for your FSA administrator.
- **Watches** the administrator's mail to paid, and reports Unclaimed FSA $ older than 30 days.

## More

- [PRODUCT.md](PRODUCT.md): every feature, default and rule — and the feature-request queue.
- [AGENTS.md](AGENTS.md): building, testing and releasing.
- [HISTORY.md](HISTORY.md): why the code is the way it is.
- License: MIT — see [LICENSE](LICENSE).
