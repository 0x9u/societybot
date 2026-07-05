from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload

import asyncio

from typing import Optional, List
#from googleapiclient._apis.forms.v1 import Form, FormsResource

from io import BytesIO

import pandas as pd

SCOPES = [
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/forms.body",
    "https://www.googleapis.com/auth/forms.responses.readonly",
]

creds = service_account.Credentials.from_service_account_file(
    "service-account.json", scopes=SCOPES
)

drive  = build("drive",  "v3", credentials=creds)
sheets = build("sheets", "v4", credentials=creds)
forms  = build("forms",  "v1", credentials=creds)

def __ensure_folder(name : str, parent_id : Optional[str] = None) -> Optional[str]:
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
    
    if "files" not in resp:
        resp = drive.files().create(
            body={
                "name" : name,
                "mimeType": "application/vnd.google-apps.folder",
                "parents" : [parent_id] if parent_id is not None else []
            },
            fields="files(id)"
        ).execute()
        
        return resp["id"]
    
    if len(resp["files"]) > 1:
        raise RuntimeError("Received more than 1 file for filename -> ambiguous")
    
    return resp["files"][0]["id"]

# NOTE: use Pyrefly, pyright linter doesn't pickup on nested types
def __create_default_google_form(event_name : str, default_form_id : str, editor_emails: List[str]) -> str:
    
    # in parent directory
    folder_id = __ensure_folder("forms")
        
    file_name = f"{event_name.lower().replace(' ', '-')}-attendance-form"
    resp = drive.files().copy(
        fileId=default_form_id,
        body={
            "name" : file_name,
            "parents" : [folder_id]
        },
        fields="files(id)"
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

async def create_default_google_form(event_name : str, default_form_id : str, editor_emails: List[str]) -> str:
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
    resp = forms.forms().responses().list(formId=form_id).execute()
    responses = resp["responses"] # TODO: read docs to see if nullable
    
    sheet_data : dict[str, List[str | int | bool]] = {}
    
    for row in responses:
        sheet_data.setdefault("timestamp", []).append(row["createTime"]) # assuming ISO format
        
        for k, v in row["answers"].items():
            sheet_data.setdefault(k, []).append(v)
    
    df = pd.DataFrame(sheet_data)
    buf = BytesIO()
    df.to_excel(buf, index=False)
    
    return buf

async def retrieve_form_responses(form_id : str) -> BytesIO:
    return await asyncio.to_thread(__retrieve_form_responses, form_id)

def __copy_shared_file_to_drive(file_id: str, base_folder: str="default") -> str:
    
    folder_id = __ensure_folder(base_folder)
    
    resp = drive.files().copy(
        fileId=file_id,
        body={
            "parents" : [folder_id]
        },
        fields="files(id)",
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
    
    media = MediaIoBaseUpload(buffer, mimetype, resumable=True)
    
    resp = drive.files().create(
        body={
            "name" : file_name,
            "parents" : [folder_id]
        },
        media_body=media,
        fields="files(id)",
        supportsAllDrives=True
    ).execute()
    
    return resp["id"]

async def upload_file_to_drive(buffer: BytesIO, file_name: str, mimetype: str, base_folder: str="default") -> str:
    return await asyncio.to_thread(__upload_file_to_drive, buffer, file_name, mimetype, base_folder)

def __delete_file_from_drive(form_id: str) -> None:
    drive.files().delete(fileId=form_id)

async def delete_file_from_drive(form_id: str) -> None:
    await asyncio.to_thread(__delete_file_from_drive, form_id)

def generate_form_link(form_id: str) -> str:
    return f"https://docs.google.com/forms/d/e/{form_id}/viewform"
