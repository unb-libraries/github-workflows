#!/usr/bin/env python3
"""Checks a deployment log for error lines.

A port of dockworker's logs:check-file (LogCheckerTrait::partitionLogLines and
logsHaveErrors, plus dockworker-drupal's exception list) with no PHP dependency.

  1. Lines carrying a non-error Drush severity marker are removed from the scan:
     '[warning]' lines are collected and reported, '[notice]', '[success]', '[ok]',
     '[info]', '[debug]' and '[cancelled]' lines are dropped. The 'drush updatedb'
     pending-updates preview table is dropped too, because its rows print update hook
     descriptions that routinely contain "error" or "fail".
  2. Every remaining line (markerless, or '[error]') matching any error pattern fails
     the check, unless the same line also matches an exception pattern.

Patterns are case-insensitive regular expressions, read one per line from the rules
directory: core.errors always, plus <profile>.exceptions for the chosen profile, plus any
extra exceptions. Each pattern is compiled on its own first, so an invalid one is reported
with its source and line, and is grouped before joining, so one pattern's alternation can
never swallow the rest.

When errors are found, each matched line is reported as an excerpt around its first match,
with the matched text marked >>like this<<. The excerpts go to an error annotation, to the
job summary ($GITHUB_STEP_SUMMARY) and to the step outputs error-count and error-excerpts
($GITHUB_OUTPUT); the full lines are printed to the step log.

Exit status: 0 when no errors are found, 1 when errors are found, the log is unreadable or
a pattern is invalid.
"""

import argparse
import os
import re
import secrets
import sys
from pathlib import Path

RULES_DIR = Path(__file__).resolve().parent / "rules"

ANSI_SGR = re.compile(r"\x1b\[[\d;]*m")
NON_FATAL_SEVERITY = re.compile(r"\[(warning|notice|success|ok|info|debug|cancelled)\]", re.I)

# Stable Drush strings bounding the 'drush updatedb' pending-updates preview. The cap is a
# safety backstop in case the closing confirm never arrives (e.g. a Drush format change).
UPDB_CONFIRM = "Do you wish to run the specified pending updates"
UPDB_PREVIEW_LINE_CAP = 2000

# Characters of context kept on each side of the match in an excerpt, and the number of
# excerpts reported in the annotation, summary and outputs. The step log lists every line.
EXCERPT_CONTEXT = 100
EXCERPT_LIMIT = 10


class PatternError(ValueError):
    """An empty or invalid pattern, with where it came from."""


def read_rules(path):
    """Returns (line number, pattern) for a rules file, skipping blank and '#' comment lines."""
    entries = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if line.strip() and not line.startswith("#"):
            entries.append((lineno, line))
    return entries


def compile_alternation(entries, source):
    """Joins (line number, pattern) entries into one case-insensitive alternation of groups.

    Returns None when there are none. Raises PatternError naming the source and line of an
    empty or invalid pattern.
    """
    if not entries:
        return None
    groups = []
    for lineno, pattern in entries:
        if not pattern.strip():
            raise PatternError(f"{source} line {lineno}: empty pattern.")
        try:
            re.compile(pattern, re.I)
        except re.error as e:
            raise PatternError(f"{source} line {lineno}: {pattern!r}: {e}.") from e
        groups.append(f"(?:{pattern})")
    return re.compile("|".join(groups), re.I)


def is_updb_preview_header(line):
    return "Update ID" in line and "Description" in line


def partition(lines):
    """Splits log lines into the lines to scan and the collected '[warning]' lines."""
    scan = []
    warnings = []
    in_preview = False
    preview_lines = 0
    for line in lines:
        bare = ANSI_SGR.sub("", line)

        if in_preview:
            preview_lines += 1
            if UPDB_CONFIRM in bare:
                # Drush auto-confirms and the scannable update execution begins.
                in_preview = False
                preview_lines = 0
            elif preview_lines > UPDB_PREVIEW_LINE_CAP:
                # Never suppress unbounded.
                in_preview = False
                preview_lines = 0
                scan.append(line)
            continue

        if is_updb_preview_header(bare):
            in_preview = True
            preview_lines = 0
            continue

        severity = NON_FATAL_SEVERITY.search(bare)
        if severity:
            if severity.group(1).lower() == "warning":
                warnings.append(line)
            continue

        scan.append(line)
    return scan, warnings


def find_errors(lines, errors, exceptions):
    """Returns the lines matching an error pattern and no exception pattern."""
    return [
        line
        for line in lines
        if errors.search(line) and not (exceptions and exceptions.search(line))
    ]


def check(text, errors, exceptions):
    """Returns (error lines, unique warning lines) for a complete log."""
    scan, warnings = partition(text.split("\n"))
    unique_warnings = []
    for warning in warnings:
        trimmed = warning.strip()
        if trimmed and trimmed not in unique_warnings:
            unique_warnings.append(trimmed)
    return find_errors(scan, errors, exceptions), unique_warnings


