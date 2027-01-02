from dataclasses import dataclass, replace
from hashlib import sha256
import json
import re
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
    for key, kind, keyword in (("maxLength", "max_length_changed", "maxLength"), ("min", "minimum_changed", "minimum")):
        if key in schema:
            old, new = schema[key].get("from"), schema[key].get("to")
            tighter = new is not None and (old is None or (new < old if key == "maxLength" else new > old))
            yield location.change(kind, "potentially_breaking" if tighter == request else "non_breaking",
                                  f"{keyword} changed.", metadata={"keyword": keyword, "before": old, "after": new})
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
    parameters = operation.get("parameters", {})
    for place in ("query", "header"):
        added = parameters.get("added", {}).get(place, [])
        path_item = _dereference(candidate["paths"].get(where.path, {}), candidate)
        declared = path_item.get("parameters", []) + path_item.get(where.method.lower(), {}).get("parameters", [])
        required = {p["name"] for node in declared if (p := _dereference(node, candidate)).get("in") == place
                    and p.get("required") is True and p["name"] in added}
        for name, delta in parameters.get("modified", {}).get(place, {}).items():
            if delta.get("required", {}).get("to") is True:
                required.add(name)
        for name in sorted(required):
            yield request.child(name).change("parameter_required", "breaking", f"Required {place} parameter.",
                                             discriminator=place, metadata={"in": place, "name": name})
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


def _matches(change: NormalizedChange, rule: dict) -> bool:
    if (change.method, change.path_template) != (rule.get("operation"), rule.get("path")):
        return False
    code = rule["id"]
    if code.startswith("api-path-removed") or code.startswith("api-operation-removed"):
        return change.change_type in {"endpoint_removed", "method_removed"}
    if not code.startswith(change.schema_location + "-") and not code.startswith("new-required-" + change.schema_location):
        return False
    words = re.findall(r"`([^`]+)`", rule.get("text", ""))
    if change.change_type == "parameter_required":
        return ("parameter" in code and "required" in code and
                words[:2] == [change.metadata["in"], change.metadata["name"]])
    if "parameter" in code or "header" in code:
        return False
    if change.status_code and change.status_code not in words:
        return False
    if change.field_path:
        path = change.field_path[1:].replace("~1", "/").replace("~0", "~")
        if path not in words:
            return False
    matches = {
        "property_removed": ("property-removed", "property-deleted"),
        "type_changed": ("type-changed", "type-updated"),
        "required_changed": ("required", "optional"),
        "nullable_changed": ("nullable",),
        "enum_changed": ("enum",),
        "max_length_changed": ("max-length",),
        "minimum_changed": ("-min-",),
        "response_status_removed": ("status-removed", "status-code-removed"),
        "response_status_added": ("status-added", "status-code-added"),
        "request_body_required_changed": ("body-became-required",),
        "request_body_added": ("body-added",),
        "request_body_removed": ("body-removed",),
        "content_type_removed": ("media-type-removed", "content-type-removed"),
    }
    return any(term in code for term in matches.get(change.change_type, ()))


def _merge_rules(changes: dict, diff: dict, links: dict, gaps: set[str]) -> None:
    # Do not infer an operation, field or consumer from ambiguous free text.
    indexed = list(changes.values())
    if len(diff.get("_breaking", [])) > 1500:
        raise InvalidSpec("Split this analysis into smaller documents with fewer compatibility rules.")
    for rule in diff.get("_breaking", []):
        method, path, code = rule.get("operation"), rule.get("path"), rule["id"]
        if method not in _METHODS or not path:
            links.setdefault("unscoped", set()).add(code)
            gaps.add(f"Unscoped compatibility rule: {code}")
            continue
        hits = [c for c in indexed if _matches(c, rule)]
        if len(hits) == 1:
            change = hits[0]
            if not change.breaking:
                changes[change.change_id] = change.model_copy(update={"breaking": True, "severity": "potentially_breaking"})
        else:
            gaps.add(f"{method} {path} · compatibility rule requires review: {code}")
            change = Location(method, path).change(
                "compatibility_rule", "potentially_breaking", rule.get("text", code),
                discriminator=code + ":" + (rule.get("fingerprint") or rule.get("text", "")),
                metadata={"rule_id": code, "level": rule.get("level"), "fingerprint": rule.get("fingerprint")})
            changes[change.change_id] = change
        links.setdefault(change.change_id, set()).add(code)
        if len(changes) > MAX_FINDINGS:
            raise InvalidSpec("Split this analysis into smaller contracts.")


