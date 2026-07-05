from dotenv import load_dotenv
from os import getenv

load_dotenv()

DISCORD_TOKEN = getenv("DISCORD_TOKEN")

MONGO_URI = getenv("MONGO_URI")

EMAIL_SENDER = getenv("EMAIL_SENDER")
EMAIL_PASSWORD = getenv("EMAIL_PASSWORD")

OTP_SECRET = getenv("OTP_SECRET")

# for verification
ENCRYPTION_KEY = getenv("ENCRYPTION_KEY") or ""
INDEX_KEY = getenv("INDEX_KEY") or ""

OPENAI_API_KEY = getenv("OPENAI_API_KEY")
OPENAI_BASE_URL = getenv("OPENAI_BASE_URL")
