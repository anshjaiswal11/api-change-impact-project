from dataclasses import dataclass
from datetime import date
from hashlib import sha256

from pydantic import ValidationError

from .contract_diff import ContractDiff, InvalidSpec, _pointer_segment, resolve_pointer
from .lifecycle_models import Component, LifecycleChange, LifecyclePreview, LifecycleQuery, documentation_url
from .normalization import normalize


_METHODS = {"get", "head", "post", "put", "patch", "delete", "options", "trace"}
_MAX_COMPONENTS = 6000
_MAX_TRAVERSAL = 30_000


def component_key(component: Component) -> str:
    return sha256(component.model_dump_json().encode()).hexdigest()


@dataclass(frozen=True)
class Declaration:
    component: Component
    deprecated: bool
    announced_on: date | None
    sunset_on: date | None
    replacement: Component | None
    url: str | None

    @property
    def managed(self) -> bool:
        return self.deprecated or self.sunset_on is not None

    def event(self, kind: str) -> LifecycleChange:
        return LifecycleChange(
            event=kind, component=self.component, announced_on=self.announced_on, sunset_on=self.sunset_on,
            replacement=self.replacement, documentation_url=self.url,
        )


def _date(value: object) -> date | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError
    day = date.fromisoformat(value)
    if day.isoformat() != value:
        raise ValueError
    return day


class Catalog:
    def __init__(self, spec: dict, version: str):
        self.spec = spec
        self.version = version
        self.visits = 0
        self.items: dict[str, Declaration] = {}

    def walk_ref(self, raw, ancestors: frozenset[str] = frozenset()) -> tuple[dict, frozenset[str]]:
        self.visits += 1
        if self.visits > _MAX_TRAVERSAL:
            raise InvalidSpec("Lifecycle analysis exceeds the supported traversal size.")
        while isinstance(raw, dict) and "$ref" in raw:
            reference = raw["$ref"]
            if reference in ancestors or len(ancestors) >= 48:
                return {}, ancestors
            ancestors = ancestors | {reference}
            target = resolve_pointer(self.spec, reference)
            raw = {**target, **{key: value for key, value in raw.items() if key != "$ref"}} if isinstance(target, dict) else {}
        return (raw if isinstance(raw, dict) else {}), ancestors

    def add(self, node: dict, kind: str, **selector) -> None:
        component = Component(kind=kind, api_version=self.version, **selector)
        if len(self.items) >= _MAX_COMPONENTS:
            raise InvalidSpec("Lifecycle analysis exceeds the supported number of components.")
        sunset = _date(node.get("x-sunset"))
        announced = _date(node.get("x-deprecated-on"))
        if announced and sunset and sunset < announced:
            raise InvalidSpec("A sunset date precedes its deprecation announcement.")
        raw_replacement = node.get("x-replacement")
        replacement = Component.model_validate({"api_version": self.version, **raw_replacement}) if raw_replacement is not None else None
        if replacement == component:
            raise InvalidSpec("A replacement must identify a different component.")
        item = Declaration(
            component, node.get("deprecated") is True or node.get("x-deprecated") is True,
            announced, sunset, replacement, documentation_url(node.get("x-migration-url")),
        )
        key = component_key(component)
        prior = self.items.get(key)
        # A field may appear in more than one composition branch.
        if not prior or item.managed and not prior.managed:
            self.items[key] = item
        elif prior.managed and item.managed and prior != item:
            raise InvalidSpec("A lifecycle component has conflicting declarations across schema branches.")

    def schema(self, raw, kind: str, prefix: str, references: frozenset[str], depth: int = 0, **selector) -> None:
        if depth >= 48:
            return
        node, references = self.walk_ref(raw, references)
        if not node:
            return
        if prefix:
            self.add(node, kind, pointer=prefix, **selector)
        for name, property_schema in node.get("properties", {}).items():
            self.schema(property_schema, kind, f"{prefix}/{_pointer_segment(name)}", references, depth + 1, **selector)
        if "items" in node:
            self.schema(node["items"], kind, f"{prefix}/*", references, depth + 1, **selector)
        for composition in ("allOf", "oneOf", "anyOf"):
            for branch in node.get(composition, []):
                self.schema(branch, kind, prefix, references, depth + 1, **selector)

    def operations(self) -> dict[str, Declaration]:
        self.add(self.spec.get("info", {}), "api_version")
        for name, raw in self.spec.get("components", {}).get("schemas", {}).items():
            self.schema(raw, "schema_component", f"/{_pointer_segment(name)}", frozenset())
        for template, raw in self.spec["paths"].items():
            if not template.startswith("/"):
                continue
            path, _ = self.walk_ref(raw)
            for method, operation in path.items():
                if method not in _METHODS:
                    continue
                selector = {"path_template": template, "method": method.upper()}
                self.add(operation, "endpoint", **selector)
                parameters = {}
                for raw_parameter in [*path.get("parameters", []), *operation.get("parameters", [])]:
                    parameter, _ = self.walk_ref(raw_parameter)
                    if parameter:
                        name, location = parameter["name"], parameter["in"]
                        parameters[(location, name.lower() if location == "header" else name)] = parameter
                for (location, name), parameter in parameters.items():
                    kind = "header" if location == "header" else "request_parameter"
                    self.add(parameter, kind, pointer=f"/{_pointer_segment(name)}",
                             location="request" if kind == "header" else location, **selector)
                for status, raw_response in operation.get("responses", {}).items():
                    response, references = self.walk_ref(raw_response)
                    for name, raw_header in response.get("headers", {}).items():
                        header, _ = self.walk_ref(raw_header)
                        self.add(header, "header", pointer=f"/{_pointer_segment(name.lower())}", location="response",
                                 response_status=status, **selector)
                    for media, content in response.get("content", {}).items():
                        self.schema(content.get("schema"), "response_field", "", references,
                                    response_status=status, media_type=media, **selector)
        return self.items


