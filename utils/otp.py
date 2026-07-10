
import pyotp

from env import OTP_SECRET

OTP_TIME = 60 * 5

totp = pyotp.TOTP(OTP_SECRET, interval=OTP_TIME)

def create_otp() -> str:
    return totp.now()

def verify_otp(otp: str) -> bool:
    return totp.verify(otp)