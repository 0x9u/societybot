"""Meme generators ported from the OwO bot (github.com/ChristopherBThai/Discord-OwO-Bot, CC BY-NC-SA 4.0).

Layouts and coordinates follow its memegen commands; the templates are in cogs/games/assets/gen.
"""
import io
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

ASSETS = Path(__file__).resolve().parents[2] / "cogs" / "games" / "assets" / "gen"

Picture = tuple[bytes, str]  # image bytes and the name drawn under it
Slot = str | Picture


class MemeError(Exception):
    pass


def font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.load_default(size=size)  # pyright: ignore[reportReturnType]  # FreeTypeFont when size is given; pillow's bundled font, so no font files to ship


def fit(text: str, width: float, sizes: tuple[int, ...], max_lines: int | None = None,
        height: float | None = None) -> tuple[ImageFont.FreeTypeFont, str]:
    # word wrap at the first size that fits, like the canvas code dropping to a smaller font
    for size in sizes:
        f = font(size)
        lines = [""]
        for word in text.split():
            trial = f"{lines[-1]} {word}".strip()
            if lines[-1] and f.getlength(trial) > width:
                lines.append(word)
            else:
                lines[-1] = trial
        block = "\n".join(lines)
        box = ImageDraw.Draw(Image.new("L", (1, 1))).multiline_textbbox((0, 0), block, font=f)
        if (max(f.getlength(line) for line in lines) <= width and (max_lines is None or len(lines) <= max_lines)
                and (height is None or box[3] - box[1] <= height)):
            return f, block
    raise MemeError("that text won't fit, make it shorter")


def put_text(draw: ImageDraw.ImageDraw, text: str, x: float, y: float, width: float, sizes: tuple[int, ...], *,
             height: float | None = None, max_lines: int | None = None, align: str = "left", stroke: int = 0,
             fill: str = "black") -> None:
    # (x, y) is the left middle of the box, or its centre when align is "center". stroked text is white on black
    f, block = fit(text, width, sizes, max_lines, height)
    if align == "center":
        x += width / 2
    draw.multiline_text((x, y), block, font=f, fill="white" if stroke else fill, align=align,
                        anchor="mm" if align == "center" else "lm", stroke_width=stroke, stroke_fill="black")


def put_picture(image: Image.Image, picture: Picture, x: float, y: float, size: int, *, name_y: float | None = None,
                name_size: int = 20, stroke: int = 0) -> None:
    data, name = picture
    pic = Image.open(io.BytesIO(data)).convert("RGBA").resize((size, size))
    image.paste(pic, (int(x), int(y)), pic)
    ImageDraw.Draw(image).text((x + size / 2, y + size + 15 if name_y is None else name_y), name, font=font(name_size),
                               anchor="mm", fill="white" if stroke else "black", stroke_width=stroke, stroke_fill="black")


def slot(image: Image.Image, arg: Slot, x: float, y: float, width: float, height: float, size: int, *,
         align: str = "left", stroke: int = 0, image_size: int, image_dy: float = 0, name_size: int = 20) -> None:
    # one argument of a meme, text in the box or a picture centred in it w/ its name underneath
    if isinstance(arg, tuple):
        put_picture(image, arg, x + width / 2 - image_size / 2, y + image_dy - image_size / 2, image_size,
                    name_size=name_size, stroke=stroke)
    else:
        put_text(ImageDraw.Draw(image), arg, x, y, width, (size,), height=height, align=align, stroke=stroke)


def template(name: str) -> Image.Image:
    return Image.open(ASSETS / name).convert("RGBA")


def png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, "PNG")
    return buffer.getvalue()


def top_text(image: Image.Image, text: str) -> None:
    # caption in the white band at the top, moved up a line at a time as it wraps
    f, block = fit(text, 680, (30, 20), max_lines=5)
    ImageDraw.Draw(image).multiline_text((10, 52 - block.count("\n") * 15), block, font=f, fill="black", anchor="la")


def communism(text: str) -> bytes:
    image = template("communism.png")
    put_text(ImageDraw.Draw(image), text, 10, 60, 436, (25,), height=150)
    return png(image)


def drake(top: Slot, bottom: Slot) -> bytes:
    image = template("drake.jpg")
    slot(image, top, 340, 130, 260, 250, 30, image_size=100)
    slot(image, bottom, 340, 410, 260, 250, 30, image_size=100)
    return png(image)


