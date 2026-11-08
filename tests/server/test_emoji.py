from cogs.server.emoji import cdn_url, find_emojis

BLOB, PARTY = 1234567890123456, 6543210987654321


def test_finds_static_and_animated_emojis_once_each():
    found = find_emojis(f"hi <:blob:{BLOB}> and <a:party:{PARTY}> again <:blob:{BLOB}> 😀")
    assert [(e.name, e.id, e.animated) for e in found] == [("blob", BLOB, False), ("party", PARTY, True)]
    assert cdn_url(found[0]).endswith(f"{BLOB}.png") and cdn_url(found[1]).endswith(f"{PARTY}.gif")


def test_ignores_text_without_custom_emojis():
    assert find_emojis("no emojis :smile: <@123> <:short:12>") == []
