import io

import pytest
from PIL import Image

from utils.games import memegen
from utils.games.memegen import MemeError


def picture(colour="red"):
    buffer = io.BytesIO()
    Image.new("RGB", (64, 64), colour).save(buffer, "PNG")
    return buffer.getvalue(), "Ash"


def test_fit_wraps_then_shrinks():
    wide, block = memegen.fit("one two three four five six", 200, (30, 15))
    assert "\n" in block and wide.size == 30
    narrow, _ = memegen.fit("one two three four five six", 200, (30, 15), max_lines=1)
    assert narrow.size == 15
    with pytest.raises(MemeError):
        memegen.fit("supercalifragilistic", 50, (30,))  # one word wider than the box


def test_every_meme_renders_a_png(tmp_path):
    memes = {
        "communism": memegen.communism("our meme"),
        "drake": memegen.drake("sleeping in", picture()),
        "distracted": memegen.distracted("games", picture(), "me"),
        "tradeoffer": memegen.tradeoffer("tons of animals", "tons of captchas", picture()),
        "isthisa": memegen.isthisa("a pigeon?", picture(), "me"),
        "slapcar": memegen.slapcar("this bad boy can fit so much coffee", picture()),
        "slapcar_plain": memegen.slapcar("I slap cars"),
        "spongebob": memegen.spongebob("I don't like owo bot"),
    }
    for name, data in memes.items():
        image = Image.open(io.BytesIO(data))
        assert image.format == "PNG", name
        image.save(tmp_path / f"{name}.png")  # handy for eyeballing with --basetemp


def test_among_us_gifs_animate(tmp_path):
    import random
    for name, data in {"eject": memegen.eject(picture(), random.Random(0)), "emergency": memegen.emergency(picture())}.items():
        image = Image.open(io.BytesIO(data))
        assert image.format == "GIF" and image.n_frames == Image.open(memegen.ASSETS / f"{name}.gif").n_frames, name
        image.save(tmp_path / f"{name}.gif", save_all=True)


def test_bad_arguments():
    with pytest.raises(MemeError):
        memegen.isthisa("word " * 200)
    with pytest.raises(MemeError):
        memegen.drake("x" * 400, "ok")
    with pytest.raises(MemeError):
        memegen.slapcar("text", "not a picture")


def test_redacted_and_latex_render_pngs():
    import random
    for data in (memegen.redacted("the director flew to the island with the prince", random.Random(1)),
                 memegen.latex(r"$e^{i\pi} + 1 = 0$"), memegen.latex(r"\frac{a}{b}")):
        assert Image.open(io.BytesIO(data)).format == "PNG"
    with pytest.raises(MemeError):
        memegen.latex(r"\frac{a")  # unbalanced brace


def test_redact_faces_blacks_out_the_faces():
    photo = (memegen.ASSETS / "distracted.jpg").read_bytes()  # three people facing the camera-ish
    out = Image.open(io.BytesIO(memegen.redact_faces(photo))).convert("RGB")
    before = Image.open(io.BytesIO(photo)).convert("RGB")
    assert out.size == before.size
    black = sum(1 for p in out.getdata() if p == (0, 0, 0))
    assert black > sum(1 for p in before.getdata() if p == (0, 0, 0)) + 1000
    with pytest.raises(MemeError):
        memegen.redact_faces(picture("white")[0])  # nobody in a blank square
    with pytest.raises(MemeError):
        memegen.redact_faces(b"not an image")
