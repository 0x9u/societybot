# Plan
- Centralised google account for creating form/spreadsheets (own google drive folder)
- Global ledger (annual ledger) has link stored in database shared with centralised account
- Command to display rubric events (DONE)

- Command to prepare rubric event
    - Creates discord event

- Command to run rubric event
    - Creates google form
    - Creates google spreadsheet
    - Generates QR code for form

- Command to regenerate QR code for event form

- Command to submit activity form
    - Adds entry to global ledger
    - Reads receipts, and translates to google spreadsheet
    - Displays final result, allows user to edit if needed (HOW)
    - Submits form

- Command to set default form
    - Uses shared id and copies form into google drive

- Command to change rubric event form to shared google form

- Command to clean up rubric event
    - Removes discord event (if exists)
    - Removes google form (if exists)
    - Removes google spreadsheet (if exists)    
