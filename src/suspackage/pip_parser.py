"""Parse pip install commands, requirements files, and pyproject.toml statically."""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from .features.name import norm

TargetKind = Literal["pypi", "local_archive", "local_project", "vcs_or_url"]

_VCS_PREFIXES = ("git+", "hg+", "svn+", "bzr+", "http://", "https://")
_ARCHIVE_SUFFIXES = (".whl", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz", ".zip")
_NAME_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)")

# pip install/download flags that consume the next argument as a value
_VALUE_FLAGS = {
    "-c", "--constraint",
    "-r", "--requirement",
    "-e", "--editable",
    "-t", "--target",
    "-i", "--index-url",
    "--extra-index-url",
    "-f", "--find-links",
    "--prefix",
    "--root",
    "--src",
    "--cache-dir",
    "--trusted-host",
    "--cert",
    "--client-cert",
    "--proxy",
    "--timeout",
    "--retries",
    "--exists-action",
    "--python-version",
    "--platform",
    "--abi",
    "--implementation",
    "--no-binary",
    "--only-binary",
    "--progress-bar",
    "--report",
    "--root-user-action",
    "--break-system-packages",
    "-d", "--dest",
}

_INDEX_FLAGS = {"-i", "--index-url", "--extra-index-url"}

# pip options that can appear inside requirements.txt and take no package name
_REQ_SKIP_PREFIXES = (
    "--index-url", "-i ", "--extra-index-url", "--find-links", "-f ",
    "--trusted-host", "--no-index", "--no-binary", "--only-binary",
    "--prefer-binary", "--require-hashes", "--pre", "--use-feature",
)


@dataclass
class InstallTarget:
    raw: str
    kind: TargetKind
    name: str | None = None
    specifier: str = ""
    source: str = "cli"


@dataclass
class ParsedCommand:
    subcommand: str | None
    is_install: bool
    targets: list[InstallTarget] = field(default_factory=list)
    has_custom_index: bool = False
    pip_args: list[str] = field(default_factory=list)


def strip_comment(line: str) -> str:
    """Remove trailing `# comment` from a requirement line without breaking URLs."""
    # A `#` at start of line or preceded by whitespace starts a comment in pip.
    m = re.search(r"(?:^|\s)#", line)
    return line[:m.start()].strip() if m else line.strip()


def extract_pypi_name(spec: str) -> tuple[str | None, str]:
    """Return (normalized_name, remainder) for a PEP 508 requirement string."""
    # Drop environment markers (`; python_version < ...`) and extras (`[dev]`)
    head = spec.split(";", 1)[0].strip()
    if " @ " in head:
        # PEP 508 direct URL: `pkg @ https://...`
        pkg_part = head.split(" @ ", 1)[0].split("[", 1)[0].strip()
        m = _NAME_RE.match(pkg_part)
        return (norm(m.group(1)), head) if m else (None, head)

    base = head.split("[", 1)[0].strip()
    m = _NAME_RE.match(base)
    if not m:
        return None, spec
    return norm(m.group(1)), spec[m.end():].strip()


def extract_exact_version(spec: str) -> str | None:
    """Return pinned version if spec has an exact `==X.Y.Z` pin (no wildcard)."""
    head = spec.split(";", 1)[0].strip()
    m = re.search(r"(?<![!<>=~])==\s*([A-Za-z0-9_.+-]+)", head)
    if not m:
        return None
    ver = m.group(1)
    return None if "*" in ver else ver


def classify_target(raw: str, source: str = "cli", base_dir: Path | None = None) -> InstallTarget:
    """Classify a single install argument or requirement line into an InstallTarget."""
    s = raw.strip()
    # Strip inline --hash=... or other per-line pip options
    s_clean = re.split(r"\s+--[a-zA-Z0-9-]+", s, maxsplit=1)[0].strip()
    low = s_clean.lower()

    if low.startswith(_VCS_PREFIXES):
        return InstallTarget(raw=raw, kind="vcs_or_url", source=source)

    if " @ " in s_clean and any(u in low for u in ("http://", "https://", "git+", "file://")):
        name, _ = extract_pypi_name(s_clean)
        return InstallTarget(raw=raw, kind="vcs_or_url", name=name, source=source)

    if low.endswith(_ARCHIVE_SUFFIXES):
        return InstallTarget(raw=raw, kind="local_archive", source=source)

    candidate = (base_dir / s_clean) if base_dir else Path(s_clean)
    if s_clean in (".", "..") or s_clean.startswith(("./", "../", ".\\", "..\\", "/", "\\")) or candidate.is_dir():
        return InstallTarget(raw=raw, kind="local_project", source=source)

    name, spec = extract_pypi_name(s_clean)
    if name:
        return InstallTarget(raw=raw, kind="pypi", name=name, specifier=spec, source=source)

    return InstallTarget(raw=raw, kind="local_project", source=source)


