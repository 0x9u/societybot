from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from google.auth.exceptions import RefreshError
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload, MediaIoBaseDownload

import asyncio

from io import BytesIO

import pandas as pd

SCOPES = [
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/forms.body",
    "https://www.googleapis.com/auth/forms.responses.readonly",
]

def __get_creds() -> Credentials:
    creds = Credentials.from_authorized_user_file("token.json", SCOPES)
    if creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            with open("token.json", "w") as f:
                f.write(creds.to_json())
        except RefreshError as e:
            raise RuntimeError(
                "Token has expired, run `python token_generator.py` to get a new token."
            ) from e
    return creds

creds = __get_creds()

drive  = build("drive", "v3", credentials=creds, cache_discovery=False)
forms  = build("forms", "v1", credentials=creds, cache_discovery=False)

def __ensure_folder(name : str, parent_id : str | None = None) -> str | None:
    safe = name.replace("\\", "\\\\").replace("'", "\\'")
    q = ("mimeType='application/vnd.google-apps.folder' "
         f"and name='{safe}' and trashed=false")
    if parent_id is not None:
        q += f" and '{parent_id}' in parents"
    
    resp = drive.files().list(
        q=q,
        spaces="drive",
        fields="files(id, name)",
        includeItemsFromAllDrives=True,
        supportsAllDrives=True,
        pageSize=10,
    ).execute()
    
    if "files" not in resp or len(resp["files"]) == 0:
        resp = drive.files().create(
            body={
                "name" : name,
                "mimeType": "application/vnd.google-apps.folder",
                "parents" : [parent_id] if parent_id is not None else []
            },
            fields="id"
        ).execute()
        
        return resp["id"]
    
    if len(resp["files"]) > 1:
        raise RuntimeError("Received more than 1 file for filename -> ambiguous")
    
    return resp["files"][0]["id"]

# NOTE: use Pyrefly, pyright linter doesn't pickup on nested types
def __create_default_google_form(event_name : str, default_form_id : str, editor_emails: list[str]) -> str:
    
    # in parent directory
    folder_id = __ensure_folder("forms")
        
    file_name = f"{event_name.lower().replace(' ', '-')}-attendance-form"
    resp = drive.files().copy(
        fileId=default_form_id,
        body={
            "name" : file_name,
            "parents" : [folder_id]
        },
        fields="id"
    ).execute()
    
    form_id = resp["id"]
    
    resp = forms.forms().batchUpdate(
        formId=form_id,
        body={"requests": [{
            "updateFormInfo": {
                "info": {"title": f"{event_name} Attendance Form"},
                "updateMask": "title",
            }
        }]},
    ).execute()
    
    for editor_email in editor_emails:
        drive.permissions().create(
            fileId=form_id,
            body={
                "type": "user",
                "role": "writer",
                "emailAddress": editor_email,
            },
            sendNotificationEmail=True,
            fields="id",
        ).execute()
    
    forms.forms().setPublishSettings(
        formId=form_id,
        body={
            "publishSettings": {
                "publishState": {
                    "isPublished": True,
                    "isAcceptingResponses": True,
                }
            }
        },
    ).execute()
            
    return form_id

async def create_default_google_form(event_name : str, default_form_id : str, editor_emails: list[str]) -> str:
    """
    Creates a new google form using default form id,
    automatically renames form to: event_name + "Attedance Form".
    
    Preconditions:
     - default_form_id is a valid google form stored in service account google drive.
     
    Returns:
     - str : Form id
    """
    return await asyncio.to_thread(__create_default_google_form, event_name, default_form_id, editor_emails)

