import os
import shutil
import subprocess
from copy import deepcopy
from pathlib import Path

import pytest

from impact.contract_diff import ContractDiff, DiffUnavailable, InvalidSpec
from impact.normalization import normalize


def contract(paths, *, version="3.0.3"):
    return {"openapi": version, "info": {"title": "Schema test", "version": "0.1.0"}, "paths": paths}


def response(schema):
    return {"description": "OK", "content": {"application/json": {"schema": schema}}}


def operation(schema, *, request=False):
    result = {"responses": {"200": response(schema)}}
    if request:
        result["requestBody"] = {"content": {"application/json": {"schema": schema}}}
    return result


@pytest.fixture
def analyzer():
    binary = shutil.which(os.environ.get("OASDIFF_BIN", "oasdiff"))
    assert binary, "Install oasdiff 1.45.0 before running the suite."
    return ContractDiff(str(Path(binary).resolve()))


def test_structured_diff_normalizes_nested_request_and_response_changes(analyzer):
    previous = {
        "type": "object", "required": ["previously_required"], "properties": {
            "renamed_old": {"type": "boolean"},
            "previously_required": {"type": "string"},
            "nested": {"type": "object", "properties": {
                "a/b~c": {"type": "integer", "nullable": True, "enum": [1, 2]},
                "array": {"type": "array", "items": {"type": "string"}},
            }},
            "all": {"allOf": [{"type": "string"}, {"maxLength": 100}]},
            "any": {"anyOf": [{"type": "string"}, {"type": "integer"}]},
            "one": {"oneOf": [{"type": "string"}, {"type": "integer"}]},
        },
    }
    current = deepcopy(previous)
    current["required"] = ["required_new"]
    properties = current["properties"]
    properties["renamed_new"] = properties.pop("renamed_old")
    properties["required_new"] = {"type": "integer"}
    properties["nested"]["properties"].update({
        "a/b~c": {"type": "string", "enum": ["one"]}, "array": {"type": "array", "items": {"type": "integer"}},
    })
    properties["all"]["allOf"][1]["maxLength"] = 90
    properties["any"]["anyOf"].append({"type": "boolean"})
    properties["one"]["oneOf"][0] = {"type": "boolean"}
    old_operation = operation(previous, request=True)
    old_operation["responses"]["200"]["content"]["application/xml"] = {"schema": {"type": "string"}}
    old_operation["responses"]["201"] = response(previous)
    new_operation = operation(current, request=True)
    new_operation["requestBody"]["required"] = True
    new_operation["responses"]["202"] = response(current)
    baseline = contract({
        "/test": {"post": old_operation, "get": operation(previous)},
        "/removed": {"get": operation(previous)},
        "/removed-body": {"post": operation(previous, request=True)},
        "/add-body": {"post": operation(previous)},
    })
    required_body = operation(previous, request=True)
    required_body["requestBody"]["required"] = True
    candidate = contract({
        "/test": {"post": new_operation},
        "/removed-body": {"post": operation(previous)},
        "/add-body": {"post": required_body},
    })
    raw, baseline_hash, candidate_hash = analyzer.structured_diff(baseline, candidate, validate=True)
    changes = normalize(raw, baseline, candidate)
    assert baseline_hash != candidate_hash
    assert len({change.change_id for change in changes}) == len(changes)
    indexed = {(change.path_template, change.schema_location, change.field_path, change.change_type): change
               for change in changes}
    assert indexed["/removed", "operation", None, "endpoint_removed"].breaking
    assert indexed["/test", "operation", None, "method_removed"].method == "GET"
    assert indexed["/test", "response", None, "response_status_removed"].status_code == "201"
    assert indexed["/test", "response", None, "response_status_added"].status_code == "202"
    assert indexed["/test", "response", None, "content_type_removed"].media_type == "application/xml"
    assert indexed["/test", "request", None, "request_body_required_changed"].breaking
    assert indexed["/removed-body", "request", None, "request_body_removed"].breaking
    assert indexed["/add-body", "request", None, "request_body_added"].breaking
    for location in ("request", "response"):
        assert indexed["/test", location, "/renamed_old", "property_removed"].breaking
        assert not indexed["/test", location, "/renamed_new", "property_added"].breaking
        assert indexed["/test", location, "/nested/a~1b~0c", "type_changed"].new_type == ["string"]
        assert indexed["/test", location, "/nested/a~1b~0c", "enum_changed"].metadata["values_removed"] == [1, 2]
        assert indexed["/test", location, "/nested/a~1b~0c", "nullable_changed"].breaking == (location == "request")
        assert indexed["/test", location, "/required_new", "required_changed"].breaking == (location == "request")
        assert indexed["/test", location, "/previously_required", "required_changed"].breaking == (location == "response")
        assert indexed["/test", location, "/nested/array", "array_items_changed"].breaking
        child = indexed["/test", location, "/nested/array/*", "type_changed"]
        assert child.metadata == {"array_item_depth": 1}
        for key, keyword in (("all", "allOf"), ("any", "anyOf"), ("one", "oneOf")):
            assert indexed["/test", location, f"/{key}", "composition_changed"].metadata["keyword"] == keyword


