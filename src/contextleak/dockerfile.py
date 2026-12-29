"""Parse the COPY / ADD instructions of a Dockerfile (multi-stage aware)."""
from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass, field


@dataclass
class CopyInstruction:
    kind: str  # "COPY" or "ADD"
    stage: str  # stage name / base image, or "stage-N"
    line: int  # 1-based line number in the Dockerfile
    raw: str
    sources: list[str] = field(default_factory=list)
    dest: str = ""
    from_stage: str | None = None
    excludes: list[str] = field(default_factory=list)


@dataclass
class ParsedDockerfile:
    instructions: list[CopyInstruction]


def _join_continuations(text: str) -> list[tuple[int, str]]:
    """Join backslash-continued lines; returns (line_number, joined_line)."""
    out: list[tuple[int, str]] = []
    buf = ""
    start = 0
    for lineno, raw in enumerate(text.splitlines(), 1):
        stripped = raw.rstrip()
        if stripped.endswith("\\") and not stripped.endswith("\\\\"):
            if not buf:
                start = lineno
            buf += stripped[:-1] + " "
            continue
        line = (buf + stripped) if buf else raw
        out.append((start or lineno, line))
        buf, start = "", 0
    if buf:
        out.append((start, buf))
    return out


def _expand(value: str, variables: dict[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2)
        default = match.group(3)
        return variables.get(name, "") or (default or "")

    return re.sub(r"\$([A-Za-z_][A-Za-z0-9_]*)|\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}", replace, value)


def parse_dockerfile(text: str) -> ParsedDockerfile:
    instructions: list[CopyInstruction] = []
    stage = "stage-0"
    stage_idx = 0
    global_args: dict[str, str] = {}
    variables: dict[str, str] = {}
    for lineno, line in _join_continuations(text.lstrip("\ufeff")):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split(None, 1)
        keyword = parts[0].upper()
        rest_text = parts[1] if len(parts) > 1 else ""
        try:
            if keyword in ("COPY", "ADD"):
                flags = []
                while rest_text.startswith("--"):
                    flag, _, rest_text = rest_text.partition(" ")
                    flags.append(flag)
                    rest_text = rest_text.lstrip()
                if rest_text.startswith("["):
                    args = json.loads(rest_text)
                    if not isinstance(args, list) or not all(isinstance(x, str) for x in args):
                        continue
                else:
                    args = shlex.split(rest_text)
            else:
                args = shlex.split(rest_text)
        except (ValueError, json.JSONDecodeError):
            continue
        if keyword == "FROM":
            stage_idx += 1
            variables = {}
            name = None
            for i, tok in enumerate(args):
                if tok.upper() == "AS" and i + 1 < len(args):
                    name = args[i + 1]
                    break
            stage = name or f"stage-{stage_idx}"
            continue
        if keyword == "ARG" and args:
            name, sep, value = args[0].partition("=")
            scope = variables if stage_idx else global_args
            if sep:
                scope[name] = _expand(value, {**global_args, **variables})
            elif stage_idx and name in global_args:
                scope[name] = global_args[name]
            else:
                scope.setdefault(name, "")
            continue
        if keyword == "ENV" and args and stage_idx:
            if "=" in args[0]:
                for arg in args:
                    name, sep, value = arg.partition("=")
                    if sep:
                        variables[name] = _expand(value, variables)
            elif len(args) > 1:
                variables[args[0]] = _expand(" ".join(args[1:]), variables)
            continue
        if keyword not in ("COPY", "ADD") or len(args) < 2:
            continue
        from_stage = next((f[7:] for f in flags if f.startswith("--from=")), None)
        excludes = [f[10:] for f in flags if f.startswith("--exclude=")]
        instructions.append(CopyInstruction(
            kind=keyword, stage=stage, line=lineno, raw=line.strip(),
            sources=[_expand(arg, variables) for arg in args[:-1]],
            dest=_expand(args[-1], variables), from_stage=from_stage,
            excludes=excludes,
        ))
    return ParsedDockerfile(instructions)
