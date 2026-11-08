from receipt_ocr.processors import ReceiptProcessor
from receipt_ocr.providers import OpenAIProvider

import tempfile
import os

import asyncio

import openai

from typing import TypedDict

from env import OPENAI_API_KEY, OPENAI_BASE_URL

provider = OpenAIProvider(api_key=OPENAI_API_KEY, base_url=OPENAI_BASE_URL)  # pyright: ignore[reportArgumentType]  # None falls back to env
# gemini often 503s when overloaded, the default 2 quick retries aren't enough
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
    except (openai.APIError, AttributeError, IndexError) as e:  # a blocked reply has no content or choices
        raise ReceiptOCRError(str(e)) from e
    