def test_identical_xml_in_nested_arrays_is_not_a_change(analyzer):
    tag = {"type": "object", "xml": {"name": "Tag"}, "properties": {"id": {"type": "integer"}}}
    pet = {"type": "object", "xml": {"name": "Pet"}, "properties": {"tags": {"type": "array", "items": tag}}}
    baseline = contract({"/pets": {"get": operation({"type": "array", "items": pet})}})
    candidate = deepcopy(baseline)
    raw, *_ = analyzer.structured_diff(baseline, candidate, validate=True)
    assert not normalize(raw, baseline, candidate)
    candidate["info"]["version"] = "0.2.0"
    candidate["paths"]["/pets"]["get"]["responses"]["201"] = response({"type": "string"})
    raw, *_ = analyzer.structured_diff(baseline, candidate, validate=True)
    assert [c.change_type for c in normalize(raw, baseline, candidate)] == ["response_status_added"]
    tag["properties"]["id"]["type"] = "string"
    raw, *_ = analyzer.structured_diff(baseline, candidate, validate=True)
    changes = normalize(raw, baseline, candidate)
    assert any(c.change_type == "array_items_changed" for c in changes)
    assert any(c.change_type == "type_changed" and c.field_path == "/*/tags/*/id" for c in changes)


def test_internal_reusable_circular_schema_is_analyzed(analyzer):
    ref = "#/components/schemas/Node"
    baseline = contract({"/node": {"get": operation({"$ref": ref})}})
    baseline["components"] = {"schemas": {"Node": {"type": "object", "properties": {
        "label": {"type": "string"}, "next": {"$ref": ref},
    }}}}
    candidate = deepcopy(baseline)
    del candidate["components"]["schemas"]["Node"]["properties"]["label"]
    raw, _, _ = analyzer.structured_diff(baseline, candidate, validate=True)
    changes = normalize(raw, baseline, candidate)
    assert any(change.field_path == "/label" and change.change_type == "property_removed" for change in changes)


def test_added_and_removed_media_schemas_and_enum_direction(analyzer):
    string = {"type": "string"}
    baseline_operation = operation(string, request=True)
    baseline_operation["requestBody"]["content"]["application/json"] = {}
    candidate_operation = operation(string, request=True)
    candidate_operation["responses"]["200"]["content"]["application/json"] = {}
    baseline = contract({"/schema": {"post": baseline_operation},
                         "/enum": {"post": operation({**string, "enum": ["first"]}, request=True)}})
    candidate = contract({"/schema": {"post": candidate_operation},
                          "/enum": {"post": operation({**string, "enum": ["first", "second"]}, request=True)}})
    raw, _, _ = analyzer.structured_diff(baseline, candidate, validate=True)
    changes = normalize(raw, baseline, candidate)
    indexed = {(change.path_template, change.schema_location, change.change_type): change for change in changes}
    assert indexed["/schema", "request", "schema_added"].breaking
    assert indexed["/schema", "response", "schema_removed"].breaking
    assert not indexed["/enum", "request", "enum_changed"].breaking
    assert indexed["/enum", "response", "enum_changed"].breaking


@pytest.mark.parametrize("ref", ["https://example.test/other.json", "file:///other.json", "#/unknown", "#anchor"])
def test_invalid_references_fail_before_invoking_oasdiff(analyzer, ref, monkeypatch):
    spec = contract({"/test": {"get": operation({"$ref": ref})}})
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("Started oasdiff"))
    with pytest.raises(InvalidSpec):
        analyzer.structured_diff(spec, spec, validate=True)


