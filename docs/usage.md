# Usage

`/tutorial` shows this in Discord. `/help` lists every command.

## 1. Set up (execs, once)
| Do | Command |
|---|---|
| Give exec roles access | `/permissions add` |
| Link Rubric | `/rubric setup` (see below) |
| Turn on verification | `/verify setup` |
| Pick request/notification channels | `/exec set_channels` |
| Sign-in Google Form | `/attendance set_default_form` |

**Rubric session ID and society ID:** log into Rubric → Inspect → **Network** → click any request to `api.hellorubric.com` → **Payload** → copy `sessionid` and `societyID`.

## 2. Members
- Verify: `/verify unsw_email`, `unsw_rubric`, `unsw_zid` or `nonunsw`
- Anyone paying for the society: `/claims bank_details`

## 3. Plan an event
- Rooms: `/requests find_rooms` → `/requests room_booking`
- Banner/blurb: `/requests content` · Printing: `/requests print`
- `/rubric publish_event` → `/society prepare_event`

## 4. Run it
`/attendance run_event` (or `/attendance run_agm`) posts the sign-in form + QR code.

## 5. Money
- Receipt: `/transactions add_expense`, or right-click the message → **Apps → Add expense from receipt**
- Get paid back: `/claims submit` → exec runs `/claims pay`
- Ticket sales: `/transactions sync_rubric_tickets`
- Who owes who: `/transactions list_owing` → `/transactions settle_owing`

## 6. Wrap up
- `/society commit_event` copies the event to the ledger
- `/requests content_grant` records the Arc grant
- `/ahegs meeting` logs committee meetings (AHEGS = graduation statement hours, sent to Arc)

## 7. Ongoing
- `/exec queue` pending requests · `/exec audit` who did what
- `/transactions set_budget` / `budget` · `/transactions report`
- Arc exports: `/transactions export_audit`, `/ahegs export`
