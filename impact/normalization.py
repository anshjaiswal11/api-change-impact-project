from dataclasses import dataclass, replace
from hashlib import sha256
import json
from typing import Iterator, Literal

from .contract_diff import DiffUnavailable, InvalidSpec, _pointer_segment, resolve_pointer
from .models import Method, NormalizedChange


MAX_FINDINGS = 300
_METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE"}
Severity = Literal["breaking", "potentially_breaking", "non_breaking"]


@dataclass(frozen=True)
class Location:
    method: Method
    path: str
    schema: Literal["operation", "request", "response"] = "operation"
    status: str | None = None
    media: str | None = None
    pointer: str = ""
    array_depth: int = 0

    def child(self, name: str) -> "Location":
        return replace(self, pointer=f"{self.pointer}/{_pointer_segment(name)}")

    def change(
        self, kind: str, severity: Severity, description: str, *, discriminator: str = "",
        metadata: dict | None = None, old_type: list[str] | None = None, new_type: list[str] | None = None,
    ) -> NormalizedChange:
        identity = (
            self.method, self.path, self.schema, self.status, self.media, self.pointer,
            self.array_depth, kind, discriminator,
        )
        details = {"array_item_depth": self.array_depth} if self.array_depth else {}
        details.update(metadata or {})
        return NormalizedChange(
            change_id=sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest(),
            change_type=kind, severity=severity, breaking=severity != "non_breaking",
            method=self.method, path_template=self.path, field_path=self.pointer or None,
            schema_location=self.schema, status_code=self.status, media_type=self.media,
            old_type=old_type or [], new_type=new_type or [], description=description, metadata=details,
        )


def _dereference(node: dict, document: dict) -> dict:
    visited = set()
    while isinstance(node, dict) and "$ref" in node:
        reference = node["$ref"]
        if reference in visited:
            return {}
        visited.add(reference)
        node = resolve_pointer(document, reference)
    return node if isinstance(node, dict) else {}


def _path_methods(document: dict, path: str) -> Iterator[Method]:
    item = _dereference(document["paths"].get(path, {}), document)
    yield from sorted(name.upper() for name in item if name.upper() in _METHODS)


def _enum_values(values: list) -> list:
    return sorted(values, key=lambda value: json.dumps(value, sort_keys=True))


def _only_unchanged_xml(delta: dict) -> bool:
    """oasdiff 1.45.0 can emit identical XML metadata under nested array items."""
    for key, value in delta.items():
        if key == "XML" and isinstance(value, dict) and value.keys() == {"from", "to"}:
            if value["from"] == value["to"]:
                continue
        if key == "items" and _only_unchanged_xml(value):
            continue
        if key == "properties" and value.keys() == {"modified"}:
            if all(_only_unchanged_xml(child) for child in value["modified"].values()):
                continue
        return False
    return True


def _schema_changes(schema: dict, location: Location) -> Iterator[NormalizedChange]:
    request = location.schema == "request"
    if schema.get("schemaAdded"):
        yield location.change("schema_added", "potentially_breaking" if request else "non_breaking", "Schema added.")
    if schema.get("schemaDeleted"):
        yield location.change("schema_removed", "non_breaking" if request else "potentially_breaking", "Schema removed.")
    required = schema.get("required", {})
    required_added = set(required.get("added", ()))
    properties = schema.get("properties", {})
    for name in properties.get("deleted", ()):
        yield location.child(name).change("property_removed", "potentially_breaking", "Schema property removed.")
    for name in properties.get("added", ()):
        yield location.child(name).change(
            "property_added", "potentially_breaking" if request and name in required_added else "non_breaking",
            "Schema property added.", metadata={"newly_required": name in required_added},
        )
    for direction, names in (("added", required_added), ("removed", required.get("deleted", ()))):
        for name in names:
            tighter = direction == "added"
            yield location.child(name).change(
                "required_changed", "potentially_breaking" if tighter == request else "non_breaking",
                "Property requiredness changed.", metadata={"required_before": not tighter, "required_after": tighter},
            )

    types = schema.get("type", {})
    removed_types, added_types = sorted(types.get("deleted", ())), sorted(types.get("added", ()))
    if set(removed_types + added_types) - {"null"}:
        yield location.change(
            "type_changed", "potentially_breaking", "Schema type changed.",
            old_type=removed_types, new_type=added_types,
        )
    nullable = schema.get("nullable")
    if nullable or "null" in removed_types or "null" in added_types:
        was = nullable.get("from") is True if nullable else "null" in removed_types
        now = nullable.get("to") is True if nullable else "null" in added_types
        yield location.change(
            "nullable_changed", "potentially_breaking" if now != request else "non_breaking",
            "Schema nullability changed.", metadata={"nullable_before": was, "nullable_after": now},
        )
    enum = schema.get("enum")
    if enum:
        removed, added = _enum_values(enum.get("deleted", [])), _enum_values(enum.get("added", []))
        introduced, dropped = enum.get("enumAdded") is True, enum.get("enumDeleted") is True
        narrows_request = not dropped and (introduced or bool(removed))
        yield location.change(
            "enum_changed", "potentially_breaking" if not request or narrows_request else "non_breaking",
            "Allowed enum values changed.", metadata={
                "values_removed": removed, "values_added": added,
                "constraint_added": introduced, "constraint_removed": dropped,
            },
        )
    for keyword in ("oneOf", "anyOf", "allOf"):
        if branches := schema.get(keyword):
            yield location.change(
                "composition_changed", "potentially_breaking", f"Schema {keyword} composition changed.",
                discriminator=keyword, metadata={
                    "keyword": keyword,
                    "branches_added": len(branches.get("added", ())),
                    "branches_removed": len(branches.get("deleted", ())),
                    "branches_modified": len(branches.get("modified", ())),
                },
            )
    if (items := schema.get("items")) and not _only_unchanged_xml(items):
        yield location.change("array_items_changed", "potentially_breaking", "Array item schema changed.")
        yield from _schema_changes(items, replace(location.child("*"), array_depth=location.array_depth + 1))
    for name, child in properties.get("modified", {}).items():
        yield from _schema_changes(child, location.child(name))


