from functools import cache
from pathlib import Path

from PIL import Image, ImageSequence

# the video isn't shipped, drop a gif of it here (ffmpeg -i bad_apple.mp4 -vf fps=10,scale=160:-1 bad_apple.gif)
GIF = Path(__file__).parent.parent.parent / "cogs" / "games" / "assets" / "bad_apple.gif"
# dark to light, white silhouettes show up as dense characters on discord's dark code blocks
RAMP = " .:-=+*#%@"
COLS, ROWS = 48, 18  # characters are about twice as tall as wide, so this keeps the 4:3 shape
FRAME_SECONDS = 1.2  # discord rate limits message edits, about one a second is safe


def ascii_frame(image: Image.Image, cols: int = COLS, rows: int = ROWS) -> str:
    small = image.convert("L").resize((cols, rows))
    pixels = small.tobytes()  # one byte per pixel in L mode
    return "\n".join("".join(RAMP[p * len(RAMP) // 256] for p in pixels[r * cols:(r + 1) * cols])
                     for r in range(rows))


@cache
def frames(path: Path = GIF, step: float = FRAME_SECONDS) -> list[str]:
    # one frame every `step` seconds of video so it plays at real speed
    out: list[str] = []
    elapsed = due = 0.0
    with Image.open(path) as gif:
        for frame in ImageSequence.Iterator(gif):
            if elapsed >= due:
                out.append(ascii_frame(frame))
                due += step
            elapsed += frame.info.get("duration", 100) / 1000
    return out
