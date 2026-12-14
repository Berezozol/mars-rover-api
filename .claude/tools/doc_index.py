"""Print a markdown file's table of contents with line ranges.

    uv run --no-project python .claude/tools/doc_index.py docs/API.md
    uv run --no-project python .claude/tools/doc_index.py docs/DATA-SOURCES.md --depth 2
    uv run --no-project python .claude/tools/doc_index.py docs/API.md --grep radiation

Each line is ``start-end  (lines)  heading``. A section runs from its heading to the
line before the next heading of the same or a higher level, so it includes its
subsections. Read a section with Read ``offset=start``, ``limit=lines`` instead of
reading the whole file. Headings inside fenced code blocks are ignored.
Read-only, no network, stdlib only.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")


@dataclass
class Section:
    level: int
    title: str
    start: int
    end: int = 0


def parse(lines: list[str]) -> list[Section]:
    sections: list[Section] = []
    fence: str | None = None
    for number, line in enumerate(lines, start=1):
        match = FENCE.match(line)
        if match:
            marker = match.group(1)
            if fence is None:
                fence = marker
            elif marker[0] == fence[0] and len(marker) >= len(fence):
                fence = None
            continue
        if fence is not None:
            continue
        heading = HEADING.match(line)
        if heading:
            sections.append(Section(len(heading.group(1)), heading.group(2), number))
    total = len(lines)
    for index, section in enumerate(sections):
        section.end = total
        for later in sections[index + 1 :]:
            if later.level <= section.level:
                section.end = later.start - 1
                break
    return sections


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Markdown table of contents with line ranges.")
    parser.add_argument("path", type=Path)
    parser.add_argument("--depth", type=int, default=3, help="deepest heading level (default 3)")
    parser.add_argument("--grep", help="only headings containing this text (case-insensitive)")
    args = parser.parse_args(argv)

    try:
        lines = args.path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        print(f"doc_index: {exc}", file=sys.stderr)
        return 1

    sections = [s for s in parse(lines) if s.level <= args.depth]
    if args.grep:
        needle = args.grep.casefold()
        sections = [s for s in sections if needle in s.title.casefold()]

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(f"{args.path.as_posix()}: {len(lines)} lines, {len(sections)} sections")
    width = len(str(len(lines)))
    for s in sections:
        span = f"{s.start:>{width}}-{s.end:<{width}}"
        size = f"({s.end - s.start + 1})"
        print(f"{span} {size:>7}  {'  ' * (s.level - 1)}{'#' * s.level} {s.title}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