def distracted(girlfriend: Slot, woman: Slot, boyfriend: Slot | None = None) -> bytes:
    image = template("distracted.jpg")
    for arg, x, y in ((girlfriend, 500, 170), (woman, 100, 165), (boyfriend, 300, 120)):
        if arg is not None:
            slot(image, arg, x, y, 200, 200, 30, align="center", stroke=3, image_size=100)
    return png(image)


def tradeoffer(left: Slot, right: Slot, who: Slot | None = None) -> bytes:
    image = template("tradeoffer.jpg")
    slot(image, left, 20, 300, 240, 220, 30, align="center", stroke=3, image_size=120, image_dy=-50, name_size=35)
    slot(image, right, 347, 300, 240, 220, 30, align="center", stroke=3, image_size=120, image_dy=-50, name_size=35)
    if who is not None:
        slot(image, who, 190, 470, 240, 220, 30, align="center", stroke=3, image_size=165, image_dy=-50, name_size=35)
    return png(image)


def isthisa(bottom: str, butterfly: Slot | None = None, person: Slot | None = None) -> bytes:
    image = template("isthisa.jpg")
    draw = ImageDraw.Draw(image)
    put_text(draw, bottom, 10, 525, 730, (40, 30), max_lines=1, align="center", stroke=8)
    if isinstance(butterfly, tuple):
        put_picture(image, butterfly, 537, 75, 90, name_y=210, stroke=3)
    elif butterfly:
        put_text(draw, butterfly, 432, 140, 300, (30, 15), max_lines=3, align="center", stroke=3)
    if isinstance(person, tuple):
        put_picture(image, person, 195, 170, 150, name_y=350, stroke=3)
    elif person:
        put_text(draw, person, 120, 180, 300, (30, 15), align="center", stroke=3)
    return png(image)


def slapcar(text: str, picture: Slot | None = None) -> bytes:
    if isinstance(picture, str):
        raise MemeError("picture has to be a @user or a custom emoji")
    image = Image.new("RGBA", (700, 567), "white")
    if picture:
        # transparent template has a hole where the car was
        pic = Image.open(io.BytesIO(picture[0])).convert("RGBA").resize((330, 330))
        image.paste(pic, (0, 237), pic)
    car = template("slap_transparent.png" if picture else "slap_car.jpg")
    image.paste(car, (0, 100), car)
    top_text(image, text)
    return png(image)


def spongebob(text: str) -> bytes:
    image = template("spongebob_chicken.jpg")
    chars = list(text.lower())
    chars[1::2] = [c.upper() for c in chars[1::2]]  # mOcKiNg cAsE
    top_text(image, "".join(chars))
    return png(image)


# among us ones are owo's own gifs w/ the avatar and name they were made for painted over

def load_gif(name: str) -> tuple[list[Image.Image], list[int]]:
    image = Image.open(ASSETS / name)
    frames, durations = [], []
    for i in range(getattr(image, "n_frames", 1)):
        image.seek(i)
        frames.append(image.convert("RGBA"))
        durations.append(image.info.get("duration", 50))
    return frames, durations


def gif(frames: list[Image.Image], durations: list[int] | int, disposal: int) -> bytes:
    # disposal 2 (clear to background) only suits transparent frames, on opaque ones it leaves a pale border
    buffer = io.BytesIO()
    frames[0].save(buffer, "GIF", save_all=True, append_images=frames[1:], duration=durations, loop=0,
                   disposal=disposal)
    return buffer.getvalue()


