# Recognizes a single local image and maps detected text to oriented image coordinates.

from io import BytesIO

from PIL import Image, ImageOps
from numpy import asarray

from .parsing import InvalidDocument, Section
from .pdf_parsing import _reading_order, recognize_blocks
from .settings import Settings


def parse_image(data: bytes, settings: Settings) -> list[Section]:
    """Read one PNG/JPEG frame and preserve normalized coordinates after EXIF orientation."""
    try:
        with Image.open(BytesIO(data)) as image:
            if image.format not in {"PNG", "JPEG"} or getattr(image, "n_frames", 1) != 1:
                raise InvalidDocument("invalid_image")
            if image.width * image.height > settings.image_max_pixels:
                raise InvalidDocument("image_pixel_limit")
            with ImageOps.exif_transpose(image) as oriented:
                with oriented.convert("RGBA") as rgba:
                    with Image.new("RGBA", rgba.size, "white") as backdrop:
                        rgb = Image.alpha_composite(backdrop, rgba).convert("RGB")
                        with rgb:
                            # RapidOCR uses BGR arrays.
                            blocks = recognize_blocks(asarray(rgb)[:, :, ::-1].copy(), settings, "image_ocr_failed")
    except (OSError, Image.DecompressionBombError) as exc:
        raise InvalidDocument("invalid_image") from exc
    sections = [
        Section(block.text, None, ordinal, {
            "source_type": "image_ocr", "block_id": f"image-{ordinal}", "frame": 1,
            "bbox": block.bbox, "ocr_confidence": block.confidence,
        })
        for ordinal, block in enumerate(_reading_order(blocks), 1)
    ]
    if not sections:
        raise InvalidDocument("image_no_readable_text")
    if len(sections) > settings.max_chunks:
        raise InvalidDocument("too_many_chunks")
    return sections
