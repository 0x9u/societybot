# Usage

`/tutorial` shows this in Discord. `/help` lists every command.

## 1. Set up (execs, once)
| Do | Command |
|---|---|
| Give exec roles access | `/permissions add` |
| Link Rubric | `/rubric setup` (see below) |
| Turn on verification | `/verify setup` |
| Pick request/notification channels | `/exec set_channels` |
| Your contact details for Arc grant forms (each exec who submits them) | `/exec set_details` |
| Sign-in Google Form | `/attendance form set_default` |

**Rubric session ID and society ID:** log into Rubric → Inspect → **Network** → click any request to `api.hellorubric.com` → **Payload** → copy `sessionid` and `societyID`.

## 2. Members
- Verify: `/verify unsw_email`, `unsw_rubric`, `unsw_zid` or `nonunsw`
- Anyone paying for the society: `/member set_bank`

## 3. Plan an event
- Rooms: `/requests room find` → `/requests room submit` → exec `/requests room accept` (fills in Arc's booking form)
- Banner/blurb: `/requests content submit` · Printing: `/requests print submit` → exec `/requests print action` with `approve` (fills in Arc's printing form)
- `/event publish` → `/event prepare`

## 4. Run it
`/event run` (add `agm` for your AGM) posts the sign-in form + QR code.
- `/event finish` closes the form afterwards (`run` reopens it)
- `/event upload_activity_photo` saves the event's activity photo to Google Drive (uploading again replaces it, `/event cull` deletes it)
- `/event upload_marketing_photo` saves the event's poster/post for the activity grant (uploading again replaces it)

## 5. Money
- Receipt: `/transactions add_expense`, or right-click the message → **Apps → Add expense from receipt**
- Get paid back: `/transactions add_expense` with `claim` (needs the `CLAIMS` permission; non-execs wait for `/claims accept`) → `/claims pay`. The name comes from `/member set_bank`
- Ticket sales: `/transactions sync_rubric_tickets`
- Who owes who: `/transactions owing list` → `/transactions owing settle`
- Bought equipment, merch, a publication, a subscription or training? `/grant asset` sends Arc's asset grant for that expense (once; `/grant list_asset` to track, `/grant withdraw_asset` until Arc approves it)

## 6. Wrap up
- `/event commit` copies the event to the ledger; add `grant_category` to submit the Arc activity grant (uses the first `/event upload_activity_photo` photo and the `/event upload_marketing_photo` image)
- `/event status <event>` shows that event's stage and checklist (running, committed, waiting on grant...)
- `/ahegs meeting` logs committee meetings (AHEGS = graduation statement hours, sent to Arc)

## 7. Ongoing
- `/exec queue` pending requests · `/exec audit` who did what
- `/transactions budget set` / `/transactions budget view` · `/transactions budget report`
- Arc exports: `/transactions export_ie_spreadsheet` (add `receipts` for the zip), `/ahegs export`
