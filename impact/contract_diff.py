import json
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, NamedTuple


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


def _serialize_spec(spec: dict) -> str:
    version = spec.get("openapi")
    if not isinstance(version, str) or not re.fullmatch(r"3\.[01]\.\d+", version):
        raise InvalidSpec("Expected a bundled OpenAPI 3.0 or 3.1 document.")
    if not isinstance(spec.get("paths"), dict):
        raise InvalidSpec("The OpenAPI document must include a paths object.")

    try:
        content = json.dumps(spec, ensure_ascii=True, allow_nan=False)
    except (ValueError, RecursionError):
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

    def compare(self, baseline: dict, candidate: dict) -> dict[ResponseKey, list[FieldChange]]:
        base_json = _serialize_spec(baseline)
        candidate_json = _serialize_spec(candidate)
        with tempfile.TemporaryDirectory(prefix="api-impact-") as directory:
            root = Path(directory)
            (root / "baseline.json").write_text(base_json, encoding="utf-8")
            (root / "candidate.json").write_text(candidate_json, encoding="utf-8")
            try:
                result = subprocess.run(
                    [
                        self.executable, "diff", "--format", "json",
                        "--allow-external-refs=false", "--include-path-params=true",
                        "baseline.json", "candidate.json",
                    ],
                    cwd=root,
                    capture_output=True,
                    encoding="utf-8",
                    timeout=15,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired, UnicodeError):
                raise DiffUnavailable("The OpenAPI comparison did not complete.") from None

        if result.returncode:
            if result.returncode < 0:
                raise DiffUnavailable("The OpenAPI comparison did not complete.")
            raise InvalidSpec("oasdiff could not compare these documents. Check syntax and use bundled internal references.")
        try:
            diff = json.loads(result.stdout)
            if not isinstance(diff, dict):
                raise ValueError("Expected a diff object.")
            return _read_changes(diff)
        except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
            raise DiffUnavailable("oasdiff returned an unexpected diff format.") from None
