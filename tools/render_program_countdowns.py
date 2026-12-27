"""Rebuild the silent, one-second-per-digit HFA countdown clips with Pillow and PyAV.

The generated MP4s ship with the dashboard. The HDU needs no encoders, fonts or
additional Python packages. This is an optional authoring tool, never an app hook.
"""

from __future__ import annotations

import argparse
from functools import lru_cache
from pathlib import Path

import av
from PIL import Image, ImageDraw, ImageFont


OUT = Path(__file__).resolve().parents[1] / "frontend" / "public" / "program-media"
FPS = 24
WIDTH, HEIGHT = 960, 320


def render(font_path: str) -> None:
    font = ImageFont.truetype(font_path, 342)
    base = Image.new("RGB", (WIDTH * 2, HEIGHT * 2), "#062F2D")
    draw = ImageDraw.Draw(base)
    for y in range(HEIGHT * 2):
        light = 1 - abs(y - HEIGHT) / HEIGHT
        draw.line((0, y, WIDTH * 2, y), fill=(7, int(52 + 22 * light), int(49 + 19 * light)))
    ring = (WIDTH - 278, HEIGHT - 278, WIDTH + 278, HEIGHT + 278)
    draw.ellipse(ring, outline="#407367", width=9)
    for x in [WIDTH - 386, WIDTH + 386]:
        draw.polygon([(x, HEIGHT - 14), (x + 10, HEIGHT), (x, HEIGHT + 14), (x - 10, HEIGHT)], "#F7DDA7")
        start, end = sorted((x, x + (220 if x > WIDTH else -220)))
        draw.line((start, HEIGHT, end, HEIGHT), fill="#BC9C66", width=3)

    @lru_cache(maxsize=10)
    def digit(number: int) -> Image.Image:
        card = base.copy()
        canvas = ImageDraw.Draw(card)
        text = str(number)
        left, top, right, bottom = canvas.textbbox((0, 0), text, font=font)
        canvas.text((WIDTH - (right + left) / 2, HEIGHT - (bottom + top) / 2), text, font=font, fill="#FFF8E9")
        return card

    for seconds in range(1, 11):
        path = OUT / f"hotel_p2_countdown_{seconds}" / "emoticon.mp4"
        path.parent.mkdir(parents=True, exist_ok=True)
        with av.open(str(path), "w", options={"movflags": "+faststart"}) as output:
            stream = output.add_stream("libx264", rate=FPS, options={"crf": "18", "preset": "fast"})
            stream.width, stream.height, stream.pix_fmt = WIDTH, HEIGHT, "yuv420p"
            stream.gop_size = FPS
            for frame_index in range(seconds * FPS):
                frame = digit(seconds - frame_index // FPS).copy()
                arc = 360 * (1 - frame_index / (seconds * FPS))
                ImageDraw.Draw(frame).arc(ring, -90, arc - 90, "#F8D490", width=10)
                image = frame.resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS)
                for packet in stream.encode(av.VideoFrame.from_image(image)):
                    output.mux(packet)
            for packet in stream.encode():
                output.mux(packet)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--font", default="DejaVuSans-Bold.ttf")
    render(parser.parse_args().font)
