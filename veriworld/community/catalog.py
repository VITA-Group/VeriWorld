"""Discover community test units without importing or executing their code."""

from __future__ import annotations

import ast
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
import stat


class CatalogError(ValueError):
    """A contribution is missing, malformed, or ambiguous."""


@dataclass(frozen=True)
class Fixture:
    seed: int
    actions: tuple[dict, ...]
    expected: str


@dataclass(frozen=True)
class TaskSpec:
    id: str
    version: int
    title: str
    description: str
    seeds: tuple[int, ...]
    directory: Path
    fixtures: tuple[Fixture, ...]


_TASK_ID = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*")
_DEVICE_NAME = re.compile(r"con|aux|prn|nul|com[1-9]|lpt[1-9]")


def _real_path(path, *, directory=False):
    """Refuse to follow links, including Windows junctions, for protocol files."""
    try:
        info = path.lstat()
    except OSError as exc:
        raise CatalogError(f"{path}: {exc.strerror}") from exc
    reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    if stat.S_ISLNK(info.st_mode) or reparse:
        raise CatalogError(f"{path}: use a regular {'directory' if directory else 'file'}, not a link")
    check = stat.S_ISDIR if directory else stat.S_ISREG
    if not check(info.st_mode):
        raise CatalogError(f"{path}: expected a {'directory' if directory else 'file'}")


def _unique_fields(pairs):
    obj = {}
    for name, value in pairs:
        if name in obj:
            raise ValueError(f"duplicate field {name!r}")
        obj[name] = value
    return obj


def _invalid_number(value):
    raise ValueError(f"invalid JSON number {value!r}")


def _finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        _invalid_number(value)
    return number


def parse_json(text):
    """Read unambiguous JSON with finite numbers for manifests and actions."""
    return json.loads(text, object_pairs_hook=_unique_fields, parse_constant=_invalid_number,
                      parse_float=_finite_float)


def _read_json(path):
    _real_path(path)
    try:
        return parse_json(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError) as exc:
        raise CatalogError(f"{path}: {exc}") from exc


def _check_fields(obj, expected, where):
    if not isinstance(obj, dict):
        raise CatalogError(f"{where}: expected a JSON object")
    missing = expected.difference(obj)
    extra = set(obj).difference(expected)
    if missing or extra:
        detail = []
        if missing:
            detail.append("missing " + ", ".join(sorted(missing)))
        if extra:
            detail.append("unknown " + ", ".join(sorted(extra)))
        raise CatalogError(f"{where}: " + "; ".join(detail))


def _check_id(task_id, reserved):
    if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id) or _DEVICE_NAME.fullmatch(task_id):
        raise CatalogError(f"{task_id!r}: expected a portable lowercase snake_case task ID")
    if task_id.replace("_", "").casefold() in {x.replace("_", "").casefold() for x in reserved}:
        raise CatalogError(f"{task_id}: ID conflicts with a built-in task")


def _fixtures(path, seeds):
    rows = _read_json(path)
    if not isinstance(rows, list) or not rows:
        raise CatalogError(f"{path}: expected a nonempty list of fixtures")
    fixtures = []
    outcomes = {}
    seen = set()
    for i, row in enumerate(rows):
        where = f"{path} row {i + 1}"
        _check_fields(row, {"seed", "actions", "expected"}, where)
        seed, actions, expected = row["seed"], row["actions"], row["expected"]
        if type(seed) is not int or seed not in seeds:
            raise CatalogError(f"{where}: seed must be a declared integer")
        if not isinstance(actions, list) or not actions or not all(isinstance(a, dict) for a in actions):
            raise CatalogError(f"{where}: actions must be a nonempty list of JSON objects")
        if expected not in ("PASS", "FAIL"):
            raise CatalogError(f"{where}: expected must be PASS or FAIL")
        try:
            key = (seed, json.dumps(actions, sort_keys=True, allow_nan=False, separators=(",", ":")))
        except (ValueError, RecursionError) as exc:
            raise CatalogError(f"{where}: invalid actions: {exc}") from exc
        if key in seen:
            raise CatalogError(f"{where}: repeated action sequence for seed {seed}; each sequence needs one expected outcome")
        seen.add(key)
        outcomes.setdefault(seed, set()).add(expected)
        fixtures.append(Fixture(seed, tuple(actions), expected))
    if not any(results == {"PASS", "FAIL"} for results in outcomes.values()):
        raise CatalogError(f"{path}: include distinct PASS and FAIL action sequences for the same seed")
    return tuple(fixtures)


