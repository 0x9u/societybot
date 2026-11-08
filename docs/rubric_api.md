# Rubric API reference (reverse engineered)

Rubric has no public API docs. This was built by reading the JavaScript the Rubric society portal
(portal.hellorubric.com) serves to everyone, logged out, on 9 Nov 2026. Response shapes still need
checking against a real account. ✅ = already used by the bot.

## How a call works

Every call is the same `makeCall(endpoint, details)` helper in Rubric's `custom_merged.js`:

- `POST https://api.hellorubric.com/` as a form (`application/x-www-form-urlencoded`) with two fields:
  - `endpoint`: the call name, e.g. `getSocietyPortalSettlementList`. A few calls use a full URL
    on `https://appserver.getqpay.com:9090/...` instead (marked AppServer below).
  - `details`: a JSON string of the parameters.
- `details` always gets, from the browser's storage: `sessionid`, `societyID` (the club being managed),
  `currentUrl`, `device: "web_portal"`, `version: 4`, `timestamp` (ms), and `unionSessionID`,
  `isUnion`, `email` when set. `null` values are dropped.
- Responses are JSON with `success: true/false`, errors in `error` or `usererror`. A missing `success`
  is treated as a network failure.
- The society portal project (maahir-ahmed/portal) also saves `rotating_session_ID` from responses as the
  new session, so long running sessions don't go stale. The bot doesn't do this yet.

## Read calls (47)

| Endpoint | Parameters (besides sessionid) | Host | Seen on |
|---|---|---|---|
| `doesEventURLexist` | `eventID`, `url` | api.hellorubric.com | eventwizard, membership_types, memberships_home |
| `getAllSocietiesForTeamMember` | - | api.hellorubric.com | js_3.js |
| `getAvailableResources` | `uuid` | api.hellorubric.com | team_management |
| `getCampaignDetails` | `unionSessionID` | api.hellorubric.com | communicate |
| `getCardSensitiveDetails` | `issociety`, `sid` | api.hellorubric.com | club_card_details |
| `getChat` | `chatid`, `flowUid` | api.hellorubric.com | websitebuilder |
| `getClubCardDetails` | `email_card`, `fullname`, `issociety`, `mobile`, `primary_user`, `sid` | api.hellorubric.com | club_card_details, index |
| `getCollaborationEventDetails` | `token` | api.hellorubric.com | ticketing_home |
| `getCommunicateCategoryFilters` | - | api.hellorubric.com | create_email |
| `getElectionDetailedResults` | `electionId`, `email`, `id`, `questionId`, `resultId` | api.hellorubric.com | https___admin_hellorubric_com_elections_shared_functions.js |
| `getElections` | - | api.hellorubric.com | https___admin_hellorubric_com_elections_js_bpc_true_.js |
| `getEmailCampaign` | `notificationId` | api.hellorubric.com | create_email |
| `getEmailCampaignWidgets` | `electionUnionScope` | api.hellorubric.com | create_email |
| `getEmailTemplates` | `legacy` | api.hellorubric.com | create_email |
| `getEventMerchBundles` | `societyid` | api.hellorubric.com | eventwizard |
| `getFeaturebaseJwt` | - | api.hellorubric.com | js_3.js |
| `getForm` | `formId`, `grouped_form_id`, `submissionUserId`, `voterId` | api.hellorubric.com | submit_form |
| `getFormSubmission` | `uuid` | api.hellorubric.com | submit_form |
| `getHomepageLight` | - | api.hellorubric.com | js_3.js |
| `getMembershipMerchBundles` | `discordServerId`, `membershipTypeIds`, `societyid` | api.hellorubric.com | membership_types |
| `getMerchWizardItem` | `merchandiseItemId` | api.hellorubric.com | merch_wizard |
| `getNewsArticles` | - | api.hellorubric.com | websitebuilder |
| `getNotificationPreferences` | - | api.hellorubric.com | settings |
| `getRatingsAndReviews` | `category`, `desiredLevel`, `itemId`, `limit`, `offset`, `reviewsRequired`, `societyId`, `sortDirection`, `sortType` | api.hellorubric.com | js_12.js |
| `getRecipientCount` | - | api.hellorubric.com | create_email |
| `getRecipientList` | - | api.hellorubric.com | create_email |
| `getRecipientTagCount` | - | api.hellorubric.com | create_email |
| `getSMSDetails` | `content`, `recipient`, `type`, `unionSessionID` | api.hellorubric.com | sendsms |
| `getSocietyEventCreatePage` ✅ | `editSeries`, `eventid`, `series_id` | api.hellorubric.com | eventwizard |
| `getSocietyFeeTier` | `eventid` | api.hellorubric.com | merch_wizard, ticketing_home |
| `getSocietyForms` | `uuid` | api.hellorubric.com | forms.js |
| `getSocietyLandingPage` | `banner_image_url`, `domain`, `eid`, `eventtime`, `memid`, `merchid`, `merid`, `mid`, `societyid`, `subtitle`, `url` | api.hellorubric.com | websitebuilder |
| `getSocietyPortalHomePage` | - | api.hellorubric.com | index |
| `getSocietyPortalSettlementList` ✅ | - | api.hellorubric.com | funding, settlements |
| `getSocietyPortalTicketingHomePage` ✅ | - | api.hellorubric.com | ticketing_home |
| `getSocietyRolePermissions` | `memberID`, `roleID` | api.hellorubric.com | team_management |
| `getSocietyRoles` | `complete`, `memberID`, `roleID` | api.hellorubric.com | team_management |
| `getSocietySettingDetails` | `societyid`, `uuid`, `webapp` | api.hellorubric.com | settings, team_management |
| `getSocietyTeamMemberPermissions` | - | api.hellorubric.com | index |
| `getSocietyTeamMembers` | `complete`, `sid`, `uuid` | api.hellorubric.com | club_card_details, team_management |
| `getSpecificCampaignDetail` | `notification_id`, `unionSessionID` | api.hellorubric.com | sendsms |
| `getUnionEmail` | `actionid` | api.hellorubric.com | js_3.js |
| `getUnionWhitelabel` | `domain` | api.hellorubric.com | js_3.js |
| `getUniversities` | `webapp` | api.hellorubric.com | settings |
| `getMembershipsOverview` ✅ | `url` | AppServer (`https://appserver.getqpay.com:9090/AppServerFive/`) | memberships_home |
| `getMembershipPass` | - | AppServer (`https://appserver.getqpay.com:9090/AppServerSwapnil/`) | edit_membership_pass |
| `verifyUnifiedCart` | `cartItems`, `membershipQuestionResponses` | api.hellorubric.com | js_3.js |

