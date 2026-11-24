from aiogoogle.client import Aiogoogle
from aiogoogle.resource import GoogleAPI
from aiogoogle.auth.creds import UserCreds, ClientCreds
from aiogoogle.excs import AuthError, HTTPError as GoogleHttpError  # noqa: F401  cogs import it from here
from aiogoogle.models import Request

import json
import time
from typing import Any
from io import BytesIO

import asyncio

import aiohttp
import pandas as pd

from utils.spreadsheets import no_formulas, fit_columns

SCOPES = [
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/forms.body",
    "https://www.googleapis.com/auth/forms.responses.readonly",
]

TOKEN_FILE = "token.json"
HTTP_TIMEOUT = aiohttp.ClientTimeout(total=20)

# NOTE: aiogoogle serialises bools as "True", use strings to be safe
TRUE = "true"

def __load_creds() -> tuple[UserCreds, ClientCreds, dict]:
    # token.json is written by token_generator.py (google-auth format)
    with open(TOKEN_FILE, "r") as f:
        token = json.load(f)

    user_creds = UserCreds(
        access_token=token.get("token"),
        refresh_token=token.get("refresh_token"),
        expires_at=token.get("expiry"),
        scopes=SCOPES,
    )
    client_creds = ClientCreds(
        client_id=token["client_id"],
        client_secret=token["client_secret"],
        scopes=SCOPES,
    )
    return user_creds, client_creds, token

__user_creds, __client_creds, __token = __load_creds()

aiogoogle = Aiogoogle(user_creds=__user_creds, client_creds=__client_creds)

# discovery docs cached so theyre only fetched once
__apis: dict[str, GoogleAPI] = {}

# aiogoogle sessions are per task (contextvar) so gather is safe, cap open connections
__limit = asyncio.Semaphore(10)

# kept until restart or /flush_cache, a folder deleted by hand in drive only gets made again after one
__folders: dict[tuple[str, str | None], str] = {}
# form id to (when fetched, form), otherwise check ins at an event's start would each fetch the same form
__form_cache: dict[str, tuple[float, dict]] = {}
FORM_CACHE_SECONDS = 60

def clear_caches() -> int:
    count = len(__folders) + len(__form_cache)
    __folders.clear()
    __form_cache.clear()
    return count

def __save_creds(user_creds: UserCreds) -> None:
    __token["token"] = user_creds["access_token"]
    __token["expiry"] = user_creds.get("expires_at")
    if user_creds.get("refresh_token"):
        __token["refresh_token"] = user_creds["refresh_token"]

    with open(TOKEN_FILE, "w") as f:
        json.dump(__token, f)

async def __api(name: str, version: str, disco_doc_ver: int = 1) -> GoogleAPI:
    if name not in __apis:
        async with aiogoogle:
            # stubs only allow 2, but v1 docs are what most of these apis serve
            __apis[name] = await aiogoogle.discover(name, version, disco_doc_ver=disco_doc_ver)  # type: ignore[arg-type]
    return __apis[name]

# NOTE: aiogoogle resources are dynamic, so typed as Any
async def __drive() -> Any:
    return await __api("drive", "v3")

async def __forms() -> Any:
    return await __api("forms", "v1", disco_doc_ver=2) # forms isnt listed in discovery v1

async def __send(request: Request) -> dict:
    assert aiogoogle.user_creds is not None
    old_access_token = aiogoogle.user_creds["access_token"]
    try:
        async with __limit, aiogoogle:
            res = await aiogoogle.as_user(request)
    except AuthError as e:
        raise RuntimeError(
            "google token expired, run `python token_generator.py` to get a new one"
        ) from e

    # aiogoogle refreshes the token in place, persist it for next startup
    assert aiogoogle.user_creds is not None
    if aiogoogle.user_creds["access_token"] != old_access_token:
        __save_creds(aiogoogle.user_creds)

    return res or {}

class __BufferWriter:
    """ Async writer for aiogoogle `pipe_to` """
    def __init__(self):
        self.buffer = BytesIO()

    async def write(self, chunk: bytes):
        self.buffer.write(chunk)

async def __ensure_folder(name : str, parent_id : str | None = None) -> str:
    if (name, parent_id) not in __folders:
        __folders[(name, parent_id)] = await __find_or_create_folder(name, parent_id)
    return __folders[(name, parent_id)]

async def __find_or_create_folder(name : str, parent_id : str | None) -> str:
    drive = await __drive()

    safe = name.replace("\\", "\\\\").replace("'", "\\'")
    q = ("mimeType='application/vnd.google-apps.folder' "
         f"and name='{safe}' and trashed=false")
    if parent_id is not None:
        q += f" and '{parent_id}' in parents"

    resp = await __send(drive.files.list(
        q=q,
        spaces="drive",
        fields="files(id, name)",
        includeItemsFromAllDrives=TRUE,
        supportsAllDrives=TRUE,
        pageSize=10,
        orderBy="createdTime",
    ))

    if "files" not in resp or len(resp["files"]) == 0:
        resp = await __send(drive.files.create(
            json={
                "name" : name,
                "mimeType": "application/vnd.google-apps.folder",
                "parents" : [parent_id] if parent_id is not None else []
            },
            fields="id"
        ))

        return resp["id"]

    # oldest wins, two uploads racing here can make a duplicate and that shouldnt stop every later upload
    return resp["files"][0]["id"]

