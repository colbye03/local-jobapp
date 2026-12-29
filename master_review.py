"""Review packet for the master résumés: what an approval would be signing off on. Read-only.

A master is approved by the user (application_agent.approve_template), never by this module. It only gathers the facts a
reviewer needs and finds what would make the approval unsafe: text that none of the user's own example résumés contain,
employment chronology, contact or credential lines that differ between masters, formatting that departs from the
shared standard, a page count other than two, and a missing authoritative GovCIO template. It writes nothing.

    python master_review.py                 # Markdown summary
    python master_review.py --json          # the full packet
    python master_review.py --render        # also render each master to count its pages
"""
import argparse
import json
from pathlib import Path
import re
import sys

import resume_engine as engine

TEMPLATE = "approved-govcio-template.docx"
EXAMPLES = "examples"


def _texts(path):
    return {engine.normalize(p.text) for p in engine.paragraphs(engine.read_document_xml(path)) if p.text.strip()}


def example_texts(directory):
    """{normalized text: [example file names]} for every paragraph in the user's supplied example résumés."""
    found = {}
    for path in sorted((Path(directory) / EXAMPLES).glob("*.docx")):
        try:
            for text in _texts(path):
                found.setdefault(text, []).append(path.name)
        except engine.EngineError:
            continue
    return found


def _fixed(parsed):
    """The lines no tailoring may touch: identity, chronology, credentials."""
    lines = {"name": parsed["name"].text.strip(), "contact": parsed["contact"].text.strip()}
    for key, entry in sorted(parsed["entries"].items()):
        lines[f"entry:{key}"] = entry["header"].text.strip()
    for role in ("earlier", "project", "certs"):
        if parsed.get(role) is not None:
            lines[role] = parsed[role].text.strip()
    return lines


def _variable(parsed):
    slots = {"headline": parsed["headline"], "summary": parsed["summary"]}
    for number, (label, skills) in enumerate(parsed["rows"], 1):
        slots[f"row{number}.label"], slots[f"row{number}.skills"] = label, skills
    for key, entry in sorted(parsed["entries"].items()):
        for number, para in enumerate(entry["bullets"], 1):
            slots[f"{key}.{number}"] = para
    return {slot: para.text.strip() for slot, para in slots.items() if para.text.strip()}


def _format_problems(path, standard):
    if not standard:
        return ["No shared format standard has been recorded yet."]
    required = standard.get("required") or {}
    mine = engine.format_standard([path])["examples"][0]
    problems = []
    for label, actual, wanted in (("margins", mine["margins"], required.get("margins_twips")),
                                  ("page size", mine["page"], required.get("page_twips")),
                                  ("body size", mine["body_half_points"], required.get("body_half_points")),
                                  ("expertise rows", mine["expertise_rows"], required.get("expertise_rows")),
                                  ("divider lines", mine["divider_lines"], required.get("divider_lines"))):
        if wanted is not None and actual != wanted:
            problems.append(f"{label} are {actual}, the standard is {wanted}")
    if required.get("font") and mine["fonts"] and mine["fonts"] != [required["font"]]:
        problems.append(f"fonts are {mine['fonts']}, the standard is {required['font']}")
    return problems


def _standard(directory):
    """The format masters are held to: the authoritative template when it can be read, else the derived standard."""
    template = directory / TEMPLATE
    if template.is_file():
        try:
            return engine.format_standard([template]), "the approved GovCIO template"
        except (OSError, engine.EngineError):
            pass
    path = directory / "format-standard.json"
    if path.is_file():
        return json.loads(path.read_text("utf-8")), "the standard derived from your examples (not authoritative)"
    return None, None


def _credentials(text):
    return [item.strip() for item in re.split(r"\s*[|;]\s*", text or "") if item.strip()]


def _difference(slot, values):
    """None when the masters agree. For credentials, a reorder is only noted; a missing or extra credential blocks."""
    if len({engine.normalize(value) for value in values.values()}) <= 1:
        return None
    if slot == "certs" and all(values.values()):
        sets = {track: {engine.normalize(item): item for item in _credentials(value)} for track, value in values.items()}
        union = {key: item for found in sets.values() for key, item in found.items()}
        if all(set(found) == set(union) for found in sets.values()):
            return {"line": slot, "kind": "order", "values": {track: "same credentials, different order"
                                                              for track in values}}
        return {"line": slot, "kind": "content", "values": {
            track: ("lacks " + "; ".join(item for key, item in union.items() if key not in found)) if set(found) != set(union)
            else "complete" for track, found in sets.items()}}
    return {"line": slot, "kind": "content", "values": {track: (value or "missing")[:120]
                                                       for track, value in values.items()}}