def __retrieve_form_responses(form_id : str) -> BytesIO:
    # read responses from the form's built-in store
    resp = forms.forms().get(formId=form_id).execute()
    question_titles = {
        item["questionItem"]["question"]["questionId"]: item.get("title", "Untitled")
        for item in resp.get("items", [])
        if "questionItem" in item
    }
    
    responses : list[dict] = []
    page_token = None
    # paginate responses
    while True:
        resp = forms.forms().responses().list(
            formId=form_id, pageToken=page_token
        ).execute()
        responses.extend(resp.get("responses", []))
        page_token = resp.get("nextPageToken")
        if not page_token:
            break
    records = []
    for row in responses:
        record = {"timestamp": row["createTime"]}
        for qid, answer in row.get("answers", {}).items():
            values = [
                a["value"]
                for a in answer.get("textAnswers", {}).get("answers", [])
            ]
            record[question_titles.get(qid, qid)] = (
                values[0] if len(values) == 1 else ", ".join(values)
            )
        records.append(record)
    
    df = pd.DataFrame(records)
    buffer = BytesIO()
    df.to_excel(buffer, index=False)
    buffer.seek(0)
    
    return buffer

async def retrieve_form_responses(form_id : str) -> BytesIO:
    return await asyncio.to_thread(__retrieve_form_responses, form_id)

def __copy_shared_file_to_drive(file_id: str, base_folder: str="default") -> str:
    
    folder_id = __ensure_folder(base_folder)
    
    resp = drive.files().copy(
        fileId=file_id,
        body={
            "parents" : [folder_id]
        },
        fields="id",
        supportsAllDrives=True
    ).execute()
    
    return resp["id"]

async def copy_shared_file_to_drive(file_id: str, base_folder: str="default") -> str:
    """
    Copies shared file to forms and returns file id.
    
    Preconditions:
     - file_id provided is a form already shared with service account.
    
    Returns:
     - str : Form Id of copied file.
    """
    return await asyncio.to_thread(__copy_shared_file_to_drive, file_id, base_folder)

def __upload_file_to_drive(buffer: BytesIO, file_name: str, mimetype: str, base_folder: str="default") -> str:
    folder_id = __ensure_folder(base_folder)
    
    media = MediaIoBaseUpload(buffer, mimetype, resumable=True, chunksize=1048576)
    
    resp = drive.files().create(
        body={
            "name" : file_name,
            "parents" : [folder_id]
        },
        media_body=media,
        fields="id",
        supportsAllDrives=True
    ).execute()
    
    return resp["id"]

async def upload_file_to_drive(buffer: BytesIO, file_name: str, mimetype: str, base_folder: str ="default") -> str:
    return await asyncio.to_thread(__upload_file_to_drive, buffer, file_name, mimetype, base_folder)

def __download_file_from_drive(file_id: str) -> tuple[BytesIO, str]:
    
    metadata = drive.files().get(fileId=file_id, fields="name").execute()
    file_name = metadata["name"]
    
    request = drive.files().get_media(fileId=file_id)
    buffer = BytesIO()
    downloader = MediaIoBaseDownload(buffer, request)
    
    done = False
    while done is False:
        _, done = downloader.next_chunk()
    
    buffer.seek(0)
    return buffer, file_name

async def download_file_from_drive(file_id: str) -> tuple[BytesIO, str]:
    """
    NOT THREAD SAFE, DO NOT RUN IN PARALLEL, we only have this asynchronous
    so it wont be blocking
    """
    return await asyncio.to_thread(__download_file_from_drive, file_id)

def __get_google_drive_email() -> str:
    about = drive.about().get(fields="user(emailAddress)").execute()
    return about["user"]["emailAddress"]

async def get_google_drive_email() -> str:
    return await asyncio.to_thread(__get_google_drive_email)

def __delete_file_from_drive(file_id: str) -> None:
    drive.files().delete(fileId=file_id).execute()

async def delete_file_from_drive(file_id: str) -> None:
    await asyncio.to_thread(__delete_file_from_drive, file_id)

def __generate_form_link(form_id: str) -> str:
    form = forms.forms().get(formId=form_id).execute()
    return form["responderUri"]

async def generate_form_link(form_id: str) -> str:
    return await asyncio.to_thread(__generate_form_link, form_id)
