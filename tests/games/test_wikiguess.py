import random

from utils.games.wikiguess import BLANK, MAX_QUOTE, redact, make_question


def test_redact_hides_title_and_its_words():
    text = "John Smith (born 1990) is a footballer. Smith played for Leeds. JOHN SMITH retired."
    out = redact(text, "John Smith (footballer)")
    assert "John" not in out and "Smith" not in out and "SMITH" not in out
    assert "footballer" in out and "Leeds" in out  # disambiguation isn't blanked
    assert out.count(BLANK) == 3  # the full name is blanked as one


def test_redact_keeps_short_words_and_word_boundaries():
    out = redact("The Lord of the Rings is a novel. Lordship is different.", "The Lord of the Rings")
    assert "Lordship" in out  # only whole words
    assert out.startswith(BLANK)
    assert "is a novel" in out


def test_make_question():
    question = make_question("Auguste Migette", "Auguste Migette was a French artist from Metz.",
                             ["A", "B", "C"], random.Random(1))
    assert sorted(question.answers) == ["A", "Auguste Migette", "B", "C"]
    assert question.answers[question.correct] == "Auguste Migette"
    assert "Migette" not in question.text and "French artist" in question.text


def test_make_question_trims_long_quotes():
    question = make_question("X", "word " * 400, ["A", "B", "C"])
    assert len(question.text) <= MAX_QUOTE + 1 and question.text.endswith("…")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
