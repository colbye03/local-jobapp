"""Render a DOCX to PDF with LibreOffice and count its pages."""

import glob
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

RENDER_TIMEOUT = 150


class RenderUnavailable(RuntimeError):
    pass


def find_soffice():
    configured = os.environ.get("NORTHSTAR_SOFFICE", "")
    candidates = [configured, *glob.glob("/mnt/c/Users/*/northstar-tools/lo/program/soffice.exe"),
                  shutil.which("soffice") or "", shutil.which("libreoffice") or ""]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    raise RenderUnavailable("LibreOffice was not found; set NORTHSTAR_SOFFICE to enable page validation.")


def _native(path, soffice):
    if soffice.lower().endswith(".exe"):
        return subprocess.run(["wslpath", "-w", str(path)], capture_output=True, text=True, check=True).stdout.strip()
    return str(path)


def _scratch_root(soffice):
    if soffice.lower().endswith(".exe"):
        match = Path(soffice).parents[2]
        return match / "render"
    return Path(tempfile.gettempdir()) / "northstar-render"


def count_pages(pdf_path):
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise RenderUnavailable("Install pypdf to count rendered pages.") from exc
    return len(PdfReader(str(pdf_path)).pages)


def render(docx_path, keep_pdf=None):
    """Return {'pages': int, 'renderer': str}; optionally copy the PDF to keep_pdf."""
    import fcntl

    soffice = find_soffice()
    root = _scratch_root(soffice)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(root / ".render.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with tempfile.TemporaryDirectory(prefix="job-", dir=root) as directory:
            work = Path(directory)
            source = work / "resume.docx"
            shutil.copyfile(docx_path, source)
            profile = (root / "profile")
            profile_url = "file:///" + _native(profile, soffice).replace("\\", "/").lstrip("/")
            if not soffice.lower().endswith(".exe"):
                profile_url = "file://" + str(profile)
            result = subprocess.run(
                [soffice, f"-env:UserInstallation={profile_url}", "--headless", "--norestore",
                 "--convert-to", "pdf", "--outdir", _native(work, soffice), _native(source, soffice)],
                capture_output=True, text=True, timeout=RENDER_TIMEOUT,
            )
            pdf = work / "resume.pdf"
            if result.returncode or not pdf.is_file():
                raise RuntimeError("LibreOffice could not render the document: " + (result.stderr or result.stdout)[-300:])
            pages = count_pages(pdf)
            if keep_pdf:
                Path(keep_pdf).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(pdf, keep_pdf)
                os.chmod(keep_pdf, 0o600)
    return {"pages": pages, "renderer": "LibreOffice"}