## Write calls (51)

These change things on the account. Don't call them while exploring.

| Endpoint | Parameters (besides sessionid) | Host | Seen on |
|---|---|---|---|
| `acceptCollaborationToken` | `token` | api.hellorubric.com | ticketing_home |
| `addSocietyLandingPageCard` | `banner_image_url`, `description`, `discordurl`, `eventtime`, `existingid`, `facebookurl`, `instagramurl`, `linkedinurl`, `socemail`, `subtitle`, `text`, `tiktokurl`, `title`, `type`, `url` | api.hellorubric.com | websitebuilder |
| `addUserToClubCard` | `email_card`, `fullname`, `mobile`, `primary_user`, `sid` | api.hellorubric.com | club_card_details |
| `approveUnionAccess` | - | api.hellorubric.com | index |
| `archiveCommunication` | `notification_id` | api.hellorubric.com | communicate |
| `archiveElection` | `id` | api.hellorubric.com | https___admin_hellorubric_com_elections_shared_functions.js |
| `archiveEmailTemplate` | - | api.hellorubric.com | create_email |
| `archiveEvent` ✅ | `eventid` | api.hellorubric.com | ticketing_home |
| `archiveGroupedForm` | `grouped_form_id` | api.hellorubric.com | js_3.js |
| `archiveMembershipBundle` | `bundleid`, `hide`, `societyid` | api.hellorubric.com | membership_types |
| `archiveMembershipType` | `membershiptypeid` | api.hellorubric.com | membership_types |
| `archiveSubmission` | `uuid` | api.hellorubric.com | forms.js |
| `cancelTicketOrder` | `flowuid` | api.hellorubric.com | js_3.js |
| `changeMembershipURL` | `url` | api.hellorubric.com | membership_types |
| `connectDiscordServerToMemberships` | `discordServerId`, `membershipTypeIds` | api.hellorubric.com | membership_types |
| `createMerchWizardItem` | `merchandiseItemId` | api.hellorubric.com | merch_wizard |
| `createSocietyRole` | `name`, `permissions`, `roleID` | api.hellorubric.com | team_management |
| `deleteSocietyMember` | `memberID` | api.hellorubric.com | team_management |
| `deleteSocietyRole` | `memberID`, `roleID` | api.hellorubric.com | team_management |
| `editClubCardBalance` | `newbalance`, `sid` | api.hellorubric.com | club_card_details |
| `editMembershipPass` | `backgroundcolor`, `content`, `custom_field_1`, `custom_field_2`, `heroImageURLApple`, `heroImageURLGoogle`, `logoImageURL`, `membership_pass_id`, `recipient`, `supporturl`, `textcolor` | api.hellorubric.com | edit_membership_pass |
| `editMerchWizardItem` | `merchandiseItemId` | api.hellorubric.com | merch_wizard |
| `editSocietyDetails` | `accountname`, `accountnumber`, `accountnumber_preview`, `bsb`, `bsb_preview`, `directsoclogourl`, `execid`, `execlogo`, `isUnion`, `settlement_frequency`, `societyID`, `society_banner_image` | api.hellorubric.com | settings, websitebuilder |
| `editSocietyMember` | `memberID`, `name`, `permissions`, `roleID` | api.hellorubric.com | team_management |
| `editSocietyRole` | `name`, `permissions`, `roleID` | api.hellorubric.com | team_management |
| `execApproveFormSubmission` | `uuid` | api.hellorubric.com | forms.js |
| `freezeClubCard` | `freeze`, `newpassword`, `sid` | api.hellorubric.com | club_card_details |
| `generateMemberInviteLink` | `emailAddress`, `memberID`, `name`, `roleID`, `studentID` | api.hellorubric.com | team_management |
| `hideMembershipBundle` | `bundleid`, `hide`, `societyid` | api.hellorubric.com | membership_types |
| `hideMembershipType` | `bundleid`, `hide`, `membershiptypeid`, `societyid` | api.hellorubric.com | membership_types |
| `editEvent` | `eventtype`, `metaFormResponseUUID`, `recurringEvent`, `series_id`, `unionsFormsGroupsId` | AppServer (`https://appserver.getqpay.com:9090/AppServerSwapnil/`) | eventwizard |
| `membershiptypes` | `url` | AppServer (`https://appserver.getqpay.com:9090/AppServerSwapnil/`) | membership_types |
| `submitEvent` ✅ | `action`, `bannerurl`, `bundledMerchItemIds`, `description`, `editSeries`, `eventEndDate`, `eventid`, `eventtype`, `lat`, `lng`, `metaFormResponseUUID`, `oldQuestionFormat`, `recurringEvent`, `series_id`, `tickets`, `ticketsStartDate`, `ticketsStopDate`, `timezone`, `unionsFormsGroupsId`, `uuid` | AppServer (`https://appserver.getqpay.com:9090/AppServerSwapnil/`) | eventwizard |
| `performUnionFormAction` | `actionedURL`, `actionid`, `actiontitle`, `addToStaffNotes`, `approvedAmount`, `clubname`, `email`, `formlink`, `notes`, `outcome`, `overideAffiliationDate`, `shortname`, `uploaded`, `userid`, `uuid` | api.hellorubric.com | js_3.js |
| `performUnionNotes` | `email`, `noteVisibleToClub`, `notes`, `uuid` | api.hellorubric.com | js_3.js |
| `recommendationAction` | `action`, `id`, `recommendation_id`, `type`, `url` | api.hellorubric.com | js_3.js |
| `resetSocietyBankDetail` | `code`, `directsoclogourl`, `isUnion`, `societyID` | api.hellorubric.com | settings |
| `sendSlackMessage` | `channel`, `message`, `title` | api.hellorubric.com | js_3.js |
| `setAnalytics` | `analyticsarray`, `dataid`, `email`, `useragent` | api.hellorubric.com | index, js_3.js |
| `setExperimentAnalytics` | `analyticsarray`, `dataid`, `email`, `useragent` | api.hellorubric.com | js_3.js |
| `signinAsSociety` | `societyid` | api.hellorubric.com | js_3.js |
| `submitCommunicateCategories` | `cmpid`, `content`, `passthrough`, `recipients`, `type`, `unionSessionID`, `validfrom`, `validto` | api.hellorubric.com | sendsms |
| `submitDraftCommunicateCategories` | `cmpid`, `content`, `notification_id`, `passthrough`, `recipients`, `type`, `unionSessionID`, `validfrom`, `validto` | api.hellorubric.com | sendsms |
| `submitTestCampaign` | `content`, `recipient`, `subject`, `type`, `unionSessionID` | api.hellorubric.com | create_email, edit_membership_pass, sendsms |
| `toggleElectionActive` | `electionId`, `formid` | api.hellorubric.com | js_3.js |
| `toggleElectionStatus` | `id` | api.hellorubric.com | https___admin_hellorubric_com_elections_shared_functions.js |
| `toggleFeaturedEvents` | `eventid`, `featured` | api.hellorubric.com | ticketing_home |
| `toggleUnionFormActive` | `formid` | api.hellorubric.com | js_3.js |
| `updateCard3DSPassword` | `issociety`, `newpassword`, `sid` | api.hellorubric.com | club_card_details |
| `updateNotificationPreferencesNew` | `notificationArray` | api.hellorubric.com | settings |
| `updateUnionEmail` | `actionid`, `htmlEmail`, `rehtmlEmail` | api.hellorubric.com | js_3.js |