def compare_lifecycle(diff: ContractDiff, query: LifecycleQuery) -> LifecyclePreview:
    raw, baseline_digest, candidate_digest = diff.structured_diff(query.baseline, query.candidate, validate=True)
    technical = normalize(raw, query.baseline, query.candidate)
    added_operations = {
        (change.method, change.path_template) for change in technical
        if change.change_type in ("endpoint_added", "method_added")
    }
    try:
        version = query.api_version or query.baseline["info"]["version"]
        before, after = Catalog(query.baseline, version).operations(), Catalog(query.candidate, version).operations()
        events = []
        for key in sorted(before.keys() | after.keys()):
            previous, current = before.get(key), after.get(key)
            if current is None:
                if previous.managed and previous.component.kind != "api_version":
                    events.append(previous.event("removed"))
                continue
            if current.deprecated and not (previous and previous.deprecated):
                events.append(current.event("deprecated"))
            if current.sunset_on and (not previous or current.sunset_on != previous.sunset_on):
                events.append(current.event("sunset_announced").model_copy(update={
                    "previous_sunset_on": previous.sunset_on if previous else None,
                }))
            elif previous and previous.sunset_on and current.sunset_on is None:
                events.append(current.event("sunset_cancelled").model_copy(update={"previous_sunset_on": previous.sunset_on}))
            replacement = current.replacement
            if current.managed and replacement and replacement.kind == "endpoint":
                if (replacement.method, replacement.path_template) in added_operations or (
                    previous and previous.replacement != replacement
                    and component_key(replacement) in after
                ):
                    events.append(current.event("replacement_introduced"))
            if len(events) > 300:
                raise InvalidSpec("Split the lifecycle comparison into documents with at most 300 lifecycle changes.")
    except InvalidSpec:
        raise
    except (ValidationError, ValueError, TypeError, KeyError, AttributeError):
        raise InvalidSpec("The specification contains invalid lifecycle declarations.") from None
    return LifecyclePreview(
        changes=events, baseline_sha256=baseline_digest, candidate_sha256=candidate_digest,
        baseline_git_sha=query.baseline_git_sha, candidate_git_sha=query.candidate_git_sha,
    )