def _content_changes(content: dict, location: Location) -> Iterator[NormalizedChange]:
    for media in content.get("deleted", ()):
        yield replace(location, media=media).change(
            "content_type_removed", "breaking", "Supported content type removed.",
        )
    for media in content.get("added", ()):
        yield replace(location, media=media).change(
            "content_type_added", "non_breaking", "Supported content type added.",
        )
    for media, media_diff in content.get("modified", {}).items():
        yield from _schema_changes(media_diff.get("schema", {}), replace(location, media=media))


def _operation_changes(operation: dict, where: Location, candidate: dict) -> Iterator[NormalizedChange]:
    request = replace(where, schema="request")
    body = operation.get("requestBody", {})
    if body.get("deleted"):
        yield request.change("request_body_removed", "potentially_breaking", "Request body removed.")
    if body.get("added"):
        item = _dereference(candidate["paths"].get(where.path, {}), candidate)
        candidate_op = item.get(where.method.lower(), {})
        required = _dereference(candidate_op.get("requestBody", {}), candidate).get("required") is True
        yield request.change(
            "request_body_added", "potentially_breaking" if required else "non_breaking",
            "Request body added.", metadata={"required_after": required},
        )
    if required_diff := body.get("required"):
        required = required_diff.get("to") is True
        yield request.change(
            "request_body_required_changed", "potentially_breaking" if required else "non_breaking",
            "Request body requiredness changed.", metadata={"required_after": required},
        )
    yield from _content_changes(body.get("content", {}), request)

    response = replace(where, schema="response")
    responses = operation.get("responses", {})
    for status in responses.get("deleted", ()):
        yield replace(response, status=status).change(
            "response_status_removed", "potentially_breaking", "Declared response status removed.",
        )
    for status in responses.get("added", ()):
        yield replace(response, status=status).change(
            "response_status_added", "potentially_breaking", "New response status can require client handling.",
        )
    for status, result in responses.get("modified", {}).items():
        yield from _content_changes(result.get("content", {}), replace(response, status=status))


def _changes(diff: dict, baseline: dict, candidate: dict) -> Iterator[NormalizedChange]:
    paths = diff.get("paths", {})
    for direction, document in (("deleted", baseline), ("added", candidate)):
        for path in paths.get(direction, ()):
            for method in _path_methods(document, path):
                removed = direction == "deleted"
                yield Location(method, path).change(
                    "endpoint_removed" if removed else "endpoint_added",
                    "breaking" if removed else "non_breaking",
                    "Endpoint path removed." if removed else "Endpoint path added.",
                )
    for path, path_diff in paths.get("modified", {}).items():
        operations = path_diff.get("operations", {})
        for direction in ("deleted", "added"):
            for method in operations.get(direction, ()):
                removed = direction == "deleted"
                yield Location(method, path).change(
                    "method_removed" if removed else "method_added",
                    "breaking" if removed else "non_breaking",
                    "HTTP method removed." if removed else "HTTP method added.",
                )
        for method, operation in operations.get("modified", {}).items():
            yield from _operation_changes(operation, Location(method, path), candidate)


def normalize(diff: dict, baseline: dict, candidate: dict) -> list[NormalizedChange]:
    changes: dict[str, NormalizedChange] = {}
    try:
        for change in _changes(diff, baseline, candidate):
            changes[change.change_id] = change
            if len(changes) > MAX_FINDINGS:
                raise InvalidSpec(f"Split this analysis into documents with at most {MAX_FINDINGS} findings.")
    except InvalidSpec:
        raise
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        raise DiffUnavailable("oasdiff returned an unexpected structured change.") from None
    return sorted(changes.values(), key=lambda change: (
        change.path_template, change.method, change.schema_location, change.status_code or "",
        change.media_type or "", change.field_path or "", change.change_type, change.change_id,
    ))
