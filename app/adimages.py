"""Fit uploaded ad images (PNG, JPEG, WebP, GIF, animated GIF/WebP) to the ad slots around the avatar.

Every ad is re-encoded to WebP at a fixed size per side, so any upload fits its slot:
  top / bottom: 1600 x 200 (a wide banner)      left / right: 400 x 1200 (a tall banner)
The image is scaled to fit inside the slot without cropping; the leftover space is filled with a blurred, darkened
copy of the same image, so no plain bars show. Animated GIFs stay animated (as animated WebP).
Re-encoding also means nothing but a plain image is ever served from an upload.
"""
from __future__ import annotations

import io
from dataclasses import dataclass

from PIL import Image, ImageFilter, ImageOps, ImageSequence

SLOT_SIZES = {"top": (1600, 200), "bottom": (1600, 200), "left": (400, 1200), "right": (400, 1200)}
MAX_FRAMES = 300
MAX_INPUT_PIXELS = 40_000_000           # refuse decompression bombs
ALLOWED_FORMATS = {"PNG", "JPEG", "MPO", "WEBP", "GIF"}

Image.MAX_IMAGE_PIXELS = MAX_INPUT_PIXELS


class AdImageError(ValueError):
    pass


@dataclass
class FittedAd:
    data: bytes
    width: int
    height: int
    animated: bool
    frames: int


def _fit_frame(frame: Image.Image, size: tuple[int, int]) -> Image.Image:
    frame = frame.convert("RGBA")
    w, h = size
    # Background: the same image covering the slot, blurred and darkened
    bg = ImageOps.fit(frame, size, method=Image.Resampling.BILINEAR)
    bg = bg.filter(ImageFilter.GaussianBlur(radius=max(w, h) / 40))
    shade = Image.new("RGBA", size, (0, 0, 0, 110))
    bg = Image.alpha_composite(bg, shade)
    # Foreground: the whole image, scaled to fit
    fg = ImageOps.contain(frame, size, method=Image.Resampling.LANCZOS)
    out = bg.copy()
    out.alpha_composite(fg, ((w - fg.width) // 2, (h - fg.height) // 2))
    return out.convert("RGB")


def fit_ad_image(raw: bytes, side: str) -> FittedAd:
    if side not in SLOT_SIZES:
        raise AdImageError("Unknown side")
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()
    except Image.DecompressionBombError as exc:
        raise AdImageError("The image is too large. Use one under 40 megapixels.") from exc
    except Exception as exc:  # noqa: BLE001 - any decoding problem means it isn't a usable image
        raise AdImageError("That file isn't an image we can read. Use PNG, JPEG, WebP or GIF.") from exc
    if img.format not in ALLOWED_FORMATS:
        raise AdImageError("Use a PNG, JPEG, WebP or GIF image.")
    size = SLOT_SIZES[side]
    animated = bool(getattr(img, "is_animated", False)) and getattr(img, "n_frames", 1) > 1
    buf = io.BytesIO()
    if animated:
        frames, durations = [], []
        for i, frame in enumerate(ImageSequence.Iterator(img)):
            if i >= MAX_FRAMES:
                break
            frames.append(_fit_frame(frame, size))
            durations.append(max(20, int(frame.info.get("duration", img.info.get("duration", 100)) or 100)))
        frames[0].save(buf, "WEBP", save_all=True, append_images=frames[1:], duration=durations,
                       loop=0, quality=80, method=4)
        count = len(frames)
    else:
        img = ImageOps.exif_transpose(img)
        _fit_frame(img, size).save(buf, "WEBP", quality=85, method=4)
        count = 1
    return FittedAd(data=buf.getvalue(), width=size[0], height=size[1], animated=animated, frames=count)
