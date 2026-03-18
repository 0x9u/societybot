from dotenv import load_dotenv
from os import getenv

load_dotenv()

DISCORD_TOKEN = getenv("DISCORD_TOKEN")

MONGO_URI = getenv("MONGO_URI")

# I know its used implicitly by `MailerSendClient`
# this is just there cause I want it to be clear
MAILERSEND_API_KEY = getenv("MAILERSEND_API_KEY")

OTP_SECRET = getenv("OTP_SECRET")