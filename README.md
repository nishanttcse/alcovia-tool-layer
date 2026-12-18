# Alcovia tools service

## Run

Requires Python 3.10+; no third-party packages.

```bash
python server.py
```

The service listens on `http://localhost:8000` (override with `PORT`). Endpoints: `GET /tools`, `POST /tools/<tool_name>`, and `POST /reset`.

Example:

```bash
curl -X POST http://localhost:8000/tools/list_students -H "Content-Type: application/json" -d "{\"caller_id\":\"P007\",\"role\":\"parent\",\"args\":{}}"
```

Run tests with `python -m unittest -v`.

## Data findings and decisions

The dataset has shared and messy operational records: a student can have multiple parents (Tara Nair), one parent can have multiple students (Manish Sethi), and student names contain irregular spacing/case. Sessions include UTC and IST timestamps and some past sessions are still marked `scheduled`; internal/ family summaries and notes are separate. FAQs conflict: rescheduling is described as 24 hours/2 per month in F002 and 12 hours/3 per month in the more recently updated F017. Internal FAQ audience should not be exposed to teens or parents.

Authorization is enforced centrally: teens may act for themselves, parents only for linked students, and coaches only for assigned students. Public session payloads omit mentor/internal notes and expose only `summary_for_family`.

Where policy is conflicting, this service uses the latest published rescheduling FAQ (F017): 12 hours' notice and three reschedules per student per month. This is an explicit, conservative-to-the-product assumption rather than guessing: a stricter policy could have been chosen, but recency and specificity favor F017. Session timing is based on `meta.json`'s `now`, not the system clock. Missing required fields use `needs_clarification`; malformed values use `invalid_request`; unauthorized existing resources use `forbidden`; and absent resources use `not_found`. Upcoming/past classification treats both timestamps and terminal session statuses as evidence, because the sheet's scheduled status can be stale.

Action tools append audit records to `actions_log.jsonl`, mutate rescheduled sessions visibly, and send no external notifications. Reset restores `data/sessions.original.json` and clears the action log.