def eject(picture: Picture, rng=random) -> bytes:
    # old avatar tumbles along a known path, old name sits in a band under it, black both out per frame
    frames, durations = load_gif("eject.gif")
    avatar = Image.open(io.BytesIO(picture[0])).convert("RGBA").resize((52, 52))
    verdict = f"{picture[1]} was {rng.choice(['', 'not '])}An Impostor."
    f, _ = fit(verdict, 290, (18, 15, 12), max_lines=1)
    for i, frame in enumerate(frames):
        cx = -26 + 7 * i
        if i <= 48:
            frame.paste("black", (cx - 42, 62, cx + 42, 138))
        if i >= 27:
            frame.paste("black", (30, 92, 270, 116))
        # whatever is left of the old avatar is the only colourful thing on a black and white sky
        if box := frame.convert("HSV").getchannel("S").point([255 if v > 80 else 0 for v in range(256)]).getbbox():
            frame.paste("black", box)
        spin = avatar.rotate(i * 3.75, expand=True, resample=Image.Resampling.BICUBIC)
        frame.paste(spin, (cx - spin.width // 2, 100 - spin.height // 2), spin)
        typed = verdict[:round(len(verdict) * min(1, max(0, (i - 26) / 23)))]
        ImageDraw.Draw(frame).text((150, 104), typed, font=f, fill="white", anchor="mm")
    return gif([frame.convert("RGB") for frame in frames], durations, disposal=1)


def emergency(picture: Picture) -> bytes:
    # avatar stands behind the table on the last frame, so only the part above the table's outline shows
    frames, durations = load_gif("emergency.gif")
    last = frames[-1]
    x0, y0, size = 203, 49, 54
    avatar = Image.open(io.BytesIO(picture[0])).convert("RGBA").resize((size, size))
    mask = avatar.getchannel("A")
    for dx in range(size):
        column: list = [last.getpixel((x0 + dx, y)) for y in range(y0, y0 + size)]  # RGBA tuples
        table = next((dy for dy, (r, g, b, a) in enumerate(column) if a and b > r + 40 and b > g), size)
        mask.paste(0, (dx, table, dx + 1, size))
    last.paste(avatar, (x0, y0), mask)
    return gif(frames, durations, disposal=2)


# small words survive now and then, a page of only bars isnt funny
KEEP = {"the", "a", "an", "and", "of", "to", "in", "on", "with", "was", "is", "at", "by", "for", "i", "he", "she", "they"}


def redacted(text: str, rng=random) -> bytes:
    f, width, margin, line_height = font(30), 900, 50, 48
    lines: list[list[str]] = [[]]
    for word in text.split():
        if lines[-1] and f.getlength(" ".join([*lines[-1], word])) > width - 2 * margin:
            lines.append([])
        lines[-1].append(word)
    image = Image.new("RGB", (width, 2 * margin + 90 + line_height * len(lines)), "white")
    draw = ImageDraw.Draw(image)
    draw.text((margin, margin), f"RELEASED FILE {rng.randrange(10**5, 10**6)}", font=font(22), fill="#444")
    draw.line((margin, margin + 36, width - margin, margin + 36), fill="#444", width=2)
    y = margin + 70
    for line in lines:
        x = margin
        for word in line:
            length = f.getlength(word)
            if word.lower().strip(".,!?'\"") in KEEP and rng.random() < 0.6:
                draw.text((x, y), word, font=f, fill="black")
            else:
                draw.rectangle((x - 2, y + 2, x + length + 2, y + 36), fill="black")
            x += length + f.getlength(" ")
        y += line_height
    return png(image)


def latex(expression: str) -> bytes:
    from matplotlib.figure import Figure  # NOTE: not pyplot, its global state isnt safe across worker threads
    figure = Figure(dpi=200)
    figure.text(0, 0, f"${expression.strip().strip('$')}$", fontsize=22)
    buffer = io.BytesIO()
    try:
        figure.savefig(buffer, format="png", bbox_inches="tight", pad_inches=0.2, facecolor="white")
    except ValueError as e:
        raise MemeError("couldn't render that, check the LaTeX (math mode only, like `\frac{a}{b}`)") from e
    return buffer.getvalue()


def redact_faces(data: bytes) -> bytes:
    import cv2
    import numpy as np
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except (OSError, Image.DecompressionBombError) as e:
        raise MemeError("that isn't an image i can open") from e
    image = ImageOps.exif_transpose(image).convert("RGB")  # phone photos are stored sideways
    image.thumbnail((1600, 1600))
    # NOTE: a new classifier per call, one shared between worker threads isnt thread safe
    cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")  # pyright: ignore[reportAttributeAccessIssue]  # cv2 ships without stubs for these
    gray = cv2.equalizeHist(cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2GRAY))
    faces = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(24, 24))
    if len(faces) == 0:
        raise MemeError("couldn't find any faces in that")
    draw = ImageDraw.Draw(image)
    for x, y, w, h in faces:
        draw.rectangle((x - w * 0.1, y - h * 0.15, x + w * 1.1, y + h * 1.15), fill="black")
    return png(image)
