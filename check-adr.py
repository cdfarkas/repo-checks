#!/usr/bin/env python3
"""Check the decision records (ADRs) of a repository and that its living docs follow them.

Usage: check-adr.py [<base-ref>] | --self-test      (e.g. origin/main; none = rules 1 to 5 only)

Run it from the repository root.

  1. a file is named NNNN-short-title.md, numbers are unique and without gaps from 0000, and the
     first line is "# ADR NNNN — title"
  2. it has the sections Status, Context, Decision and Consequences, once each
  3. its Status section is one line: "Proposed", "Accepted (YYYY-MM-DD).",
     "Superseded by ADR NNNN (YYYY-MM-DD)." or "<Other> (YYYY-MM-DD)." for another configured status
  4. a superseding ADR exists, is newer, is accepted or itself superseded, and cites the one it
     replaces
  5. an accepted ADR is cited in a living doc, and an ADR cited there exists and is accepted
  6. with <base-ref> (from the merge base with HEAD to the working tree): an ADR accepted on the
     base is not deleted or renamed, and only its Status section may change, to "Superseded by"
     or another configured status; an ADR in any other status but Proposed does not change at all

The template, ADR 0000, is exempt from rules 3 to 6. Without the ADR folder, rules 1 to 5 pass.

With legacy_before set, the ADRs numbered below it predate the rules: rules 1 to 5 skip them (their
number comes from the first four digits of the file name), a living doc may cite them whatever their
status, and the numbers from legacy_before up run without gaps. Rule 6 still applies: a legacy ADR
on the base is not deleted or renamed, only its Status section may change, and no new file is
numbered below legacy_before.

Config, optional, in .github/adr-check.json (every key optional, these are the defaults):
  {"adr_dir": "docs/adr",
   "living_docs": ["CLAUDE.md", "README.md", "agents/README.md", "docs/how-these-skills-are-built.md"],
   "statuses": ["Proposed", "Accepted", "Superseded"],
   "legacy_before": 0}
Paths stay inside the repository (relative, no "..") and each living doc must exist. Only regular
.md files of the ADR folder are read. A status other than these three is a retired one, like "Deprecated".

Exit codes: 0 ok, 1 a rule is broken or a file cannot be read, 2 bad usage, config or base ref.
"""
from __future__ import annotations

import contextlib
import datetime
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

CONFIG = ".github/adr-check.json"
DEFAULTS = {
    "adr_dir": "docs/adr",
    "living_docs": ["CLAUDE.md", "README.md", "agents/README.md", "docs/how-these-skills-are-built.md"],
    "statuses": ["Proposed", "Accepted", "Superseded"],
    "legacy_before": 0,
}
TEMPLATE = "0000"
SECTIONS = ("Status", "Context", "Decision", "Consequences")
NAME = re.compile(r"([0-9]{4})-[a-z0-9]+(?:-[a-z0-9]+)*\.md")
NUMBER = re.compile(r"[0-9]{4}(?![0-9])")
CITATION = re.compile(r"\bADR[ -](\d{4})\b")


def status_pattern(statuses: list[str]) -> re.Pattern[str]:
    dated = [re.escape(s) for s in statuses if s not in ("Proposed", "Superseded")]
    if "Superseded" in statuses:
        dated.append("Superseded by ADR (?P<by>[0-9]{4})")
    alternatives = ["Proposed"] if "Proposed" in statuses else []
    if dated:
        alternatives.append(rf"(?:{'|'.join(dated)}) \((?P<date>[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}})\)\.")
    return re.compile("|".join(alternatives))


STATUS = status_pattern(DEFAULTS["statuses"])


