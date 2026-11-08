from database.verify import encrypt_field, decrypt_field, blind_index, assert_string


def test_encrypt_round_trip():
    token = encrypt_field("z1234567@unsw.edu.au")
    assert token != "z1234567@unsw.edu.au"
    assert decrypt_field(token) == "z1234567@unsw.edu.au"
    assert decrypt_field(encrypt_field(42)) == "42"  # non-strings are stored as their str
    assert encrypt_field("same") != encrypt_field("same")  # fernet is randomised, hence blind_index


def test_decrypt_falls_back_on_plaintext():
    # old unencrypted rows still load
    assert decrypt_field("plain name") == "plain name"
    assert decrypt_field(123) == 123


def test_blind_index_stable_and_distinct():
    assert blind_index("a@b.com") == blind_index("a@b.com")
    assert blind_index("a@b.com") != blind_index("c@d.com")
    assert len(blind_index("a@b.com")) == 64 and "a@b.com" not in blind_index("a@b.com")


def test_assert_string():
    assert assert_string("x") == "x"
    try:
        assert_string(b"x")
    except TypeError:
        pass
    else:
        raise AssertionError("bytes accepted")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