def review(directory=None, renderer=None):
    """The packet: one entry per master plus the cross-master checks and what blocks approval."""
    directory = Path(directory or engine.RESUME_DIRECTORY)
    status = engine.master_status(directory)
    sources = example_texts(directory)
    standard, reference = _standard(directory)
    masters, fixed = {}, {}
    for track, info in engine.TRACKS.items():
        path = directory / info["file"]
        entry = {"file": info["file"], "status": status.get(track, "NEEDED")}
        if not path.is_file():
            masters[track] = entry
            continue
        try:
            parsed = engine.layout(engine.read_document_xml(path))
        except engine.EngineError as exc:
            masters[track] = {**entry, "unreadable": str(exc)}
            continue
        variable, fixed[track] = _variable(parsed), _fixed(parsed)
        unsupported = [{"slot": slot, "text": text[:160]} for slot, text in variable.items()
                       if engine.normalize(text) not in sources]
        unsupported += [{"slot": slot, "text": text[:160]} for slot, text in fixed[track].items()
                        if engine.normalize(text) not in sources]
        entry.update(
            sha256=engine.sha256_file(path), slots=len(variable) + len(fixed[track]), unsupported=unsupported,
            format_problems=_format_problems(path, standard))
        if renderer is not None:
            try:
                entry["pages"] = renderer(str(path), None)["pages"]
            except (OSError, RuntimeError, ValueError, KeyError, engine.EngineError) as exc:
                entry["pages"] = None
                entry["render_error"] = f"{type(exc).__name__}: {exc}"[:200]
        masters[track] = entry
    differences = []
    for slot in sorted({key for lines in fixed.values() for key in lines}):
        found = _difference(slot, {track: lines.get(slot) for track, lines in fixed.items()})
        if found:
            differences.append(found)
    blocking = []
    if not (directory / TEMPLATE).is_file():
        blocking.append(f"The authoritative GovCIO template ({TEMPLATE}) has not been supplied.")
    for track, entry in masters.items():
        if entry["status"] == "NEEDED":
            blocking.append(f"{entry['file']} is missing.")
        if entry.get("unreadable"):
            blocking.append(f"{entry['file']} cannot be read: {entry['unreadable']}")
        if entry.get("unsupported"):
            blocking.append(f"{entry['file']}: {len(entry['unsupported'])} line(s) appear in none of your example résumés.")
        if entry.get("format_problems"):
            blocking.append(f"{entry['file']}: " + "; ".join(entry["format_problems"]))
        if "pages" in entry and entry["pages"] != engine.REQUIRED_PAGES:
            blocking.append(f"{entry['file']} renders to {entry['pages']} page(s), not {engine.REQUIRED_PAGES}.")
    conflicts = [item for item in differences if item["kind"] == "content"]
    if conflicts:
        blocking.append(f"{len(conflicts)} identity, chronology or credential line(s) differ between masters.")
    return {"masters": masters, "differences": differences, "blocking": blocking, "format_reference": reference,
            "template": "AVAILABLE" if (directory / TEMPLATE).is_file() else status.get("approved-template", "NEEDED"),
            "approval": "Approval is yours: review the lines above, then use Résumé studio / application agent to "
                        "approve each master and the template. Nothing here approves anything."}


def render(packet):
    lines = ["# Master résumé review", "", f"Authoritative template: **{packet['template']}**",
             f"Format compared with: {packet.get('format_reference') or 'nothing (no standard recorded)'}", ""]
    for track, entry in packet["masters"].items():
        lines.append(f"## {track} - {entry['file']} ({entry['status']})")
        if entry["status"] == "NEEDED":
            lines += ["", "Not present.", ""]
            continue
        lines += [f"- sha256 `{entry.get('sha256', '')[:16]}`, {entry.get('slots', 0)} lines checked, "
                  f"{len(entry.get('unsupported', []))} without a source in your examples"
                  + (f", {entry['pages']} page(s)" if entry.get("pages") else "")]
        lines += [f"  - not in any example, {item['slot']}: {item['text']}" for item in entry.get("unsupported", [])]
        lines += [f"  - format: {problem}" for problem in entry.get("format_problems", [])]
        lines.append("")
    lines += ["## Differences between masters", ""]
    lines += [f"- {item['line']}" + (" (order only, not blocking)" if item["kind"] == "order" else "") + ": "
              + "; ".join(f"{track}={value}" for track, value in item["values"].items())
              for item in packet["differences"]] or ["None: identity, chronology and credentials match."]
    lines += ["", "## Blocking approval", ""]
    lines += [f"- {item}" for item in packet["blocking"]] or ["Nothing found."]
    lines += ["", packet["approval"]]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--directory")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--render", action="store_true", help="render each master to count its pages")
    args = parser.parse_args(argv)
    try:
        packet = review(args.directory, engine.default_renderer if args.render else None)
    except (OSError, ValueError, engine.EngineError) as exc:
        print(f"Review failed: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(packet, indent=2, ensure_ascii=False) if args.json else render(packet))
    return 1 if packet["blocking"] else 0


if __name__ == "__main__":
    sys.exit(main())