## Used by the bot but not in the public pages

These only appear once logged in (the member list, ticket list and merch screens load after sign in):

- `getSocietyPortalMembershipList`
- `getRecurringEventsBySeriesId`
- `event/details (AppServerSwapnil)`
- `getSocietyPortalEventTicketList`
- `getSocietyPortalSettlementDetail`
- `getMerchListings`
- `getMerchOrders`
- `submitFormResponse`

## Submitting a form (`submitFormResponse`)

From `form_helper.js` (`fh_submitForm`) on `portal.hellorubric.com/submit_form?fid=<form id>`:

- `getForm` needs `currentUrl` (the page url), without it Rubric answers "Sorry something went wrong".
- `submitFormResponse` takes `form_id`, `generateduuid`, `draft`, `questions` (getForm's questions with
  `responses` filled in) and `societyid` (lowercase, next to `societyID`).
- Only send `onlycheck` to validate. The page leaves it out for a real submit, and with it present, even as
  `false`, Rubric validates, answers `success` and saves nothing. The bot checks `getFormSubmission` after
  submitting so a silent failure is reported.

### The sequence

Results below come from live requests on 8 Nov 2026. In the bot this is `submit_form` in `utils/society/rubric.py`.

1. `getForm` with `formId` and `currentUrl: https://portal.hellorubric.com/submit_form?fid=<form id>`. Returns `questions`.
2. If a question needs a file, upload it first (see below) and answer with the returned url.
3. Copy `questions` and add `responses` to the ones being answered. Send every question back, answered or not.
4. `submitFormResponse` with `currentUrl`, `form_id`, `generateduuid` (a new uuid4), `draft`, `societyid`, `questions`.
   The response's `uuid` identifies the submission. Fall back to `generateduuid` if it's missing.