async def create_default_google_form(event_name : str, default_form_id : str, editor_emails: list[str]) -> str:
    """
    Creates a new google form using default form id,
    automatically renames form to: event_name + "Attedance Form".

    Preconditions:
     - default_form_id is a valid google form stored in service account google drive.

    Returns:
     - str : Form id
    """
    drive = await __drive()
    forms = await __forms()

    # in parent directory
    folder_id = await __ensure_folder("forms")

    file_name = f"{event_name.lower().replace(' ', '-')}-attendance-form"
    resp = await __send(drive.files.copy(
        fileId=default_form_id,
        json={
            "name" : file_name,
            "parents" : [folder_id]
        },
        fields="id"
    ))

    form_id = resp["id"]

    async def update_form() -> None:
        await __send(forms.forms.batchUpdate(
            formId=form_id,
            json={"requests": [{
                "updateFormInfo": {
                    "info": {"title": f"{event_name} Attendance Form"},
                    "updateMask": "title",
                }
            }]},
        ))
        await ensure_zid_question(form_id)

    await asyncio.gather(update_form(), *(
        __send(drive.permissions.create(
            fileId=form_id,
            json={
                "type": "user",
                "role": "writer",
                "emailAddress": editor_email,
            },
            sendNotificationEmail=TRUE,
            fields="id",
        ))
        for editor_email in editor_emails
    ))

    await set_form_published(form_id, True)

    return form_id

async def set_form_published(form_id: str, published: bool) -> None:
    # unpublished forms cant be opened by responders, responses are kept
    forms = await __forms()
    await __send(forms.forms.setPublishSettings(
        formId=form_id,
        json={
            "publishSettings": {
                "publishState": {
                    "isPublished": published,
                    "isAcceptingResponses": published,
                }
            }
        },
    ))

async def ensure_zid_question(form_id: str) -> None:
    forms = await __forms()
    form = await __send(forms.forms.get(formId=form_id))
    # "Full name (as on zID)" / "Email (zID email)" arent the zid question
    titles = [item.get("title", "").lower() for item in form.get("items", []) if "questionItem" in item]
    if any("zid" in t and "name" not in t and "email" not in t for t in titles):
        return

    await __send(forms.forms.batchUpdate(
        formId=form_id,
        json={"requests": [{
            "createItem": {
                "item": {
                    "title": "zID",
                    "description": "e.g. z1234567",
                    "questionItem": {"question": {"required": True, "textQuestion": {"paragraph": False}}},
                },
                "location": {"index": 0},
            }
        }]},
    ))

def __question_titles(form: dict) -> dict[str, str]:
    return {
        item["questionItem"]["question"]["questionId"]: item.get("title", "Untitled")
        for item in form.get("items", [])
        if "questionItem" in item
    }

def __responses_to_records(form: dict, responses: list[dict]) -> list[dict[str, str]]:
    question_titles = __question_titles(form)

    records = []
    for row in responses:
        record = {"timestamp": row["createTime"]}
        for qid, answer in row.get("answers", {}).items():
            values = [
                a["value"]
                for a in answer.get("textAnswers", {}).get("answers", [])
            ]
            record[question_titles.get(qid, str(qid))] = (
                values[0] if len(values) == 1 else ", ".join(values)
            )
        records.append(record)

    return records

def __records_to_excel(records: list[dict[str, str]]) -> BytesIO:
    df = no_formulas(pd.DataFrame(records))
    if "timestamp" in df:
        # google gives utc text, excel wants a real date in sydney time
        df["timestamp"] = (pd.to_datetime(df["timestamp"], utc=True, errors="coerce", format="ISO8601")
                           .dt.tz_convert("Australia/Sydney").dt.tz_localize(None))
    buffer = BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl", datetime_format="d/mm/yyyy h:mm") as writer:
        df.to_excel(writer, index=False)
        fit_columns(writer.sheets["Sheet1"])
    buffer.seek(0)

    return buffer

async def responses_to_excel(records: list[dict[str, str]]) -> BytesIO:
    return await asyncio.to_thread(__records_to_excel, records)


async def fetch_form_responses(form_id : str) -> list[dict[str, str]]:
    forms = await __forms()

    async def list_responses() -> list[dict]:
        responses : list[dict] = []
        page_token = None
        # paginate responses
        while True:
            resp = await __send(forms.forms.responses.list(
                formId=form_id, pageToken=page_token
            ))
            responses.extend(resp.get("responses", []))
            page_token = resp.get("nextPageToken")
            if not page_token:
                return responses

    # read responses from the form's built-in store
    form, responses = await asyncio.gather(__send(forms.forms.get(formId=form_id)), list_responses())
    return __responses_to_records(form, responses)

