
import pyotp

import base64
import hashlib
import hmac

from env import OTP_SECRET

OTP_TIME = 60 * 5

assert OTP_SECRET, "OTP_SECRET must be set"
__otp_secret = OTP_SECRET.encode()

def __totp(key: str) -> pyotp.TOTP:
    # NOTE: secret is derived per key (user + email), otherwise everyone gets the same
    # code and a code sent to your own email could confirm someone else's
    digest = hmac.new(__otp_secret, key.encode(), hashlib.sha256).digest()
    return pyotp.TOTP(base64.b32encode(digest).decode(), interval=OTP_TIME)

def otp_key(user_id: int, email: str) -> str:
    return f"{user_id}:{email.lower()}"

def create_otp(key: str) -> str:
    return __totp(key).now()

def verify_otp(otp: str, key: str) -> bool:
    # codes come from fixed windows so also accept the last one, otherwise a code sent
    # just before a window ends would expire within seconds
    return __totp(key).verify(otp, valid_window=1)
