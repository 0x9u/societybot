from receipt_ocr.processors import ReceiptProcessor
from receipt_ocr.providers import OpenAIProvider

from io import BytesIO
import asyncio

from typing import TypedDict

from env import OPENAI_API_KEY, OPENAI_BASE_URL

provider = OpenAIProvider(api_key=OPENAI_API_KEY, base_url=OPENAI_BASE_URL)
processor = ReceiptProcessor(provider)


JSON_SCHEMA = {
    "merchant_name" : "string",
    "transaction_date" : "string",
    "total_amount" : "number",
    "line_items" : [
        {
            "item_name": "string",
            "item_quantity": "number",
            "item_price": "number"
        }
    ]
}

MODEL = "gpt-3.5-turbo"

class LineItem(TypedDict):
    item_name: str
    item_quantity: float
    item_price: float

class Receipt(TypedDict):
    merchant_name: str
    transaction_date: str
    total_amount: float
    line_items: list[LineItem]

async def process_receipt(receipt: BytesIO) -> Receipt:
    return await asyncio.to_thread(processor.process_receipt, receipt, JSON_SCHEMA, MODEL)
