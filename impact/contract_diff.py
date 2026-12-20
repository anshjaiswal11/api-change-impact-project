import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from threading import BoundedSemaphore
from time import monotonic
from typing import Iterator, NamedTuple
from urllib.parse import unquote


class ResponseKey(NamedTuple):
    method: str
    path_template: str
    status_code: int


@dataclass(frozen=True)
class FieldChange:
    field: str
    change: str
    types_added: tuple[str, ...] = ()
    types_removed: tuple[str, ...] = ()


class InvalidSpec(ValueError):
    pass


class DiffUnavailable(RuntimeError):
    pass


def resolve_pointer(document: dict, reference: str):
    if reference == "#":
        return document
    if not reference.startswith("#/"):
        raise InvalidSpec("Only bundled internal JSON Pointer references are supported.")
    node = document
    try:
        for part in unquote(reference[2:], errors="strict").split("/"):
            if re.search(r"~(?![01])", part):
                raise ValueError
            key = part.replace("~1", "/").replace("~0", "~")
            if isinstance(node, list):
                if not re.fullmatch(r"0|[1-9][0-9]*", key):
                    raise ValueError
                node = node[int(key)]
            else:
                node = node[key]
    except (ValueError, TypeError, KeyError, IndexError):
        raise InvalidSpec("An internal OpenAPI reference could not be resolved.") from None
    return node


def _serialize_spec(spec: dict) -> str:
    version = spec.get("openapi")
    if not isinstance(version, str) or not re.fullmatch(r"3\.[01]\.\d+", version):
        raise InvalidSpec("Expected a bundled OpenAPI 3.0 or 3.1 document.")
    if not isinstance(spec.get("paths"), dict):
        raise InvalidSpec("The OpenAPI document must include a paths object.")

    references = set()
    stack = [(spec, 0)]
    nodes = 0
    while stack:
        node, depth = stack.pop()
        nodes += 1
        if depth > 64 or nodes > 100_000:
            raise InvalidSpec("The OpenAPI document exceeds the supported nesting or structure limit.")
        if isinstance(node, dict):
            for name in ("$ref", "$dynamicRef", "$recursiveRef"):
                if name in node:
                    if not isinstance(node[name], str):
                        raise InvalidSpec("OpenAPI references must be strings.")
                    references.add(node[name])
            stack.extend((value, depth + 1) for value in node.values())
        elif isinstance(node, list):
            stack.extend((value, depth + 1) for value in node)
    for reference in references:
        resolve_pointer(spec, reference)

    try:
        content = json.dumps(spec, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError, RecursionError):
        raise InvalidSpec("The OpenAPI document must be valid JSON.") from None
    if len(content) > 1_000_000:
        raise InvalidSpec("Each serialized OpenAPI document must be at most 1 MB.")
    return content


def _pointer_segment(name: str) -> str:
    return name.replace("~", "~0").replace("/", "~1")


def _field_changes(schema: dict, parent: str = "") -> Iterator[FieldChange]:
    properties = schema.get("properties", {})
    for name in properties.get("deleted", []):
        yield FieldChange(f"{parent}/{_pointer_segment(name)}", "field_removed")

    for name, property_diff in properties.get("modified", {}).items():
        pointer = f"{parent}/{_pointer_segment(name)}"
        types = property_diff.get("type", {})
        if types:
            yield FieldChange(
                pointer,
                "field_type_changed",
                tuple(sorted(types.get("added", []))),
                tuple(sorted(types.get("deleted", []))),
            )
        yield from _field_changes(property_diff, pointer)


def _read_changes(diff: dict) -> dict[ResponseKey, list[FieldChange]]:
    changes = {}
    for path, path_diff in diff.get("paths", {}).get("modified", {}).items():
        for method, operation in path_diff.get("operations", {}).get("modified", {}).items():
            for status, response in operation.get("responses", {}).get("modified", {}).items():
                if not re.fullmatch(r"2[0-9]{2}", status):
                    continue
                content = response.get("content", {}).get("modified", {})
                fields = list(_field_changes(content.get("application/json", {}).get("schema", {})))
                if fields:
                    changes[ResponseKey(method, path, int(status))] = sorted(
                        fields, key=lambda field: (field.field, field.change)
                    )
    return changes


