import time

import utils.server.otp as otp
from utils.server.otp import otp_key, create_otp, verify_otp, OTP_TIME


def test_otp_key_ignores_email_case():
    assert otp_key(1, "Z123@UNSW.edu.au") == otp_key(1, "z123@unsw.edu.au")
    assert otp_key(1, "a@b.com") != otp_key(2, "a@b.com")


def test_otp_valid_and_wrong():
    key = otp_key(1, "a@b.com")
    code = create_otp(key)
    assert verify_otp(code, key)
    assert not verify_otp(str((int(code) + 1) % 10**len(code)).zfill(len(code)), key)


def test_otp_bound_to_key():
    # a code sent to your own email can't confirm someone else's
    code = create_otp(otp_key(1, "a@b.com"))
    assert not verify_otp(code, otp_key(2, "a@b.com"))
    assert not verify_otp(code, otp_key(1, "c@d.com"))


def test_otp_expires():
    key = otp_key(1, "a@b.com")
    old = getattr(otp, "__totp")(key).at(time.time() - 2 * OTP_TIME)
    assert not verify_otp(old, key)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
