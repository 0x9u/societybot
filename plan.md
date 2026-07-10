# Plan
- Centralised google account for creating form/spreadsheets (own google drive folder)
- Global ledger (annual ledger) has link stored in database shared with centralised account
- Command to display rubric events (DONE)

- Command to prepare rubric event (LOW, maybe dont bother)
    - Creates discord event

- Command to run rubric event
    - Creates google form
    - Generates QR code for form

- Command to regenerate QR code for event form

- Command to submit activity form
    - Adds entry to global ledger
    - Reads receipts, and translates to spreadsheet
    - Displays final result, allows user to edit if needed (HOW)
    - Submits form

- Command to set default form ( DONE )
    - Uses shared id and copies form into google drive

- Command to change rubric event form to shared google form

- Command to clean up rubric event
    - Removes discord event (if exists)
    - Removes google form (if exists)

- accounting
    - way to commit event transactions to global ledger
        - once done, any transactions associated with event is moved to global ledger \
            and can no longer be accessed
    - rebase (rewrite history) in global ledger

- combine server based settings to single database (misc or guild)
    - support welcome messages

- providers
    - instead of coupling rubric api with society interface, decouple and move
        all api calls into a class that is ABC derived.

test:
add/remove/list editors - works
cull event - works
portfolios - works
archive (cull transactions) - works
commit event - works now

retest verification modals - works
