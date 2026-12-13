import os
import shutil
import tempfile
from pathlib import Path

from PIL import Image, ImageOps

from .vlm.backend import digest

FORMATS = {
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".png": "PNG",
    ".bmp": "BMP",
    ".webp": "WEBP",
    ".tif": "TIFF",
    ".tiff": "TIFF",
}


def check_paths(src, dst):
    if ".." in src.parts or ".." in dst.parts or ":" in dst.name:
        raise ValueError("unsafe path")
    if src.name != dst.name or not src.is_file() or src.is_symlink():
        raise ValueError("input must be a regular file and names must match")
    if (
        src.resolve().parent == dst.parent.resolve()
        or dst.is_symlink()
        or dst.exists()
        and (not dst.is_file() or dst.samefile(src) or dst.stat().st_nlink > 1)
    ):
        raise ValueError("unsafe destination")


def decode(src, limit):
    with Image.open(src) as im:
        if im.format != FORMATS.get(src.suffix.lower()):
            raise ValueError("FORMAT_MISMATCH")
        if im.width * im.height > limit:
            raise ValueError("PIXEL_LIMIT")
        if getattr(im, "n_frames", 1) != 1:
            raise ValueError("MULTIFRAME")
        editable = im.mode in ("RGB", "L") and "transparency" not in im.info
        if im.format == "PNG":
            with src.open("rb") as f:
                editable &= f.read(25)[24] == 8
        if im.format == "TIFF":
            editable &= all(n == 8 for n in im.tag_v2.get(258, (1,)))
        orientation = im.getexif().get(274, 1)
        original = im.size
        logical = ImageOps.exif_transpose(im)
        if orientation in (5, 6, 7, 8) and "dpi" in logical.info:
            logical.info["dpi"] = logical.info["dpi"][::-1]
        return (
            logical,
            editable,
            {
                "original": original,
                "orientation": orientation,
                "logical": logical.size,
                "format": im.format,
            },
        )


def preview(image, side):
    small = image.convert("RGB")
    small.thumbnail((side, side), Image.Resampling.LANCZOS)
    small.info.clear()
    return small


def render(image, decision):
    result = image.crop(decision.box_px)
    angle = decision.rotation_clockwise
    if angle:
        result = result.transpose(
            {
                90: Image.Transpose.ROTATE_270,
                180: Image.Transpose.ROTATE_180,
                270: Image.Transpose.ROTATE_90,
            }[angle]
        )
    return result


def encode(image, dest, fmt, decision, quality, rendered=None, swaps=None):
    result = rendered if rendered is not None else render(image, decision)
    if swaps is None:
        swaps = decision.rotation_clockwise in (90, 270)
    options = {}
    if fmt == "JPEG":
        options.update(quality=quality, subsampling=0)
    if fmt == "WEBP":
        options["lossless"] = True
    if "icc_profile" in image.info:
        options["icc_profile"] = image.info["icc_profile"]
    if "dpi" in image.info:
        dpi = image.info["dpi"]
        options["dpi"] = dpi[::-1] if swaps else dpi
    if fmt in ("JPEG", "PNG", "WEBP", "TIFF"):
        exif = Image.Exif()
        exif[274] = 1
        options["exif"] = exif.tobytes()
    result.info.clear()
    result.save(dest, fmt, **options)
    return result.size


def commit(
    src,
    dst,
    source_hash,
    image,
    decision,
    cfg,
    prepared,
    rendered=None,
    swaps=None,
    check=lambda: None,
    reserved=None,
):
    check_paths(src, dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    edited = decision.status in ("edited", "manual_edited")
    fmt = FORMATS[src.suffix.lower()]
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=dst.parent, prefix=".sic-", suffix=dst.suffix, delete=False
        ) as out:
            tmp = Path(out.name)
            if reserved:
                reserved(tmp)
            if edited:
                size = encode(
                    image, out, fmt, decision, cfg["geometry"]["jpeg_quality"], rendered, swaps
                )
            else:
                with src.open("rb") as inp:
                    shutil.copyfileobj(inp, out)
            out.flush()
            os.fsync(out.fileno())
        with Image.open(tmp) as verified:
            verified.load()
            if (
                verified.format != fmt
                or edited
                and (verified.size != size or verified.mode != image.mode)
            ):
                raise ValueError("OUTPUT_VALIDATION")
        expected = digest(tmp)
        if not edited and expected != source_hash:
            raise ValueError("COPY_MISMATCH")
        check()
        prepared(tmp, expected)
        check_paths(src, dst)
        if digest(src) != source_hash:
            raise ValueError("SOURCE_CHANGED")
        check()
        if cfg["batch"]["existing_output"] == "skip":
            tmp.rename(dst)  # Windows refuses an existing destination
        else:
            os.replace(tmp, dst)
        return expected
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