def load_config(path: str = CONFIG) -> dict:
    """The defaults, overridden by the config file when there is one. Raises ValueError if it is invalid."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return dict(DEFAULTS)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValueError(f"{path}: {e}") from e
    if not isinstance(raw, dict) or set(raw) - set(DEFAULTS):
        raise ValueError(f"{path}: must be an object with only the keys {', '.join(DEFAULTS)}")
    config = {**DEFAULTS, **raw}
    if not isinstance(config["adr_dir"], str) or not config["adr_dir"]:
        raise ValueError(f"{path}: adr_dir must be a folder path")
    if not isinstance(config["living_docs"], list) or not all(isinstance(d, str) and d for d in config["living_docs"]):
        raise ValueError(f"{path}: living_docs must be a list of file paths")
    statuses = config["statuses"]
    if not isinstance(statuses, list) or "Accepted" not in statuses or not all(isinstance(s, str) and re.fullmatch("[A-Z][a-z]+", s) for s in statuses):
        raise ValueError(f'{path}: statuses must be a list of capitalised words that holds "Accepted"')
    if type(config["legacy_before"]) is not int or config["legacy_before"] < 0:
        raise ValueError(f"{path}: legacy_before must be an ADR number, a whole number (0 for none)")
    for entry in [config["adr_dir"], *config["living_docs"]]:
        if not inside_repo(entry):
            raise ValueError(f"{path}: {entry!r} must be a relative path inside the repository, without '..'")
    return config


def inside_repo(path: str) -> bool:
    root = Path.cwd().resolve()
    return not Path(path).is_absolute() and ".." not in Path(path).parts and (root / path).resolve().is_relative_to(root)


def is_legacy(name: str, legacy_before: int) -> bool:
    return bool(NUMBER.match(name)) and int(name[:4]) < legacy_before


def git(*args: str) -> str:
    return subprocess.run(["git", "-c", "core.quotepath=off", *args], check=True, capture_output=True, encoding="utf-8", errors="replace").stdout


def to_lines(text: str) -> list[str]:
    return text.replace("\r\n", "\n").split("\n")


def split_status(text: str) -> tuple[str, list[str]]:
    """The lines of the Status section that are not blank, joined, and the lines outside it."""
    lines = to_lines(text)
    if "## Status" not in lines:
        return "", lines
    start = lines.index("## Status") + 1
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("## ")), len(lines))
    return "\n".join(line for line in lines[start:end] if line.strip()), lines[:start] + lines[end:]


def valid_status(status: str, pattern: re.Pattern[str]) -> bool:
    m = pattern.fullmatch(status)
    if not m:
        return False
    date = m.groupdict().get("date")
    try:
        return not date or bool(datetime.date.fromisoformat(date))
    except ValueError:
        return False


def settled(status: str, pattern: re.Pattern[str]) -> bool:
    """Accepted, superseded or retired: anything valid but Proposed."""
    return status != "Proposed" and valid_status(status, pattern)


def check_adrs(files: dict[str, str], living: dict[str, str], pattern: re.Pattern[str] = STATUS, adr_dir: str = DEFAULTS["adr_dir"],
               legacy_before: int = 0) -> list[str]:
    """Rules 1 to 5."""
    errors: list[str] = []
    adrs: dict[str, tuple[str, str]] = {}
    legacy = {name[:4] for name in files if is_legacy(name, legacy_before)}
    for name, text in sorted(files.items()):
        if is_legacy(name, legacy_before):
            continue
        named = NAME.fullmatch(name)
        if not named:
            errors.append(f"{name}: the name must be NNNN-short-title.md")
            continue
        number, lines = named[1], to_lines(text)
        if number in adrs:
            errors.append(f"{name}: number {number} is already used")
        if not re.fullmatch(rf"# ADR {number} — \S.*", lines[0]):
            errors.append(f'{name}: the first line must be "# ADR {number} — title"')
        for section in SECTIONS:
            if lines.count(f"## {section}") != 1:
                errors.append(f"{name}: section {section} must be there once")
        status = split_status(text)[0]
        if number != TEMPLATE and not valid_status(status, pattern):
            errors.append(f"{name}: invalid status {status!r}")
        adrs[number] = (name, status)

    if sorted(adrs) != [f"{i:04}" for i in range(legacy_before, legacy_before + len(adrs))] or not (adrs or legacy):
        errors.append(f"{adr_dir}: numbers must run from {legacy_before:04} without gaps, found: {', '.join(sorted(adrs)) or 'none'}")
    if legacy_before and f"{legacy_before - 1:04}" not in legacy:
        errors.append(f"{CONFIG}: legacy_before is {legacy_before}, but ADR {legacy_before - 1:04} does not exist")

    cited = {number for text in living.values() for number in CITATION.findall(text)}
    for number, (name, status) in adrs.items():
        if number == TEMPLATE:
            continue
        if status.startswith("Accepted") and number not in cited:
            errors.append(f"{name}: accepted but cited in no living doc ({', '.join(living)})")
        m = pattern.fullmatch(status)
        by = m.groupdict().get("by") if m else None
        if not by:
            continue
        if by not in adrs:
            errors.append(f"{name}: superseding ADR {by} does not exist")
        elif by <= number:
            errors.append(f"{name}: superseding ADR {by} is not newer")
        else:
            by_name, by_status = adrs[by]
            if not by_status.startswith(("Accepted", "Superseded by")):
                errors.append(f"{name}: superseding ADR {by} is neither accepted nor superseded")
            if number not in CITATION.findall(files[by_name]):
                errors.append(f"{by_name}: must cite ADR {number}, which it supersedes")

    for doc, text in living.items():
        for number in sorted(set(CITATION.findall(text)) - {TEMPLATE} - legacy):
            if number not in adrs:
                errors.append(f"{doc}: cites ADR {number}, which does not exist")
            elif not adrs[number][1].startswith("Accepted"):
                errors.append(f"{doc}: cites ADR {number}, which is not accepted")
    return errors


def check_base(base: dict[str, str], files: dict[str, str], pattern: re.Pattern[str] = STATUS, legacy_before: int = 0) -> list[str]:
    """Rule 6."""
    errors: list[str] = []
    for name in sorted(set(files) - set(base)):
        if is_legacy(name, legacy_before) and not name.startswith(TEMPLATE):
            errors.append(f"{name}: new, it cannot be numbered below legacy_before {legacy_before}")
    for name, before in sorted(base.items()):
        status, body = split_status(before)
        old = is_legacy(name, legacy_before)
        if name.startswith(TEMPLATE) or not (old or settled(status, pattern)):
            continue
        if name not in files:
            errors.append(f"{name}: {'legacy' if old else 'settled'} on the base{'' if old else ' (not Proposed)'}, it cannot be deleted or renamed")
            continue
        new_status, new_body = split_status(files[name])
        if old:
            if new_body != body:
                errors.append(f"{name}: legacy on the base, nothing outside its Status section can change")
            continue
        if not status.startswith("Accepted"):
            if to_lines(files[name]) != to_lines(before):
                errors.append(f"{name}: {status.split(' (')[0]} on the base, it cannot change")
            continue
        if new_body != body:
            errors.append(f"{name}: accepted on the base, nothing outside its Status section can change")
        if new_status != status and (new_status.startswith("Accepted") or not settled(new_status, pattern)):
            errors.append(f"{name}: accepted on the base, its status can only become superseded or retired, not {new_status!r}")
    return errors


def read_base(ref: str, adr_dir: str) -> dict[str, str]:
    mb = git("merge-base", ref, "HEAD").strip()
    paths = [p for p in git("ls-tree", "-z", "--name-only", mb, "--", f"{adr_dir}/").split("\0") if p]
    return {Path(p).name: git("show", f"{mb}:{p}") for p in paths}


def self_test() -> int:
    def adr(number: str, status: str, context: str = "c") -> str:
        return f"# ADR {number} — T\n\n## Status\n\n{status}\n\n## Context\n\n{context}\n\n## Decision\n\nd\n\n## Consequences\n\ne\n"

    failures: list[str] = []

    def expect(label: str, errors: list[str], message: str | None = None) -> None:
        if not (errors == [] if message is None else len(errors) == 1 and message in errors[0]):
            failures.append(f"{label}: expected {message or 'no error'!r}, got {errors}")

    def check(label: str, message: str | None, files: dict[str, str], living: str = "", pattern: re.Pattern[str] = STATUS, legacy: int = 0) -> None:
        expect(label, check_adrs({"0000-template.md": adr("0000", "Any"), **files}, {"CLAUDE.md": living}, pattern, legacy_before=legacy), message)

    a, b = "0001-a.md", "0002-b.md"
    proposed, accepted = adr("0001", "Proposed"), adr("0001", "Accepted (2026-11-25).")
    superseded = adr("0001", "Superseded by ADR 0002 (2026-11-26).")
    deprecated = adr("0001", "Deprecated (2026-11-26).")
    newer = adr("0002", "Accepted (2026-11-26).", "Replaces ADR 0001.")
    with_deprecated = status_pattern(["Proposed", "Accepted", "Superseded", "Deprecated"])

    check("1-2-3 ok", None, {a: proposed})
    check("1-2-3 ok with CRLF", None, {a: accepted.replace("\n", "\r\n")}, "ADR 0001")
    check("1 name", "name must be", {"note.md": proposed})
    check("1 duplicate", "number 0001 is already used", {a: proposed, "0001-b.md": proposed})
    check("1 gap", "without gaps, found: 0000, 0002", {b: adr("0002", "Proposed")})
    expect("1 empty folder", check_adrs({}, {}), "without gaps, found: none")
    check("1 first line", 'first line must be "# ADR 0001', {a: adr("0002", "Proposed")})
    check("1 template first line", 'first line must be "# ADR 0000', {"0000-template.md": adr("0001", "Any")})
    check("2 missing section", "section Decision must be there once", {a: proposed.replace("## Decision", "## Choice")})
    check("2 section twice", "section Status must be there once", {a: proposed + "\n## Status\n\nProposed\n"})
    check("2 template section", "section Context must be there once", {"0000-template.md": adr("0000", "Any").replace("## Context", "")})
    check("3 unknown", "invalid status 'Deprecated (2026-11-25).'", {a: adr("0001", "Deprecated (2026-11-25).")})
    check("3 no date", "invalid status 'Accepted'", {a: adr("0001", "Accepted")}, "ADR 0001")
    check("3 no such date", "invalid status 'Accepted (2026-13-01).'", {a: adr("0001", "Accepted (2026-13-01).")}, "ADR 0001")
    check("3 two lines", r"invalid status 'Proposed\nMore.'", {a: adr("0001", "Proposed\n\nMore.")})
    check("3 empty", "invalid status ''", {a: adr("0001", "")})
    check("3 configured retired status", None, {a: deprecated}, "", with_deprecated)
    check("3 retired status without date", "invalid status 'Deprecated'", {a: adr("0001", "Deprecated")}, "", with_deprecated)
    check("3 proposed not configured", "invalid status 'Proposed'", {a: proposed}, "", status_pattern(["Accepted"]))
    check("3 superseded not configured", "invalid status 'Superseded", {a: superseded, b: newer}, "ADR 0002", status_pattern(["Accepted"]))

    check("4 ok", None, {a: superseded, b: newer}, "ADR 0002")
    chain = {a: superseded, b: newer.replace("Accepted (2026-11-26).", "Superseded by ADR 0003 (2026-11-27)."),
             "0003-c.md": adr("0003", "Accepted (2026-11-27).", "Replaces ADR-0002.")}
    check("4 ok chain", None, chain, "ADR 0003")
    check("4 missing", "superseding ADR 0002 does not exist", {a: superseded})
    check("4 not newer", "superseding ADR 0001 is not newer", {a: adr("0001", "Superseded by ADR 0001 (2026-11-26).")})
    check("4 proposed", "ADR 0002 is neither accepted nor superseded", {a: superseded, b: adr("0002", "Proposed", "ADR 0001")})
    check("4 not cited", "must cite ADR 0001", {a: superseded, b: adr("0002", "Accepted (2026-11-26).")}, "ADR 0002")

    check("5 ok", None, {a: accepted}, "ADR-0001, ADR NNNN and ADR 0000")
    check("5 ok template", None, {"0000-template.md": adr("0000", "Accepted (2026-11-25).")})
    check("5 not cited", "cited in no living doc", {a: accepted}, "ADR 00012")
    check("5 cites a missing one", "cites ADR 0007, which does not exist", {a: accepted}, "ADR 0001 ADR 0007")
    check("5 cites a proposed one", "cites ADR 0001, which is not accepted", {a: proposed}, "ADR 0001")
    check("5 cites a superseded one", "cites ADR 0001, which is not accepted", {a: superseded, b: newer}, "ADR 0001 ADR 0002")
    check("5 cites a retired one", "cites ADR 0001, which is not accepted", {a: deprecated}, "ADR 0001", with_deprecated)

    free = adr("0001", "Proposed — amended in part by ADR 0002.")
    check("legacy free-text status", None, {a: free}, "", legacy=2)
    check("legacy no title nor sections", None, {"0001_Old Notes.md": "free text\n"}, "", legacy=2)
    check("legacy accepted not cited", None, {a: accepted}, "", legacy=2)
    check("legacy cited whatever its status", None, {a: proposed, b: adr("0002", "Proposed")}, "ADR 0001", legacy=2)
    check("legacy superseded cited", None, {a: superseded, b: newer}, "ADR 0001 ADR 0002", legacy=2)
    check("legacy gap allowed, missing one cited", "cites ADR 0001, which does not exist", {b: free.replace("0001", "0002")}, "ADR 0001", legacy=3)
    check("legacy cutoff bad status", "0002-b.md: invalid status 'Accepted'", {a: free, b: adr("0002", "Accepted")}, "ADR 0002", legacy=2)
    check("legacy superseded by an uncited new one", "0002-b.md: accepted but cited in no living doc", {a: superseded, b: newer}, "", legacy=2)
    check("legacy gap after the cutoff", "must run from 0002 without gaps, found: 0003", {a: free, "0003-c.md": adr("0003", "Proposed")}, "", legacy=2)
    check("legacy cutoff past the last ADR", "legacy_before is 3, but ADR 0002 does not exist", {a: free}, "", legacy=3)

    def change(label: str, message: str | None, before: str, files: dict[str, str], pattern: re.Pattern[str] = STATUS, legacy: int = 0) -> None:
        expect(label, check_base({"0000-template.md": accepted, a: before}, files, pattern, legacy), message)

    change("6 ok unchanged with CRLF", None, accepted, {a: accepted.replace("\n", "\r\n")})
    change("6 ok superseded", None, accepted, {a: superseded, b: newer})
    change("6 ok superseded unchanged", None, superseded, {a: superseded.replace("\n", "\r\n")})
    change("6 ok proposed accepted", None, proposed, {a: accepted})
    change("6 ok proposed deleted", None, proposed, {})
    change("6 ok retired", None, accepted, {a: deprecated}, with_deprecated)
    change("6 deleted", "0001-a.md: settled on the base (not Proposed), it cannot be deleted or renamed", accepted, {})
    change("6 renamed", "0001-a.md: settled on the base (not Proposed), it cannot be deleted or renamed", accepted, {"0001-b.md": accepted})
    change("6 body edited", "nothing outside its Status section can change", accepted, {a: accepted.replace("\nd\n", "\nother\n")})
    change("6 superseded and body edited", "nothing outside its Status section can change", accepted, {a: superseded + "more\n"})
    change("6 date changed", "not 'Accepted (2026-11-30).'", accepted, {a: adr("0001", "Accepted (2026-11-30).")})
    change("6 back to proposed", "not 'Proposed'", accepted, {a: proposed})
    change("6 retired not configured", "not 'Deprecated (2026-11-26).'", accepted, {a: deprecated})
    change("6 superseded then edited", "Superseded by ADR 0002 on the base, it cannot change", superseded, {a: superseded + "more\n"})
    change("6 superseded then accepted", "it cannot change", superseded, {a: accepted})
    change("6 superseded then deleted", "cannot be deleted or renamed", superseded, {})
    change("6 retired then accepted", "Deprecated on the base, it cannot change", deprecated, {a: accepted}, with_deprecated)
    change("6 legacy status changed", None, free, {a: superseded, b: newer}, legacy=2)
    change("6 legacy template edited", None, free, {"0000-template.md": proposed, a: free}, legacy=2)
    change("6 legacy body edited", "0001-a.md: legacy on the base, nothing outside its Status section can change", free, {a: free + "more\n"}, legacy=2)
    change("6 legacy deleted", "0001-a.md: legacy on the base, it cannot be deleted or renamed", proposed, {}, legacy=2)
    change("6 new file below the cutoff", "0001-c.md: new, it cannot be numbered below legacy_before 2", free, {a: free, "0001-c.md": free}, legacy=2)

    def run_in(label: str, expected: int, tree: dict[str, str], links: dict[str, str] | None = None, base: bool = False, output: str | None = None) -> None:
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as root:
            for path, text in tree.items():
                Path(root, path).parent.mkdir(parents=True, exist_ok=True)
                Path(root, path).write_text(text, encoding="utf-8")
            for link, target in (links or {}).items():
                Path(root, link).parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.symlink(Path(root, target), Path(root, link), target_is_directory=Path(root, target).is_dir())
                except OSError:
                    return  # shortcut: Windows without the symlink privilege skips the case, Linux CI runs it
            os.chdir(root)
            try:
                if base:
                    git("init", "-q")
                    git("-c", "user.name=self-test", "-c", "user.email=self-test", "commit", "-q", "--allow-empty", "-m", "base")
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    code = run(["HEAD"] if base else [])
            finally:
                os.chdir(cwd)
        printed = out.getvalue().strip()
        if code != expected or (output is not None and printed != output):
            failures.append(f"{label}: expected exit {expected} {output or ''}, got {code}: {printed}")

    def config(**keys: object) -> dict[str, str]:
        return {CONFIG: json.dumps(keys)}

    template = {"docs/adr/0000-template.md": adr("0000", "Any")}
    run_in("run no ADR folder", 0, {})
    run_in("run no ADR folder, no living doc", 0, config(living_docs=["missing.md"]))
    run_in("run default living docs missing", 1, template)
    run_in("run configured folder and living doc", 0, {**config(adr_dir="adr", living_docs=["README.md"]),
                                                       "adr/0000-template.md": adr("0000", "Any"), "adr/0001-a.md": accepted, "README.md": "ADR 0001"},
           output="decisions ok: 1 ADR(s)")
    run_in("run legacy", 0, {**config(living_docs=["README.md"], legacy_before=2), **template, "docs/adr/0001-a.md": free,
                             "docs/adr/0002-b.md": adr("0002", "Accepted (2026-11-26)."), "README.md": "ADR 0001 ADR 0002"},
           output="decisions ok: 2 ADR(s), 1 of them legacy (below ADR 0002) and skipped")
    run_in("run legacy explicit 0", 1, {**config(living_docs=["README.md"], legacy_before=0), **template, "docs/adr/0001-a.md": free, "README.md": ""})
    for bad in (-1, "2", 1.5, True, None):
        run_in(f"run legacy_before {bad!r}", 2, config(legacy_before=bad))
    run_in("run accepted not cited", 1, {**config(living_docs=["README.md"]), **template, "docs/adr/0001-a.md": accepted, "README.md": ""})
    run_in("run configured retired status", 0, {**config(living_docs=["README.md"], statuses=["Accepted", "Deprecated"]),
                                                **template, "docs/adr/0001-a.md": deprecated, "README.md": ""})
    run_in("run unknown key", 2, config(living=["README.md"]))
    run_in("run statuses without Accepted", 2, config(statuses=["Proposed"]))
    run_in("run status not a word", 2, config(statuses=["Accepted", "Superseded by"]))
    run_in("run bad JSON", 2, {CONFIG: "{"})
    run_in("run absolute adr_dir", 2, config(adr_dir=str(Path(tempfile.gettempdir(), "docs").resolve())))
    run_in("run absolute living doc", 2, config(living_docs=[str(Path(tempfile.gettempdir(), "README.md").resolve())]))
    run_in("run dot-dot inside", 2, config(adr_dir="docs/../docs/adr"))
    run_in("run dot-dot living doc", 2, config(living_docs=["../README.md"]))
    run_in("run living doc outside after resolve", 2, config(living_docs=["out/README.md"]), {"out": tempfile.gettempdir()})
    run_in("run symlink in the ADR folder skipped", 0, {**config(living_docs=["README.md"]), **template, "README.md": "", "bad.txt": "x"},
           {"docs/adr/0001-link.md": "bad.txt"})
    run_in("run non-md file skipped", 0, {**config(living_docs=["README.md"]), **template, "README.md": "", "docs/adr/notes.txt": "x"})
    run_in("run no ADR folder with a base", 0, {}, base=True, output="decisions ok: no docs/adr folder, nothing to check")

    for failure in failures:
        print(f"::error::self-test: {failure}")
    if not failures:
        print("self-test ok")
    return 1 if failures else 0


def run(args: list[str]) -> int:
    if args == ["--self-test"]:
        return self_test()
    if len(args) > 1 or (args and args[0].startswith("-")):
        print(__doc__)
        return 2
    try:
        config = load_config()
    except ValueError as e:
        print(f"::error::bad config {e}")
        return 2
    pattern, adr_dir, legacy_before = status_pattern(config["statuses"]), config["adr_dir"], config["legacy_before"]
    present = Path(adr_dir).is_dir()
    files: dict[str, str] = {}
    errors: list[str] = []
    if present:
        try:
            files = {p.name: p.read_text(encoding="utf-8") for p in Path(adr_dir).iterdir() if p.suffix == ".md" and p.is_file() and not p.is_symlink()}
            living = {doc: Path(doc).read_text(encoding="utf-8") for doc in config["living_docs"]}
        except (OSError, UnicodeDecodeError) as e:
            print(f"::error::cannot read the ADRs or the living docs: {e}")
            return 1
        errors = check_adrs(files, living, pattern, adr_dir, legacy_before)
    if args:
        try:
            errors += check_base(read_base(args[0], adr_dir), files, pattern, legacy_before)
        except subprocess.CalledProcessError as e:
            print(f"::error::cannot read base ref {args[0]!r}: {e.stderr.strip() or 'no merge base with HEAD'}")
            return 2
    for e in errors:
        print(f"::error::{e}")
    if errors:
        return 1
    found = f"{len(files) - 1} ADR(s)" if present else f"no {adr_dir} folder, nothing to check"
    if present and legacy_before:
        skipped = sum(is_legacy(name, legacy_before) and not name.startswith(TEMPLATE) for name in files)
        found += f", {skipped} of them legacy (below ADR {legacy_before:04}) and skipped"
    print(f"decisions ok: {found}" + (", and the base ones are kept" if args and present else ""))
    return 0


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    return run(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