def _check_entrypoint(path):
    _real_path(path)
    try:
        tree = ast.parse(path.read_bytes(), filename=str(path))
    except (OSError, SyntaxError, ValueError, RecursionError) as exc:
        raise CatalogError(f"{path}: {exc}") from exc
    runs = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "run"]
    if len(runs) != 1 or not isinstance(runs[0], ast.AsyncFunctionDef):
        raise CatalogError(f"{path}: define one top-level async def run(episode)")
    args = runs[0].args
    positional = args.posonlyargs + args.args
    if len(positional) != 1 or args.vararg or args.kwarg or args.kwonlyargs:
        raise CatalogError(f"{path}: run must accept one positional episode argument")


def _load_entry(directory):
    task_id = directory.name
    _real_path(directory, directory=True)
    required = {"task.json", "fixtures.json", "README.md", "task.py"}
    missing = required.difference(p.name for p in directory.iterdir())
    if missing:
        raise CatalogError(f"{directory}: missing required files (case-sensitive): " + ", ".join(sorted(missing)))
    manifest = directory / "task.json"
    data = _read_json(manifest)
    _check_fields(data, {"id", "version", "title", "description", "seeds"}, manifest)
    if data["id"] != task_id:
        raise CatalogError(f"{manifest}: id must match directory name {task_id!r}")
    if type(data["version"]) is not int or data["version"] < 1:
        raise CatalogError(f"{manifest}: version must be a positive integer")
    for field in ("title", "description"):
        if not isinstance(data[field], str) or not data[field].strip():
            raise CatalogError(f"{manifest}: {field} must be nonempty text")
    seeds = data["seeds"]
    if not isinstance(seeds, list) or not seeds or any(type(s) is not int for s in seeds):
        raise CatalogError(f"{manifest}: seeds must be a nonempty list of integers")
    if len(set(seeds)) != len(seeds):
        raise CatalogError(f"{manifest}: seeds must be unique")
    _real_path(directory / "README.md")
    _check_entrypoint(directory / "task.py")
    fixtures = _fixtures(directory / "fixtures.json", set(seeds))
    return TaskSpec(task_id, data["version"], data["title"], data["description"], tuple(seeds),
                    directory.resolve(), fixtures)


def load_task(root, task_id, *, reserved=()):
    """Read and validate one unit; root is the extra_benchmarks directory."""
    root = Path(root)
    _check_id(task_id, reserved)
    _real_path(root, directory=True)
    if not any(p.name == task_id for p in root.iterdir()):
        raise CatalogError(f"{root / task_id}: task directory not found (IDs are case-sensitive)")
    return _load_entry(root / task_id)


def load_catalog(root, *, reserved=()):
    """List valid units by ID; report malformed units together."""
    root = Path(root)
    _real_path(root, directory=True)
    reserved = tuple(reserved)
    catalog = {}
    errors = []
    for entry in sorted(root.iterdir()):
        if entry.name.startswith(".") or entry.name == "__pycache__":
            continue
        if not entry.is_symlink() and not entry.is_dir():
            continue
        try:
            _check_id(entry.name, reserved)
            catalog[entry.name] = _load_entry(entry)
        except CatalogError as exc:
            errors.append(str(exc))
    if errors:
        raise CatalogError("\n".join(errors))
    return catalog
