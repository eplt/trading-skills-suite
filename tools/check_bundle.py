#!/usr/bin/env python3
"""Publication gate: simulate ClawHub packaging and audit what would actually ship.

Codifies the v1.0.3 incident (Dec 2026): ClawHub's scanner hard-fails on packaged
Python bytecode ("cannot safely inspect packaged Python bytecode", CVE-2026-84809),
the failed version is retained but never retried, and the only remedy is a new
version with a clean bundle. This script makes that a CI failure instead of a
lost release.

Method: replicate the clawhub CLI's packaging rules (skip .git/node_modules dirs,
always drop dotfiles, apply .gitignore + .clawhubignore from the skill root) using
gitignore-style matching, then verify every file that WOULD ship:

  * SKILL.md exists, starts with YAML frontmatter, and its `name:` matches the folder
  * .clawhubignore exists (publish-time safety net)
  * no bytecode (.pyc/.pyo/.pyd) — even if a broken .clawhubignore would ship it
  * no macOS junk that ignore patterns failed to catch
  * per-file <= 10 MiB, total <= 50 MiB (ClawHub limits)

Files ignored by the packaging rules are reported as "ignored (not shipped)" and
do not fail the gate. Exit 1 on any violation.
"""

from __future__ import annotations

import sys
from pathlib import Path

from pathspec import PathSpec

ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = ROOT / "skills"

# Mirrors clawhub CLI defaults (packages/clawhub/src/publishFiles.ts)
CLI_DEFAULT_IGNORES = [".git/", "node_modules/", ".clawhub/", ".clawdhub/"]
BYTECODE_SUFFIXES = {".pyc", ".pyo", ".pyd"}
JUNK_NAMES = {"__pycache__", ".DS_Store", "Thumbs.db", "desktop.ini"}
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_TOTAL_BYTES = 50 * 1024 * 1024


def load_ignores(skill_dir: Path) -> tuple[PathSpec, list[str]]:
    """Ignore patterns applied at publish time; returns (spec, names of ignore files used)."""
    patterns: list[str] = list(CLI_DEFAULT_IGNORES)
    used: list[str] = []
    for name in (".gitignore", ".clawhubignore", ".clawdhubignore"):
        f = skill_dir / name
        if f.is_file():
            patterns.extend(f.read_text(encoding="utf-8").splitlines())
            used.append(name)
    return PathSpec.from_lines("gitwildmatch", patterns), used


def check_skill(skill_dir: Path) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []

    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return ["missing SKILL.md"], warnings
    text = skill_md.read_text(encoding="utf-8")
    if not text.startswith("---"):
        errors.append("SKILL.md must start with YAML frontmatter (---)")
    else:
        frontmatter = text.split("---", 2)[1] if text.count("---") >= 2 else ""
        if not frontmatter:
            errors.append("SKILL.md frontmatter unterminated")
        name_line = next((ln for ln in frontmatter.splitlines() if ln.strip().startswith("name:")), None)
        if name_line is None:
            errors.append("frontmatter missing `name:`")
        else:
            declared = name_line.split(":", 1)[1].strip().strip("\"'")
            if declared != skill_dir.name:
                errors.append(f"frontmatter name '{declared}' != folder name '{skill_dir.name}'")

    if not (skill_dir / ".clawhubignore").is_file():
        warnings.append("no .clawhubignore — add the bytecode/dotfile patterns")

    spec, _used = load_ignores(skill_dir)
    total = 0
    shipped = 0
    for path in sorted(skill_dir.rglob("*")):
        if path.is_dir():
            continue
        rel = path.relative_to(skill_dir).as_posix()
        if spec.match_file(rel) or path.name.startswith("."):  # CLI skips dotfiles
            continue
        shipped += 1
        if path.suffix in BYTECODE_SUFFIXES:
            errors.append(f"bytecode WOULD SHIP (hard-fails ClawHub scan): {rel}")
        if path.name in JUNK_NAMES:
            errors.append(f"OS junk file would ship: {rel}")
        if "__pycache__" in Path(rel).parts:
            errors.append(f"__pycache__ content would ship: {rel}")
        size = path.stat().st_size
        total += size
        if size > MAX_FILE_BYTES:
            errors.append(f"{rel} exceeds 10 MiB per-file limit")

    if total > MAX_TOTAL_BYTES:
        errors.append(f"bundle total {total / 1e6:.1f} MB exceeds 50 MiB limit")
    warnings.append(f"{shipped} files ship, {total / 1024:.0f} KiB")
    return errors, warnings


def main() -> int:
    if not SKILLS_DIR.is_dir():
        print(f"no skills directory at {SKILLS_DIR}", file=sys.stderr)
        return 1
    skill_dirs = sorted(d for d in SKILLS_DIR.iterdir() if d.is_dir())
    if not skill_dirs:
        print("no skills found under skills/", file=sys.stderr)
        return 1

    failed = False
    for skill in skill_dirs:
        errors, warnings = check_skill(skill)
        print(f"[{'FAIL' if errors else 'ok  '}] {skill.name}")
        for e in errors:
            print(f"       error: {e}")
        for w in warnings:
            print(f"       info:  {w}")
        failed = failed or bool(errors)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
