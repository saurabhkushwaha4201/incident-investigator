"""
scripts/check_links.py — Verify all local relative links and heading anchors in markdown files.

Usage:
    python scripts/check_links.py
    python scripts/check_links.py --exclude-file %TEMP%/drop.txt
"""
import argparse
import os
import re
import sys
from pathlib import Path
from urllib.parse import unquote


def github_slug(heading_text: str) -> str:
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", heading_text)
    text = re.sub(r"[`*_~]", "", text).strip().lower()
    out = []
    for ch in text:
        if ch.isalnum() or ch in (" ", "-"):
            out.append(ch)
        elif ch == "_":
            out.append("_")
    slug = "".join(out).strip().replace(" ", "-")
    return slug


def extract_anchors(md_path: Path) -> set[str]:
    text = md_path.read_text(encoding="utf-8", errors="ignore")
    anchors = set()
    counts: dict[str, int] = {}
    in_fence = False
    for line in text.splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = re.match(r"^#{1,6}\s+(.+?)\s*#*$", line)
        if not m:
            continue
        base = github_slug(m.group(1))
        if not base:
            continue
        idx = counts.get(base, 0)
        counts[base] = idx + 1
        anchors.add(base if idx == 0 else f"{base}-{idx}")
    return anchors


def strip_fenced_and_inline_code_outside_links(text: str) -> str:
    # Remove fenced code blocks line-by-line, keeping markdown links with inline-code labels intact.
    lines = []
    in_fence = False
    for line in text.splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            lines.append(line)
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Check local links and heading anchors in markdown files.")
    parser.add_argument("--exclude-file", help="Path to newline-separated repo-relative paths to ignore.")
    args = parser.parse_args()

    repo_root = Path(".").resolve()
    excludes: set[str] = set()
    if args.exclude_file and os.path.exists(args.exclude_file):
        excludes = {
            line.strip().replace("\\", "/")
            for line in Path(args.exclude_file).read_text(encoding="utf-8").splitlines()
            if line.strip()
        }

    md_files = []
    for rel in [Path("README.md")] + sorted(Path("docs").glob("*.md")) + sorted(Path("results").glob("*.md")):
        if rel.exists() and rel.as_posix() not in excludes:
            md_files.append(rel)

    anchor_cache: dict[Path, set[str]] = {}
    broken: list[str] = []
    checked_links = 0

    for md_rel in md_files:
        content = strip_fenced_and_inline_code_outside_links(md_rel.read_text(encoding="utf-8", errors="ignore"))
        for match in re.finditer(r"(?<!!)\[([^\]]+)\]\(([^)\s]+)\)", content):
            raw_target = match.group(2).strip()
            if not raw_target or raw_target.startswith(("http://", "https://", "mailto:")):
                continue

            checked_links += 1
            path_part, _, frag_part = raw_target.partition("#")
            path_part = unquote(path_part)
            frag_part = unquote(frag_part)

            if path_part:
                resolved = (md_rel.parent / path_part).resolve()
                try:
                    rel_resolved = resolved.relative_to(repo_root).as_posix()
                except ValueError:
                    rel_resolved = resolved.as_posix()
                if not resolved.exists() or rel_resolved in excludes:
                    broken.append(f"{md_rel.as_posix()}: broken path -> {raw_target}")
                    continue
                target_md = resolved
            else:
                target_md = md_rel.resolve()

            if frag_part and target_md.suffix.lower() == ".md":
                if target_md not in anchor_cache:
                    anchor_cache[target_md] = extract_anchors(target_md)
                if frag_part not in anchor_cache[target_md]:
                    broken.append(f"{md_rel.as_posix()}: missing anchor #{frag_part} in {target_md.name}")

    print(f"Checked {len(md_files)} markdown files, {checked_links} local links.")
    if broken:
        for item in broken:
            print(f"BROKEN: {item}")
        return 1
    print("ALL LINKS OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
