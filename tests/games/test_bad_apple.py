from PIL import Image

from utils.games import bad_apple


def test_ascii_frame_maps_black_and_white():
    half = Image.new("L", (4, 2), 0)
    half.paste(255, (2, 0, 4, 2))  # right half white
    assert bad_apple.ascii_frame(half, cols=4, rows=2) == "  @@\n  @@"


def test_frames_sampled_at_real_speed(tmp_path):
    # 10 frames of 0.5s each, one wanted every 1.2s -> the frames showing at t=0, 1.2, 2.4, 3.6
    gif = tmp_path / "clip.gif"
    images = [Image.new("L", (8, 8), 255 if i % 2 else 0) for i in range(10)]
    images[0].save(gif, save_all=True, append_images=images[1:], duration=500)
    frames = bad_apple.frames(gif)
    assert len(frames) == 4
    assert all(len(f.splitlines()) == bad_apple.ROWS for f in frames)
    assert len(f"```\n{frames[0]}\n```") <= 2000  # fits a discord message