class ContractDiff:
    def __init__(self, executable: str):
        self.executable = executable
        self._slots = BoundedSemaphore(2)

    def compare(self, baseline: dict, candidate: dict) -> dict[ResponseKey, list[FieldChange]]:
        diff, _, _ = self.structured_diff(baseline, candidate)
        try:
            return _read_changes(diff)
        except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
            raise DiffUnavailable("oasdiff returned an unexpected diff format.") from None

    def structured_diff(
        self, baseline: dict, candidate: dict, *, validate: bool = False,
    ) -> tuple[dict, str, str]:
        base_json, candidate_json = _serialize_spec(baseline), _serialize_spec(candidate)
        if not self._slots.acquire(blocking=False):
            raise DiffUnavailable("Contract comparison is busy. Retry shortly.")
        try:
            raw = self._run_diff(base_json, candidate_json, validate=validate)
        finally:
            self._slots.release()
        return raw, sha256(base_json.encode()).hexdigest(), sha256(candidate_json.encode()).hexdigest()

    def _run_diff(self, baseline: str, candidate: str, *, validate: bool) -> dict:
        deadline = monotonic() + 15
        with tempfile.TemporaryDirectory(prefix="api-impact-") as directory:
            root = Path(directory)
            (root / "baseline.json").write_text(baseline, encoding="utf-8")
            (root / "candidate.json").write_text(candidate, encoding="utf-8")
            (root / "config.yaml").write_text("{}\n", encoding="utf-8")
            command = [self.executable, "--config", "config.yaml"]
            safe_flags = ["--format", "json", "--allow-external-refs=false"]
            environment = {
                key: value for key, value in os.environ.items()
                if key.upper() in {"SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL"}
            }
            try:
                if validate:
                    for spec in ("baseline.json", "candidate.json"):
                        result = subprocess.run(
                            [*command, "validate", *safe_flags, spec], cwd=root, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=environment,
                            timeout=max(0.001, deadline - monotonic()), check=False,
                        )
                        if result.returncode < 0:
                            raise DiffUnavailable("The OpenAPI validation did not complete.")
                        if result.returncode:
                            raise InvalidSpec(f"The {spec[:-5]} document did not pass OpenAPI validation.")
                with (root / "diff.json").open("w+b") as output:
                    result = subprocess.run(
                        [*command, "diff", *safe_flags, "--include-path-params=true", "baseline.json", "candidate.json"],
                        cwd=root, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL, env=environment,
                        timeout=max(0.001, deadline - monotonic()), check=False,
                    )
                    if result.returncode < 0:
                        raise DiffUnavailable("The OpenAPI comparison did not complete.")
                    if result.returncode:
                        raise InvalidSpec("oasdiff could not compare these documents. Check syntax and bundled references.")
                    output.seek(0)
                    content = output.read(8_000_001)
                # The breaking command includes compatibility checks absent from the structured diff.
                rules = []
                if validate and baseline != candidate:
                    with (root / "breaking.json").open("w+b") as output:
                        result = subprocess.run(
                            [*command, "breaking", *safe_flags, "baseline.json", "candidate.json"],
                            cwd=root, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL,
                            env=environment, timeout=max(0.001, deadline - monotonic()), check=False,
                        )
                        if result.returncode:
                            raise DiffUnavailable("The compatibility check did not complete.")
                        output.seek(0)
                        raw = output.read(4_000_001)
                        if len(raw) > 4_000_000:
                            raise InvalidSpec("Compatibility output exceeds the supported size.")
                        try:
                            rules = json.loads(raw)
                            if not isinstance(rules, list) or not all(isinstance(r, dict) and r.get("id") for r in rules):
                                raise ValueError
                        except (ValueError, RecursionError):
                            raise DiffUnavailable("Unexpected compatibility output.") from None
            except (OSError, subprocess.TimeoutExpired):
                raise DiffUnavailable("The OpenAPI comparison did not complete.") from None

        if len(content) > 8_000_000:
            raise InvalidSpec("The structured OpenAPI diff exceeds the supported size.")
        try:
            diff = json.loads(content)
            if not isinstance(diff, dict):
                raise ValueError("Expected a diff object.")
            if rules:
                diff["_breaking"] = rules
            return diff
        except (ValueError, RecursionError):
            raise DiffUnavailable("oasdiff returned an unexpected diff format.") from None
