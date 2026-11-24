from receipt_ocr.processors import ReceiptProcessor
from receipt_ocr.providers import OpenAIProvider

import io
import tempfile
import os

import asyncio
import json

import openai

from typing import TypedDict

from PIL import Image, ImageOps

from env import OPENAI_API_KEY, OPENAI_BASE_URL

provider = OpenAIProvider(api_key=OPENAI_API_KEY, base_url=OPENAI_BASE_URL)  # pyright: ignore[reportArgumentType]  # None falls back to env
# gemini often 503s when overloaded, the default 2 quick retries arent enough
provider.client = provider.client.with_options(max_retries=5)
processor = ReceiptProcessor(provider)


class ReceiptOCRError(Exception):
    pass


JSON_SCHEMA = {
    "merchant_name" : "string",
    "transaction_date" : "string",
    "total_amount" : "string",
    "gst_amount" : "number",
    "line_items" : [
        {
            "item_name": "string",
            "item_quantity": "number",
            "item_price": "string"
        }
    ]
}

MODEL = "gemini-2.5-flash"

class LineItem(TypedDict):
    item_name: str
    item_quantity: float
    item_price: str # for Decimal

class Receipt(TypedDict):
    merchant_name: str
    transaction_date: str
    total_amount: str # for Decimal
    gst_amount: float
    line_items: list[LineItem]

def __process_receipt(receipt: bytes) -> Receipt | list[Receipt]:
    fd, path = tempfile.mkstemp(suffix=".png")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(receipt)
        return processor.process_receipt(path, JSON_SCHEMA, MODEL)  # pyright: ignore[reportReturnType]  # shaped by JSON_SCHEMA
    finally:
        os.unlink(path)

async def process_receipt(receipt: bytes) -> Receipt | list[Receipt]:
    try:
        return await asyncio.to_thread(__process_receipt, receipt)
    except (openai.APIError, AttributeError, IndexError) as e:  # blocked reply has no content or choices
        raise ReceiptOCRError(str(e)) from e
    


ATTENDANCE_FIELDS = ("name", "zid", "email")

def __attendance_questions(questions: dict[str, str]) -> dict[str, str]:
    # enum keeps the reply to this form's ids, "" when no question asks for it
    schema = {"type": "object", "additionalProperties": False, "required": list(ATTENDANCE_FIELDS),
              "properties": {f: {"type": "string", "enum": [*questions, ""]} for f in ATTENDANCE_FIELDS}}
    resp = provider.client.chat.completions.create(
        model=MODEL,
        messages=[{"role": "user", "content":
                   "These are a UNSW society's Google Form questions as {question id: title}. Give the id of the "
                   "question asking for the person's full name, their zID (student number like z1234567) and their "
                   "email, or \"\" if none asks for it.\n" + json.dumps(questions)}],
        response_format={"type": "json_schema",
                         "json_schema": {"name": "attendance_questions", "strict": True, "schema": schema}},
    )
    picked = json.loads(resp.choices[0].message.content)  # pyright: ignore[reportArgumentType]  # None on a refusal, caught as TypeError
    return {f: picked[f] for f in ATTENDANCE_FIELDS if picked[f] in questions}

async def attendance_questions(questions: dict[str, str]) -> dict[str, str] | None:
    """field (name/zid/email) -> question id, None when the model cant be reached or replies junk."""
    try:
        return await asyncio.to_thread(__attendance_questions, questions)
    except (openai.OpenAIError, json.JSONDecodeError, TypeError, KeyError, IndexError, AttributeError):
        return None


RECEIPT_MAX_SIDE = 1600  # still readable for audits and arc, a tenth of a phone photo's size
RECEIPT_QUALITY = 70


def _compress_receipt(data: bytes, filename: str, mimetype: str) -> tuple[bytes, str, str]:
    if not mimetype.startswith("image/"):
        return data, filename, mimetype  # PDFs are small already
    try:
        with Image.open(io.BytesIO(data)) as image:
            image = ImageOps.exif_transpose(image).convert("L")  # receipts dont need colour, keep phone rotation
            image.thumbnail((RECEIPT_MAX_SIDE, RECEIPT_MAX_SIDE))
            out = io.BytesIO()
            image.save(out, "JPEG", quality=RECEIPT_QUALITY, optimize=True)
    except (OSError, ValueError, Image.DecompressionBombError):
        return data, filename, mimetype  # not something PIL can read, keep it as is
    # NOTE: arc only takes pdf/png/jpg/jpeg, so a webp etc goes as jpeg even if bigger
    if out.tell() >= len(data) and os.path.splitext(filename)[1].lower() in (".png", ".jpg", ".jpeg"):
        return data, filename, mimetype
    return out.getvalue(), os.path.splitext(filename)[0] + ".jpg", "image/jpeg"


async def compress_receipt(data: bytes, filename: str, mimetype: str) -> tuple[bytes, str, str]:
    """(bytes, filename, mimetype) of a smaller greyscale jpeg, or the original if that wouldnt be smaller"""
    return await asyncio.to_thread(_compress_receipt, data, filename, mimetype)
