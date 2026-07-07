from .rubric import RubricForm, RubricFormBuilder

# QUESTION IDS

Q_FULL_NAME = "44598"
Q_EMAIL = "44599"
Q_GRANT_DESCRIPTION = "47101"
Q_SELECT_EVENT = "44601"
Q_GRANT_CATEGORY = "47099"
Q_JOINT_ACTIVITY = "44609"
Q_JOINT_DETAILS = "44610"
Q_ARC_MEMBERS_ATTENDED = "44639"
Q_TOTAL_ATTENDED = "44640"
Q_ATTENDANCE_LIST = "44641"
Q_ACTIVITY_PHOTO = "44642"
Q_ATTENDANCE_FEES = "44643"
Q_EXPENDITURE_BRACKET = "44645"
Q_TOTAL_EXPENDITURE = "44647"
Q_GST_INCLUDED = "44648"
Q_ALCOHOL_EXPENSES = "44649"
Q_OVERSEAS_PURCHASES = "44650"
Q_GROSS_INCOME = "44653"
Q_INCOME_EXPENDITURE_FILE = "44655"
Q_RECEIPTS_TABLE = "44656"
Q_EVENT_MARKETING = "44657"
Q_ADDITIONAL_NOTES = "44660"
Q_TERMS = "44661"
 
# OPTION IDS

OPT_FULL_NAME = 31743
OPT_EMAIL = 31744
OPT_GRANT_DESCRIPTION = 36015
OPT_JOINT_DETAILS = 31773
OPT_ARC_MEMBERS_ATTENDED = 31810
OPT_TOTAL_ATTENDED = 31811
OPT_ATTENDANCE_LIST = 31812
OPT_ACTIVITY_PHOTO = 31813
OPT_ATTENDANCE_FEES = 31814
OPT_TOTAL_EXPENDITURE = 31820
OPT_GST_INCLUDED = 31821
OPT_ALCOHOL_EXPENSES = 31822
OPT_INCOME_EXPENDITURE_FILE = 31831
OPT_RECEIPT_VALUE = "31832"
OPT_RECEIPT_FILE = "31833"
OPT_EVENT_MARKETING = 31834
OPT_ADDITIONAL_NOTES = 31839
OPT_TERMS = "31840"
 
# multichoice options
OPT_JOINT_YES = "31771"
OPT_JOINT_NO = "31772"
 
OPT_EXPENDITURE = {
    "No": "31816",
    "$1-200": "31817",
    "$200+": "31818",
}
 
OPT_OVERSEAS_YES = "31823"
OPT_OVERSEAS_NO = "31824"
 
OPT_GROSS_INCOME_YES = "31828"
OPT_GROSS_INCOME_NO = "31829"

OPT_CATEGORY = {
    "Meeting": "36029",
    "Networking": "36030",
    "Online": "36031",
    "Outdoors": "36032",
    "Performance": "36033",
    "Presentation/Lecture": "36034",
    "Religious": "36035",
    "Social Event": "36036",
    "Sport": "36037",
    "Training": "36038",
    "Other": "36039",
}

TERMS_TEXT = (
    "Arc+has+the+right+to+use+images+of+your+Club,+including+photos,"
    "+in+our+marketing+and+publications."
)

def encode(value: str) -> str:
    # rubric just replaces spaces with +
    return str(value).replace(" ", "+")


def build_grant_response(
    *,
    full_name: str,
    email: str,
    grant_description: str,
    event_id: int,
    event_name: str,
    grant_category: str,
    joint_activity: bool,
    joint_details: str,
    arc_members_attended: int,
    total_attended: int,
    attendance_list_url: str,
    activity_photo_url: str,
    attendance_fees: str,
    # key of OPT_EXPENDITURE: "No", "$1-200", "$200+"
    expenditure_bracket: str,
    total_expenditure: float | None = None,
    gst_included: float | None = None,
    alcohol_expenses: float | None = None,
    overseas_purchases: bool | None = None,
    gross_income: bool | None = None,
    income_expenditure_url: str | None = None,
    # [(receipt_value, file_url), ...] one per row
    receipts: list[tuple[str, str]] | None = None, 
    marketing_url: str | None = None,
    additional_notes: str = ""
) -> RubricForm:

    b = (
        RubricFormBuilder()
        .question(Q_FULL_NAME).response(OPT_FULL_NAME, encode(full_name))
        .question(Q_EMAIL).response(OPT_EMAIL, encode(email))
        .question(Q_GRANT_DESCRIPTION).response(OPT_GRANT_DESCRIPTION, encode(grant_description))
        .question(Q_SELECT_EVENT).response(str(event_id), encode(event_name))
        .question(Q_GRANT_CATEGORY).response(OPT_CATEGORY[grant_category], encode(grant_category))
        .question(Q_JOINT_ACTIVITY).response(
            OPT_JOINT_YES if joint_activity else OPT_JOINT_NO,
            "Yes" if joint_activity else "No",
        )
    )
 
    if joint_activity:
        b.question(Q_JOINT_DETAILS).response(OPT_JOINT_DETAILS, encode(joint_details))
 
    b = (
        b.question(Q_ARC_MEMBERS_ATTENDED).response(OPT_ARC_MEMBERS_ATTENDED, str(arc_members_attended))
        .question(Q_TOTAL_ATTENDED).response(OPT_TOTAL_ATTENDED, str(total_attended))
        .question(Q_ATTENDANCE_LIST).response(OPT_ATTENDANCE_LIST, attendance_list_url)
        .question(Q_ACTIVITY_PHOTO).response(OPT_ACTIVITY_PHOTO, activity_photo_url)
        .question(Q_ATTENDANCE_FEES).response(OPT_ATTENDANCE_FEES, encode(attendance_fees))
        .question(Q_EXPENDITURE_BRACKET).response(
            OPT_EXPENDITURE[expenditure_bracket], encode(expenditure_bracket)
        )
    )
    
    # expenditure doesnt have to be answered if No
    if expenditure_bracket != "No":
        b.question(Q_TOTAL_EXPENDITURE).response(OPT_TOTAL_EXPENDITURE, str(total_expenditure))
        b.question(Q_GST_INCLUDED).response(OPT_GST_INCLUDED, str(gst_included))
        b.question(Q_ALCOHOL_EXPENSES).response(OPT_ALCOHOL_EXPENSES, str(alcohol_expenses))
        b.question(Q_OVERSEAS_PURCHASES).response(
            OPT_OVERSEAS_YES if overseas_purchases else OPT_OVERSEAS_NO,
            "Yes" if overseas_purchases else "No",
        )
        b.question(Q_GROSS_INCOME).response(
            OPT_GROSS_INCOME_YES if gross_income else OPT_GROSS_INCOME_NO,
            "Yes" if gross_income else "No",
        )
        b.question(Q_INCOME_EXPENDITURE_FILE).response(OPT_INCOME_EXPENDITURE_FILE, income_expenditure_url)
 
        b.question(Q_RECEIPTS_TABLE)
        for row_id, (receipt_value, file_url) in enumerate(receipts or []):
            b.response(OPT_RECEIPT_VALUE, encode(receipt_value), row_id=row_id)
            b.response(OPT_RECEIPT_FILE, file_url, row_id=row_id)
 
        b.question(Q_EVENT_MARKETING).response(OPT_EVENT_MARKETING, marketing_url)
 
    if additional_notes:
        b.question(Q_ADDITIONAL_NOTES).response(OPT_ADDITIONAL_NOTES, encode(additional_notes))
    
    # we always accept terms
    b.question(Q_TERMS).response(OPT_TERMS, TERMS_TEXT)
 
    return b.build()
