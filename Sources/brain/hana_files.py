"""Pictures for the HanaAgent brain: a document as pictures of its first pages, and a smaller copy of a picture too big to send as it is.

Nothing is opened on screen: LibreOffice and pdftoppm when this Mac has them, else Quick Look (first page only), exactly what the original brain did.
Copies live in a temporary folder that is gone when done.
"""

from __future__ import annotations

import base64
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

PAGES = 6               # a document goes to the model as its first pages
LIGHT_BYTES = 400_000   # a picture larger than this goes as a smaller JPEG copy

PAGE_EXT = {".pdf", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".rtf", ".odt", ".odp", ".ods",
            ".pages", ".numbers", ".key", ".txt"}
PICTURE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff", ".tif", ".heic"}
_PICTURE_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}


def page_pictures(path, first=1, count=PAGES):
    """A document as base64 JPEG pictures of its pages. Raises FileNotFoundError when the file is not there."""
    source = Path(path).expanduser()
    if not source.is_file():
        raise FileNotFoundError(str(path))
    tools = "%s:/opt/homebrew/bin:/usr/local/bin:/Applications/LibreOffice.app/Contents/MacOS" % os.environ.get("PATH", "")

    def run(*command):
        subprocess.run(command, capture_output=True, timeout=90, check=False)

    with tempfile.TemporaryDirectory(prefix="tako-pages-") as work:
        work = Path(work)
        pdf = source if source.suffix.lower() == ".pdf" else None
        soffice = shutil.which("soffice", path=tools)
        if not pdf and soffice:
            run(soffice, "--headless", "--norestore", "-env:UserInstallation=file://%s/profile" % work,
                "--convert-to", "pdf", "--outdir", str(work), str(source))
            pdf = next(work.glob("*.pdf"), None)
        poppler = shutil.which("pdftoppm", path=tools)
        pages = []
        if pdf and poppler:
            run(poppler, "-jpeg", "-r", "80", "-f", str(first), "-l", str(first + count - 1), str(pdf), str(work / "page"))
            pages = sorted(work.glob("page*.jpg"))
        else:  # Quick Look comes with every Mac, and shows the first page only.
            run("/usr/bin/qlmanage", "-t", "-s", "1200", "-o", str(work), str(source))
            for picture in sorted(work.glob("*.png")):
                out = picture.with_suffix(".jpg")
                run("/usr/bin/sips", "-s", "format", "jpeg", str(picture), "--out", str(out))
                pages.append(out)
        return [base64.b64encode(page.read_bytes()).decode("ascii")
                for page in pages[:count] if page.is_file() and page.stat().st_size > 0]


def _suffix_of(raw):
    """What kind of picture these bytes are, by their magic: sips reads the kind from the file name."""
    if raw[:2] == b"\xff\xd8":
        return ".jpg"
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return ".webp"
    if raw[4:8] == b"ftyp":
        return ".heic"
    if raw[:2] == b"BM":
        return ".bmp"
    if raw[:4] in (b"II*\x00", b"MM\x00*"):
        return ".tiff"
    return ""


def light_base64(data):
    """A base64 picture, smaller when it is too big to send as it is; unchanged when it is small or cannot be shrunk."""
    if not data:
        return data
    try:
        raw = base64.b64decode(data)
    except Exception:
        return data
    if len(raw) <= LIGHT_BYTES:
        return data
    suffix = _suffix_of(raw)
    if not suffix:
        return data
    with tempfile.TemporaryDirectory(prefix="tako-light-") as work:
        src, out = Path(work) / ("in" + suffix), Path(work) / "out.jpg"
        src.write_bytes(raw)
        try:
            done = subprocess.run(["/usr/bin/sips", "-Z", "1600", "-s", "format", "jpeg", "-s", "formatOptions", "80",
                                   str(src), "--out", str(out)], capture_output=True, timeout=30, check=False)
        except Exception:
            return data
        if done.returncode == 0 and out.is_file() and 0 < out.stat().st_size < len(raw):
            return base64.b64encode(out.read_bytes()).decode("ascii")
    return data


def image_attachment(path):
    """A picture file the owner dropped in, as an attachment: the file itself when it is a small JPEG/PNG, else a smaller JPEG copy."""
    source = Path(path).expanduser()
    suffix = source.suffix.lower()
    if suffix not in PICTURE_EXT or not source.is_file():
        return None
    try:
        raw = source.read_bytes()
    except OSError:
        return None
    if len(raw) <= LIGHT_BYTES and suffix in _PICTURE_MIME:
        return {"mimeType": _PICTURE_MIME[suffix], "data": base64.b64encode(raw).decode("ascii")}
    with tempfile.TemporaryDirectory(prefix="tako-light-") as work:
        out = Path(work) / "out.jpg"
        try:
            done = subprocess.run(["/usr/bin/sips", "-Z", "1600", "-s", "format", "jpeg", "-s", "formatOptions", "80",
                                   str(source), "--out", str(out)], capture_output=True, timeout=30, check=False)
        except Exception:
            done = None
        if done is not None and done.returncode == 0 and out.is_file() and out.stat().st_size > 0:
            return {"mimeType": "image/jpeg", "data": base64.b64encode(out.read_bytes()).decode("ascii")}
    if suffix in _PICTURE_MIME:
        return {"mimeType": _PICTURE_MIME[suffix], "data": base64.b64encode(raw).decode("ascii")}
    return None
