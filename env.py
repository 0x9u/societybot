from dotenv import load_dotenv
from os import getenv

load_dotenv()

DISCORD_TOKEN = getenv("DISCORD_TOKEN")

MONGO_URI = getenv("MONGO_URI")
MONGO_DB_NAME = getenv("MONGO_DB_NAME") or "fembot"
# rubric membership cache (set by docker-compose)
REDIS_URL = getenv("REDIS_URL") or "redis://localhost:6379"

EMAIL_SENDER = getenv("EMAIL_SENDER")
EMAIL_PASSWORD = getenv("EMAIL_PASSWORD")

OTP_SECRET = getenv("OTP_SECRET")

# for verification
ENCRYPTION_KEY = getenv("ENCRYPTION_KEY") or ""
INDEX_KEY = getenv("INDEX_KEY") or ""

OPENAI_API_KEY = getenv("OPENAI_API_KEY")
OPENAI_BASE_URL = getenv("OPENAI_BASE_URL")
# model for the ai text adventure, through the same openai compatible api
LLM_MODEL = getenv("LLM_MODEL") or "gemini-2.5-flash"

# falls back to the password docker-compose gives lavalink
WAVELINK_PASSWORD = getenv("WAVELINK_PASSWORD") or getenv("LAVALINK_SERVER_PASSWORD") or ""
# music is disabled when unset (set by docker-compose)
WAVELINK_URI = getenv("WAVELINK_URI")

# street level photos for /geoguess
MAPILLARY_TOKEN = getenv("MAPILLARY_TOKEN")
