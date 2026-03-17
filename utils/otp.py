
import pyotp

from env import OTP_SECRET

totp = pyotp.TOTP(OTP_SECRET)

def create_otp() -> str:
    return totp.now()

def verify_otp(otp: str) -> bool:
    return totp.verify(otp)