def _gaps(raw: dict, baseline: dict, candidate: dict) -> set[str]:
    gaps = set()
    components = raw.get("components", {})
    modified = components.get("schemas", {}).get("modified", {})
    covered = set()

    def check(node, allowed, where):
        for key in node.keys() - set(allowed):
            if key == "XML" and _only_unchanged_xml({key: node[key]}):
                continue
            gaps.add(f"{where} · unsupported {key}")

    def schema(node, where, before, after):
        # oasdiff repeats reusable schema changes at each affected operation.
        # Match both the actual reference and the entire operation delta.
        if not node:
            return
        ref = before.get("$ref") if isinstance(before, dict) else None
        prefix = "#/components/schemas/"
        if ref and isinstance(after, dict) and ref == after.get("$ref") and ref.startswith(prefix):
            name = ref[len(prefix):]
            if name in modified and modified[name] == node:
                covered.add(name)
        before = _dereference(before, baseline)
        after = _dereference(after, candidate)
        check(node, ("schemaAdded", "schemaDeleted", "properties", "required", "type", "nullable",
                     "enum", "items", "maxLength", "min"), where)
        for name, child in node.get("properties", {}).get("modified", {}).items():
            schema(child, where + "/" + _pointer_segment(name),
                   before.get("properties", {}).get(name, {}), after.get("properties", {}).get(name, {}))
        if "items" in node:
            schema(node["items"], where + "/*", before.get("items", {}), after.get("items", {}))

    def content(node, where, before, after):
        before = _dereference(before, baseline).get("content", {})
        after = _dereference(after, candidate).get("content", {})
        check(node, ("added", "deleted", "modified"), where)
        for media, item in node.get("modified", {}).items():
            check(item, ("schema",), where + " " + media)
            schema(item.get("schema", {}), where + " " + media,
                   before.get(media, {}).get("schema", {}), after.get(media, {}).get("schema", {}))

    check(raw, ("paths", "_breaking", "info", "components"), "Document")
    check(components, ("schemas",), "Components")
    check(components.get("schemas", {}), ("modified",), "Component schemas")
    check(raw.get("paths", {}), ("added", "deleted", "modified"), "Paths")
    for path, delta in raw.get("paths", {}).get("modified", {}).items():
        check(delta, ("operations",), path)
        check(delta.get("operations", {}), ("added", "deleted", "modified"), path + " operations")
        for method, op in delta.get("operations", {}).get("modified", {}).items():
            where = f"{method} {path}"
            check(op, ("requestBody", "responses", "parameters"), where)
            params = op.get("parameters", {})
            check(params, ("modified", "added"), where + " parameters")
            for loc, fields in params.get("modified", {}).items():
                for name, d in fields.items():
                    if loc not in ("query", "header") or set(d) != {"required"} or d["required"].get("to") is not True:
                        gaps.add(f"{where} · unsupported {loc} parameter {name}")
            if params.get("added"):
                required = {(c.metadata["in"], c.metadata["name"]) for c in
                            _operation_changes({"parameters": params}, Location(method, path), candidate)}
                for loc, fields in params["added"].items():
                    for name in fields:
                        if (loc, name) not in required:
                            gaps.add(f"{where} · unsupported added {loc} parameter {name}")
            body = op.get("requestBody", {})
            check(body, ("added", "deleted", "required", "content"), where + " request")
            previous = _dereference(baseline["paths"].get(path, {}), baseline).get(method.lower(), {})
            current = _dereference(candidate["paths"].get(path, {}), candidate).get(method.lower(), {})
            content(body.get("content", {}), where + " request",
                    previous.get("requestBody", {}), current.get("requestBody", {}))
            check(op.get("responses", {}), ("added", "deleted", "modified"), where + " responses")
            for status, response in op.get("responses", {}).get("modified", {}).items():
                # Response descriptions are documentation, independent of the
                # status, content and schema changes that affect an integration.
                check(response, ("content", "description"), where + " response " + status)
                content(response.get("content", {}), where + " response " + status,
                        previous.get("responses", {}).get(status, {}), current.get("responses", {}).get(status, {}))
    for name in modified.keys() - covered:
        gaps.add(f"Component schema {name} · change not fully traced to an operation")
    return gaps


def operations(document: dict) -> list:
    routes = []
    for path, item in document["paths"].items():
        if not path.startswith("/") or len(path) > 512 or re.search(r"[\s?#]", path):
            continue
        for method in _path_methods(document, path):
            for status in _dereference(item, document)[method.lower()].get("responses", {}):
                if re.fullmatch("2[0-9]{2}", status):
                    routes.append((method, path, int(status)))
    return routes


def _contract_without_descriptions(document: dict) -> dict:
    """Ignore only documented metadata at its actual OpenAPI location."""
    result = {k: v for k, v in document.items() if k != "info"}
    paths = result["paths"] = {}
    for path, item in document["paths"].items():
        if not path.startswith("/") or not isinstance(item, dict):
            paths[path] = item
            continue
        paths[path] = item.copy()
        for key, op in item.items():
            if key.upper() not in _METHODS or not isinstance(op, dict) or not isinstance(op.get("responses"), dict):
                continue
            responses = {
                code: {k: v for k, v in response.items() if k != "description"}
                if isinstance(response, dict) and not code.startswith("x-") else response
                for code, response in op["responses"].items()
            }
            paths[path][key] = dict(op, responses=responses)
    return result


def normalize(diff: dict, baseline: dict, candidate: dict, *, rules=None, gaps=None) -> list[NormalizedChange]:
    changes: dict[str, NormalizedChange] = {}
    try:
        for change in _changes(diff, baseline, candidate):
            changes[change.change_id] = change
            if len(changes) > MAX_FINDINGS:
                raise InvalidSpec(f"Split this analysis into documents with at most {MAX_FINDINGS} findings.")
        links = {}
        issues = _gaps(diff, baseline, candidate)
        _merge_rules(changes, diff, links, issues)
        if not changes and baseline != candidate and (
            _contract_without_descriptions(baseline) != _contract_without_descriptions(candidate)
        ):
            issues.add("Documents differ beyond normalized coverage.")
        if gaps is not None:
            gaps.extend(sorted(issues)[:100])
            if len(issues) > 100:
                gaps.append(f"{len(issues) - 100} more coverage gaps. Split the analysis.")
        if rules is not None:
            rules.update({key: sorted(value) for key, value in links.items()})
    except InvalidSpec:
        raise
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        raise DiffUnavailable("oasdiff returned an unexpected structured change.") from None
    return sorted(changes.values(), key=lambda change: (
        change.path_template, change.method, change.schema_location, change.status_code or "",
        change.media_type or "", change.field_path or "", change.change_type, change.change_id,
    ))