async def fetch_form_questions(form_id: str) -> dict[str, str]:
    """question id -> title"""
    forms = await __forms()
    return __question_titles(await __send(forms.forms.get(formId=form_id)))

async def copy_shared_file_to_drive(file_id: str, base_folder: str="default") -> str:
    """
    Copies shared file to forms and returns file id.

    Preconditions:
     - file_id provided is a form already shared with service account.

    Returns:
     - str : Form Id of copied file.
    """
    drive = await __drive()
    folder_id = await __ensure_folder(base_folder)

    resp = await __send(drive.files.copy(
        fileId=file_id,
        json={
            "parents" : [folder_id]
        },
        fields="id",
        supportsAllDrives=TRUE
    ))

    return resp["id"]

async def upload_file_to_drive(buffer: BytesIO, file_name: str, mimetype: str, base_folder: str ="default") -> str:
    drive = await __drive()
    folder_id = await __ensure_folder(base_folder)

    request = drive.files.create(
        json={
            "name" : file_name,
            "parents" : [folder_id]
        },
        upload_file=buffer.getvalue(),
        fields="id",
        supportsAllDrives=TRUE
    )
    request.upload_file_content_type = mimetype

    resp = await __send(request)
    return resp["id"]

async def download_file_from_drive(file_id: str) -> tuple[BytesIO, str]:
    drive = await __drive()

    writer = __BufferWriter()
    metadata, _ = await asyncio.gather(
        __send(drive.files.get(fileId=file_id, fields="name")),
        __send(drive.files.get(fileId=file_id, alt="media", pipe_to=writer)))

    writer.buffer.seek(0)
    return writer.buffer, metadata["name"]

async def get_google_drive_email() -> str:
    drive = await __drive()
    about = await __send(drive.about.get(fields="user(emailAddress)"))
    return about["user"]["emailAddress"]

async def delete_file_from_drive(file_id: str) -> None:
    drive = await __drive()
    await __send(drive.files.delete(fileId=file_id))

async def generate_form_link(form_id: str) -> str:
    forms = await __forms()
    form = await __send(forms.forms.get(formId=form_id))
    return form["responderUri"]

async def form_link_is_public(form_id: str) -> bool:
    # check ins post anonymously so the form must open without signing in
    link = await generate_form_link(form_id)
    try:
        async with aiohttp.ClientSession(timeout=HTTP_TIMEOUT) as session:
            async with session.get(link) as resp:
                # sign in forms redirect to accounts.google.com
                return resp.status == 200 and resp.url.host == "docs.google.com"
    except (aiohttp.ClientError, asyncio.TimeoutError):
        return False

# "Full name (as on zID)" / "Email (zID email)" mention zid too, so zid is matched last
ANSWER_PRIORITY = ["name", "email", "zid"]

def answer_keyword(title: str, answers: dict[str, str]) -> str | None:
    """Which answer a question title asks for."""
    title = title.lower()
    return next((k for k in sorted(answers, key=lambda k: ANSWER_PRIORITY.index(k)
                                   if k in ANSWER_PRIORITY else len(ANSWER_PRIORITY)) if k in title), None)

def form_answer_fields(form: dict, answers: dict[str, str]) -> dict[str, str] | None:
    # None if a required question cant be answered
    fields: dict[str, str] = {}
    for item in form.get("items", []):
        question = item.get("questionItem", {}).get("question")
        if question is None:
            continue
        keyword = answer_keyword(item.get("title", ""), answers)
        if keyword is not None and answers[keyword]:
            # public entry id is the hex question id as a decimal
            fields[f"entry.{int(question['questionId'], 16)}"] = answers[keyword]
        elif question.get("required"):
            return None
    return fields

async def submit_form_response(form_id: str, answers: dict[str, str]) -> bool:
    # NOTE: forms api cant submit responses, so post to the public submit url
    cached = __form_cache.get(form_id)
    if cached is None or time.monotonic() - cached[0] > FORM_CACHE_SECONDS:
        forms = await __forms()
        cached = __form_cache[form_id] = (time.monotonic(), await __send(forms.forms.get(formId=form_id)))
    form = cached[1]
    fields = form_answer_fields(form, answers)
    if fields is None or not form.get("responderUri", "").endswith("/viewform"):
        return False

    submit_url = form["responderUri"].removesuffix("/viewform") + "/formResponse"
    async with aiohttp.ClientSession(timeout=HTTP_TIMEOUT) as session:
        async with session.post(submit_url, data=fields) as resp:
            # sign in forms redirect to accounts.google.com, bad answers give 400
            return resp.status == 200 and resp.url.host == "docs.google.com"
