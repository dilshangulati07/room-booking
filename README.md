# Room & Equipment Booking for Odoo 17

A standalone Odoo module (`room_booking`) that lets internal users book a meeting room or a piece of equipment for a time slot. It refuses double bookings and bookings outside opening hours, and explains what *would* work.

Built for the Trinity Roots Software Developer exercise.

## Run it

The module was built and tested on Odoo 17 Community. Docker Compose starts Odoo 17 and PostgreSQL 16 for this exercise.

1. Start Docker Desktop or another Docker installation with the Compose plugin. From the repository folder, run:

   ```bash
   docker compose up -d
   ```

2. Open <http://localhost:8069> and create a database. Select **Demo data** to try the sample rooms and equipment.
3. In **Apps**, clear the **Apps** filter if needed, search for **Room & Equipment Booking**, and install the module.

Demo data adds three resources: **Meeting Room A** (no approval needed), **Board Room** (approval by the admin, check-in required, lunch break 12:00–13:00) and a **Portable Projector**.

Tests:

```bash
# Odoo tests (inside Odoo, real database)
docker compose run --rm odoo odoo -d rb_test -i room_booking --test-tags /room_booking \
    --stop-after-init --db_host db --db_user odoo --db_password odoo

# The scheduling rules on their own (plain Python, no Odoo needed, 15 tests)
python3 -m unittest discover -s tests_pure -v
```

## What it does

| Requirement | How |
|---|---|
| CRUD with access control | Two groups. **User** (every internal user): sees all bookings so they can find a free slot, creates bookings only for themselves, edits/cancels only their own, can't delete. **Manager**: everything, plus resources and approvals. Done with `ir.model.access.csv` + record rules (`security/booking_security.xml`). |
| Conflict prevention | `_check_overlap` refuses any active booking that overlaps another on the same resource. The message names the clash, the **next free slot of the same length**, and **other free resources** of the same type. The form also warns while you type (onchange), before you save. |
| Availability windows | Each resource has opening hours per weekday, in the resource's own timezone. A booking must fit inside one window. Several windows per day give you a lunch break. |
| Lifecycle | Requested → Confirmed → Completed, or Cancelled. Allowed moves are a table in `booking_utils.TRANSITIONS`; writing `state` directly is refused, only the buttons and the scheduled job can change it. |
| List view default | Actions open the list first, then calendar and form. |

### Odoo integrations, automation, and booking suggestions

1. **Odoo core integration**
   - **Chatter and activities** (`mail.thread`, `mail.activity.mixin`): every change is tracked; the resource's approver gets a "To approve" to-do for each new booking, marked done when confirmed.
   - **Calendar**: a confirmed booking creates a `calendar.event` for the organiser and the attendees (Contacts). Cancelling removes it; changing the time updates it.
   - **Users and Contacts**: organiser is a `res.users`, attendees are `res.partner`, checked against the room's capacity.
2. **Automation** (`ir.cron`, every 5 minutes)
   - Reminder to the organiser 1 hour before the start.
   - **No-shows**: for resources that require check-in, a confirmed booking not checked in within the grace period (default 15 min) is cancelled, so the room is freed for others.
   - Finished bookings become Completed; Requested bookings nobody approved before the start are cancelled as expired.
3. **Smart suggestions**: when a slot is taken, the next free slot and free alternatives are computed and shown. The suggestions use scheduling rules (see trade-offs).

## Design decisions

- **The rules live in plain Python** (`models/booking_utils.py`): overlap, opening hours, next free slot and the lifecycle table. The models call them. That keeps the core logic small, readable and testable without a database (`tests_pure/`), and the Odoo tests check the same rules end to end.
- **Overlap test**: two bookings clash if `start_a < stop_b and stop_a > start_b`. Back-to-back bookings (10–11 and 11–12) are allowed. Only Requested and Confirmed bookings block a slot; Cancelled and Completed don't.
- **Requested bookings also block the slot.** Otherwise two people could both request 10:00 and the manager would have to pick one. First come, first served; if a request is refused, the slot is freed.
- **Race condition**: two people saving the same slot at the same moment could both pass the check, because neither transaction sees the other's row yet. `_lock_resources()` updates the resource row inside the check; the second transaction waits, then fails with a serialization error under Odoo's REPEATABLE READ isolation, Odoo retries the request automatically, and the retry is refused with the normal message. I chose this over a PostgreSQL exclusion constraint (`btree_gist`) because that needs a database extension that the Odoo database user may not be allowed to create.
- **Timezones**: Odoo stores datetimes in UTC. Opening hours are read in the resource's timezone, so "08:00" means 08:00 in the room's city whatever the timezone of the person booking.
- **Approval is per resource.** A projector doesn't need a manager's OK; a board room might. Changing the time or place of a confirmed booking sends it back to Requested (when approval is needed), because the approval was for that specific slot. Managers can move confirmed bookings without re-approval.
- **History is kept**: confirmed and completed bookings can't be deleted, only cancelled, and closed bookings are read-only. Cancellations record why (organiser, manager, no-show, expired).
- **No booking in the past**, except by the system itself (scheduled job, superuser).

## Simplified or left out, and why

- **No AI model.** The brief allows "AI-powered" features, but an LLM call needs an API key, costs money per request and gives answers I can't fully explain or test. The suggestion engine solves the same user problem ("what can I book instead?") deterministically. Natural-language booking with an LLM would be the next step, behind a setting.
- **No recurring bookings.** They need exceptions, edits to "this and following" and conflict handling per occurrence; Odoo Calendar already has that machinery and it would be the right thing to reuse.
- **A booking must fit inside one window on one day.** No overnight or multi-day bookings; meetings rarely need them and it keeps the rule easy to explain.
- **No public holidays / closures.** Could be added as "blocked periods" on the resource, checked exactly like a busy booking.
- **No multi-company rules.** All internal users share the same resources.
- **Reminders are chatter notes** that notify the organiser (inbox/email depending on their settings), not a custom email template.
- **Demo data has resources only**, no bookings, because booking dates depend on the install day and could fall outside opening hours.

## Files

```
room_booking/
  __manifest__.py
  models/booking_utils.py      pure rules: overlap, opening hours, next free slot, lifecycle
  models/booking_resource.py   resources and opening hours
  models/booking_booking.py    bookings: checks, lifecycle, calendar, activities, scheduled job
  security/                    groups, record rules, access rights
  data/booking_data.xml        sequence (BK/2026/0001) and the scheduled job
  views/                       list, form, calendar, search, menus
  demo/booking_demo.xml        three sample resources
  tests/test_booking.py        Odoo tests (conflicts, hours, lifecycle, access, scheduled job)
tests_pure/                    the same rules tested without Odoo
docker-compose.yml             Odoo 17 + PostgreSQL 16
```