def _join_continuations(lines: list[str]) -> list[str]:
    joined: list[str] = []
    buf = ""
    for line in lines:
        raw = line.rstrip("\r\n")
        if raw.endswith("\\"):
            buf += raw[:-1] + " "
        else:
            joined.append(buf + raw)
            buf = ""
    if buf:
        joined.append(buf)
    return joined


def parse_requirements_file(path: Path, seen: set[Path] | None = None) -> list[InstallTarget]:
    """Statically parse a pip requirements/constraints file, following nested -r/-c."""
    resolved = path.resolve()
    if seen is None:
        seen = set()
    if resolved in seen or not resolved.is_file():
        return []
    seen.add(resolved)

    targets: list[InstallTarget] = []
    lines = _join_continuations(resolved.read_text(encoding="utf-8", errors="replace").splitlines())
    for raw_line in lines:
        line = strip_comment(raw_line)
        if not line:
            continue
        if line.startswith(_REQ_SKIP_PREFIXES):
            continue

        # Nested -r / --requirement / -c / --constraint
        m_nested = re.match(r"^(?:-r|--requirement|-c|--constraint)(?:=|\s+)(.+)$", line)
        if m_nested:
            nested_path = resolved.parent / m_nested.group(1).strip().strip("\"'")
            targets.extend(parse_requirements_file(nested_path, seen=seen))
            continue

        # Editable -e / --editable
        m_edit = re.match(r"^(?:-e|--editable)(?:=|\s+)(.+)$", line)
        if m_edit:
            targets.append(classify_target(m_edit.group(1).strip(), source=str(path), base_dir=resolved.parent))
            continue

        if line.startswith("-"):
            continue

        targets.append(classify_target(line, source=str(path), base_dir=resolved.parent))
    return targets


def parse_pyproject_deps(project_dir: Path) -> list[InstallTarget]:
    """Statically read [project].dependencies and optional-dependencies from pyproject.toml."""
    pyproject = project_dir / "pyproject.toml"
    if not pyproject.is_file():
        return []
    data = tomllib.loads(pyproject.read_text(encoding="utf-8", errors="replace"))
    proj = data.get("project", {})
    deps: list[str] = list(proj.get("dependencies") or [])
    for opt_list in (proj.get("optional-dependencies") or {}).values():
        deps.extend(opt_list or [])
    return [classify_target(d, source=str(pyproject), base_dir=project_dir) for d in deps if isinstance(d, str)]


def parse_pip_args(argv: list[str]) -> ParsedCommand:
    """Parse pip CLI arguments (e.g. `['install', '-r', 'requirements.txt']`)."""
    if not argv:
        return ParsedCommand(subcommand=None, is_install=False, pip_args=[])

    # Find the pip subcommand (first non-flag token)
    subcommand = None
    sub_idx = None
    for idx, tok in enumerate(argv):
        if not tok.startswith("-"):
            subcommand = tok.lower()
            sub_idx = idx
            break

    if subcommand not in ("install", "download"):
        return ParsedCommand(subcommand=subcommand, is_install=False, pip_args=list(argv))

    targets: list[InstallTarget] = []
    has_custom_index = False
    i = (sub_idx + 1) if sub_idx is not None else 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--":
            for rest in argv[i + 1:]:
                targets.append(classify_target(rest, source="cli"))
            break

        # --flag=value form
        if tok.startswith("-") and "=" in tok:
            flag, val = tok.split("=", 1)
            if flag in _INDEX_FLAGS:
                has_custom_index = True
            elif flag in ("-r", "--requirement", "-c", "--constraint"):
                targets.extend(parse_requirements_file(Path(val)))
            elif flag in ("-e", "--editable"):
                targets.append(classify_target(val, source="cli"))
            i += 1
            continue

        # --flag value form
        if tok in _VALUE_FLAGS:
            val = argv[i + 1] if i + 1 < len(argv) else ""
            if tok in _INDEX_FLAGS:
                has_custom_index = True
            elif tok in ("-r", "--requirement", "-c", "--constraint") and val:
                targets.extend(parse_requirements_file(Path(val)))
            elif tok in ("-e", "--editable") and val:
                targets.append(classify_target(val, source="cli"))
            i += 2
            continue

        # Short combined flags like -rrequirements.txt
        if tok.startswith("-r") and len(tok) > 2:
            targets.extend(parse_requirements_file(Path(tok[2:])))
            i += 1
            continue
        if tok.startswith("-c") and len(tok) > 2:
            targets.extend(parse_requirements_file(Path(tok[2:])))
            i += 1
            continue

        if tok.startswith("-"):
            i += 1
            continue

        targets.append(classify_target(tok, source="cli"))
        i += 1

    return ParsedCommand(
        subcommand=subcommand,
        is_install=True,
        targets=targets,
        has_custom_index=has_custom_index,
        pip_args=list(argv),
    )