5. `getFormSubmission` with `uuid` and `currentUrl: https://portal.hellorubric.com/submit_form?uuid=<uuid>`, to prove it saved.

On a validation failure the response has `success: false`, a `usererror`, and `questions` with an error on each bad one.

### Answer formats

Each question's `responses` is a list:

| `questionType` | `responses` |
|---|---|
| `multichoice`, `grant_type` | `[{"optionId": "<id as a string>", "value": "<option description>"}]` |
| Text, number, date, file url, and any other single value | `[{"optionId": <question.options[0].optionId>, "value": "<answer>"}]` (these have one blank option) |
| `multicheck` | One `{optionId, value}` per ticked option. Only tried with `draft: true` |
| Table | One entry per cell: `{"optionId": "<column id>", "value": "...", "rowId": 0}`, `rowId` counting rows from 0 |
| Event picker | `{"optionId": "<event id>", "value": "<name>: <start> - <end>"}`. Never reached a successful submit |

- `multiselect` and `statement` questions haven't been answered through the API. `statement` is display text.
- Don't answer a hidden question. A question with `conditionalLogicDependencies` only shows when one of its
  `[parentQuestionId, parentOptionId]` pairs was picked (`conditionalLogicOperator: any`). The portal deletes
  responses to hidden questions before submitting.