def test_invalid_large_and_deep_documents(analyzer):
    valid = contract({"/test": {"get": operation({"type": "string"})}})
    invalid = contract({"/test": {"get": operation({"type": "invalid"})}})
    with pytest.raises(InvalidSpec, match="did not pass"):
        analyzer.structured_diff(valid, invalid, validate=True)
    with pytest.raises(InvalidSpec, match="OpenAPI 3"):
        analyzer.structured_diff(valid, {}, validate=True)
    with pytest.raises(InvalidSpec, match="at most 1 MB"):
        analyzer.structured_diff(valid, {**valid, "x-large": "x" * 1_000_000})
    deep = "leaf"
    for _ in range(65):
        deep = {"next": deep}
    with pytest.raises(InvalidSpec, match="nesting"):
        analyzer.structured_diff(valid, {**valid, "x-deep": deep}, validate=True)


def test_oasdiff_timeout_remains_retryable(analyzer, monkeypatch):
    def timeout(*args, **kwargs):
        assert kwargs["timeout"] <= 15
        assert "API_IMPACT_TOKEN" not in kwargs["env"]
        raise subprocess.TimeoutExpired(cmd=args[0], timeout=kwargs["timeout"])

    monkeypatch.setenv("API_IMPACT_TOKEN", "excluded-from-the-analyzer-environment")
    monkeypatch.setattr(subprocess, "run", timeout)
    valid = contract({})
    for _ in range(3):
        with pytest.raises(DiffUnavailable, match="did not complete"):
            analyzer.structured_diff(valid, valid, validate=True)


def test_reusable_schema_deltas_require_matching_operation_and_reference(analyzer):
    ref = {"$ref": "#/components/schemas/Status"}
    before = contract({"/status": {"get": operation(ref)}, "/sync": {"post": operation(ref, request=True)}})
    before["components"] = {"schemas": {"Status": {
        "type": "object", "properties": {"latency_ms": {"type": "integer"}},
    }}}
    after = deepcopy(before)
    after["components"]["schemas"]["Status"]["properties"] = {
        "latency_ms": {"type": "string"}, "unit": {"type": "string"},
    }
    raw, _, _ = analyzer.structured_diff(before, after, validate=True)
    gaps = []
    findings = normalize(raw, before, after, gaps=gaps)
    assert not gaps
    assert len([f for f in findings if f.field_path == "/latency_ms"]) == 3
    # A structurally identical but unrelated component must stay visible.
    delta = raw["components"]["schemas"]["modified"]
    delta["Unrelated"] = deepcopy(delta["Status"])
    raw["components"]["securitySchemes"] = {"added": ["new_scheme"]}
    normalize(raw, before, after, gaps=gaps)
    assert any("Unrelated" in g for g in gaps)
    assert any("securitySchemes" in g for g in gaps)
    delta["Status"]["pattern"] = {"to": "new"}
    gaps.clear()
    normalize(raw, before, after, gaps=gaps)
    assert any("Status" in g for g in gaps)


def test_response_description_does_not_obscure_wire_changes(analyzer):
    before = contract({"/orders": {"get": operation({"type": "object", "properties": {
        "description": {"type": "string"}, "estimated_date": {"type": "string"}
    }})}})
    after = deepcopy(before)
    result = after["paths"]["/orders"]["get"]["responses"]["200"]
    result["description"] = "Updated documentation"
    gaps = []
    raw, _, _ = analyzer.structured_diff(before, after, validate=True)
    assert not normalize(raw, before, after, gaps=gaps)
    assert not gaps
    del result["content"]["application/json"]["schema"]["properties"]["description"]
    raw, _, _ = analyzer.structured_diff(before, after, validate=True)
    finding, = normalize(raw, before, after, gaps=gaps)
    assert finding.field_path == "/description" and finding.breaking and not gaps
    raw["paths"]["modified"]["/orders"]["operations"]["modified"]["GET"]["responses"]["modified"]["200"]["headers"] = {}
    normalize(raw, before, after, gaps=gaps)
    assert any("unsupported headers" in g for g in gaps)
