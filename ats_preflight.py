"""Read-only DOCX checks for common ATS extraction risks."""

from xml.etree import ElementTree
import re
import zipfile

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def inspect(path, greenhouse_limit_mb=None):
    flags = []
    if path.is_symlink():
        raise ValueError("Symbolic links are not checked.")
    size = path.stat().st_size
    if greenhouse_limit_mb and size > greenhouse_limit_mb * 1_000_000:
        flags.append(f"Over Greenhouse's documented {greenhouse_limit_mb:g} MB parsing limit.")
    with zipfile.ZipFile(path) as package:
        names = package.namelist()
        parts = ["word/document.xml", *(name for name in names if re.fullmatch(r"word/(?:header|footer)\d+\.xml", name))]
        if len(parts) > 32 or sum(package.getinfo(name).file_size for name in parts) > 4_000_000:
            raise ValueError("Document text parts exceed the preflight size limit.")
        body, *headers = [ElementTree.fromstring(package.read(name)) for name in parts]
    content = body.find(W + "body")
    if content is None:
        raise ValueError("Word body is missing.")
    words = sum(len(" ".join(node.text or "" for node in paragraph.iter(W + "t")).split())
                for paragraph in content.iter(W + "p"))
    if not words:
        flags.append("No extractable text in the Word body.")
    if any(header.find(".//" + W + "t") is not None for header in headers):
        flags.append("Header/footer text: check name and contact details in the ATS preview.")
    if content.find(".//" + W + "tbl") is not None:
        flags.append("Tables: verify field order in the ATS preview, including any expertise rows.")
    if any(int(node.get(W + "num", "1")) > 1 or len(node.findall(W + "col")) > 1
           for node in content.iter(W + "cols")):
        flags.append("Multi-column section: extraction order may vary by parser.")
    if any(content.find(".//" + W + name) is not None for name in ("drawing", "pict", "txbxContent")):
        flags.append("Images, drawings or text boxes: confirm key facts also appear as ordinary text.")
    return {"name": path.name, "words": words, "flags": flags}


def inventory(directory, greenhouse_limit_mb=None):
    result = []
    for path in sorted(directory.glob("*.docx")):
        if path.name == "approved-govcio-template.docx":
            continue
        try:
            result.append(inspect(path, greenhouse_limit_mb))
        except (OSError, ValueError, KeyError, zipfile.BadZipFile, ElementTree.ParseError) as exc:
            result.append({"name": path.name, "words": None, "flags": [f"Preflight unavailable: {type(exc).__name__}."]})
    return result