- A draft passing doesn't prove the real submit will: the portal passes `isDraft` to its own validation, and how
  strict the server is on drafts hasn't been checked.
- File questions check the extension. Activity grant's attendance list takes `.xls`, `.xlsx` or `.csv`, and its
  income and expenditure breakdown takes `.pdf` or `.xlsx`. Its attendance fees answer has a minimum length ("No" is too short).

### Uploading files

`POST https://uploadfile.hellorubric.com` as multipart with a `file` field and no session. Returns `success` and `fileurl`.
There's no delete call, so an uploaded file stays on Rubric's host.

### Withdrawing and deleting

`archiveSubmission` with `uuid`. **It answers `success: true` even when it did nothing.**

Check `allowRescindSubmission` on the submission from `getSocietyForms` first, and re-read `getSocietyForms` to confirm:

| Submission | Result |
|---|---|
| Draft, event form 5169 | Removed |
| Submitted, print form 5381 | Removed |
| Submitted, room form 5912 | Removed |
| Submitted, asset grant 5419 (`grant_application`, `allowRescindSubmission: false`) | **Unchanged**. Only Arc can remove it |

`getSocietyForms` lists each submission with `forms_id`, `created`, `allowRescindSubmission`, `id`, `title`, `type`,
`updated`, `uuid` and `status` (`submitted`, `approved`, `rejected`, `draft`).

### Testing against the live API

Submitted forms go to real Arc staff, and grants can't be taken back.

- Use `onlycheck` to test a form's answers: it validates and saves nothing.
- Test real saves only with `draft: true`, or on a form where `allowRescindSubmission` has been seen as true.
- Never test a real submit on a grant form.

### UNSW Arc forms

Question and option ids are hard-coded in the bot and will break if Arc edits a form.

| Form | ID | Answers built by |
|---|---|---|
| Event metadata | 5169 | `arc_event_answers` |
| Print request | 5381 | `arc_print_answers` |
| Room booking | 5912 | `arc_room_answers` |
| Activity grant | 5418 | `activity_grant_answers` |
| Asset grant | 5419 | `asset_grant_answers` |

### Creating an event (two requests)

`getSocietyEventCreatePage` returns `eventMetaDataFormID` when the society's union requires an event form. The portal
then does this, and so does `submit_event`:

1. Submit that form as above, with the same `draft` value as the event. Keep the returned `uuid`.
2. Call `https://appserver.getqpay.com:9090/AppServerSwapnil/submitEvent` (still through `api.hellorubric.com`) with
   `metaFormResponseUUID` set to that uuid.

Fields that worked for a ticketless draft:

| Field | Value |
|---|---|
| `eventName`, `eventAddress` | Text |
| `eventURL` | Unique slug |
| `description` | **Base64** of the HTML |
| `eventStartDate`, `eventEndDate` | `YYYY-MM-DD HH:MM:00` |
| `timezone` | e.g. `Australia/Sydney` |
| `isPrivate`, `isTicketless` | `1` or `0` |
| `draft`, `prevent_multiple_orders`, `oldQuestionFormat` | Booleans |
| `tickets`, `bundledMerchItemIds` | `[]` |
| `action` | `create` |
| `uuid` | A new uuid4 |
| `eventtype` | e.g. `Other` (the wizard's list; the live test used a different value) |
| `maxTicketsPerOrder`, `feeType` | `"10"`, `"ontop"` |
| `eventAddressExtra`, `facebookURL`, `recurringTicketsStartAmount`, `totalTickets`, `numGroups`, `ticketsPerGroup` | `""` |

- Without the full set Rubric answers only "Sorry something went wrong". Which field it needs wasn't isolated.
- The new id comes back as `communicateeventid` (also `eventid`), with no event URL.
- `archiveEvent` with a numeric `eventid` removes it.
- Publishing with `draft: false` hasn't been tested.