def excerpt(line, errors):
    """Returns the line, stripped of ANSI colours, cut to the context around its first error
    match, with the matched text marked >>like this<<."""
    bare = ANSI_SGR.sub("", line).strip()
    match = errors.search(bare)
    if not match:
        return bare[: 2 * EXCERPT_CONTEXT]
    start = max(0, match.start() - EXCERPT_CONTEXT)
    end = min(len(bare), match.end() + EXCERPT_CONTEXT)
    return (
        ("..." if start > 0 else "")
        + bare[start : match.start()]
        + ">>" + match.group(0) + "<<"
        + bare[match.end() : end]
        + ("..." if end < len(bare) else "")
    )


def annotation_data(text):
    """Escapes text for the message part of a workflow command."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def error_report(error_lines, errors):
    """Returns (headline, excerpt list) describing the error lines."""
    count = len(error_lines)
    excerpts = [excerpt(line, errors) for line in error_lines[:EXCERPT_LIMIT]]
    headline = f"{count} line(s) matched an error pattern."
    if count > EXCERPT_LIMIT:
        headline += f" The first {EXCERPT_LIMIT} are shown; the step log lists all of them."
    return headline, excerpts


def write_github_files(count, headline, excerpts):
    """Writes the step outputs and the job summary when running in GitHub Actions."""
    output_file = os.environ.get("GITHUB_OUTPUT")
    if output_file:
        delimiter = f"EOF_{secrets.token_hex(8)}"
        with open(output_file, "a", encoding="utf-8") as f:
            f.write(f"error-count={count}\n")
            f.write(f"error-excerpts<<{delimiter}\n")
            f.write("".join(f"{e}\n" for e in excerpts))
            f.write(f"{delimiter}\n")
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file and excerpts:
        fence = "~" * (max((len(m) for e in excerpts for m in re.findall("~+", e)), default=0) + 3)
        with open(summary_file, "a", encoding="utf-8") as f:
            f.write(f"### Errors found in deployment logs\n\n{headline}\n\n{fence}\n")
            f.write("".join(f"{e}\n" for e in excerpts))
            f.write(f"{fence}\n")


def load_patterns(profile, extra_exceptions=""):
    """Returns the compiled (errors, exceptions) patterns. Raises PatternError."""
    errors = compile_alternation(read_rules(RULES_DIR / "core.errors"), "rules/core.errors")
    exceptions = []
    profile_rules = RULES_DIR / f"{profile}.exceptions"
    if profile_rules.exists():
        source = f"rules/{profile_rules.name}"
        exceptions += [(source, lineno, p) for lineno, p in read_rules(profile_rules)]
    exceptions += [
        ("extra-exceptions", lineno, p)
        for lineno, p in enumerate(extra_exceptions.split("\n"), start=1)
        if p.strip()
    ]
    # Validate each against its own source, then compile them together.
    for source, lineno, pattern in exceptions:
        compile_alternation([(lineno, pattern)], source)
    return errors, compile_alternation([(lineno, p) for _, lineno, p in exceptions], "exceptions")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("log_file")
    parser.add_argument(
        "--profile",
        default="generic",
        help="Exception set to apply: generic (none) or drupal. Default generic.",
    )
    parser.add_argument(
        "--extra-exceptions",
        default="",
        help="Additional newline-delimited exception patterns.",
    )
    args = parser.parse_args()

    known = {"generic"} | {p.stem for p in RULES_DIR.glob("*.exceptions")}
    if args.profile not in known:
        print(f"::error title=Unknown profile::'{args.profile}' is not one of: {', '.join(sorted(known))}.")
        return 1

    try:
        text = Path(args.log_file).read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        print(f"::error title=Unreadable log::Log file [{args.log_file}] is not readable: {e}")
        return 1

    try:
        errors, exceptions = load_patterns(args.profile, args.extra_exceptions)
    except PatternError as e:
        print(f"::error title=Invalid pattern::{e}")
        return 1
    error_lines, warnings = check(text, errors, exceptions)

    headline, excerpts = error_report(error_lines, errors)
    write_github_files(len(error_lines), headline, excerpts)

    if error_lines:
        message = "\n".join([headline, *excerpts])
        print(f"::error title=Errors found in logs::{annotation_data(message)}")
        print("Full text of each matched line:")
        for line in error_lines:
            print(f" * {line}")
        return 1

    if warnings:
        print(f"::warning title=Startup warnings::{len(warnings)} warning(s) were emitted during startup (non-fatal).")
        for warning in warnings:
            print(f" * {warning}")
    print("No errors detected in logs.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
