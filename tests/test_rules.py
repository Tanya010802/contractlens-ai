"""Each breaking change must be reported, and each safe change must stay quiet."""
import copy

import pytest

from contractlens import SpecError, compare

OBJECT = {"type": "object"}
TEXT = {"type": "string"}


def json_body(schema, **extra):
    return {"content": {"application/json": {"schema": schema}}, **extra}


def with_field(schema, **extra):
    return {"type": "object", "properties": {"status": schema}, **extra}


def query(required=False, schema=TEXT, name="region"):
    return {"name": name, "in": "query", "required": required, "schema": schema}


def sends(schema, **extra):
    """An operation whose request body has this schema."""
    return {"requestBody": json_body(schema, **extra)}


def returns(schema, status="200", media="application/json"):
    """An operation whose response has this schema."""
    return {"responses": {status: {"description": "ok", "content": {media: {"schema": schema}}}}}


@pytest.fixture
def check():
    """Compare two versions of one operation and return the report."""
    def run(before, after, version="3.1.0", routes=("/orders", "/orders"), root=({}, {})):
        specs = [{"openapi": version, "info": {"title": "Test API", "version": "1"},
                  "paths": {route: {"post": {"responses": {"200": {"description": "ok"}}, **operation}}}, **extra}
                 for route, operation, extra in zip(routes, (before, after), root)]
        return compare(*copy.deepcopy(specs))
    return run


def rules(report):
    return [finding["rule"] for finding in report["findings"]]


BREAKING = {
    "new required parameter": ({}, {"parameters": [query(required=True)]}, "parameter_required"),
    "parameter becomes required": (
        {"parameters": [query()]}, {"parameters": [query(required=True)]}, "parameter_required"),
    "parameter type changes": (
        {"parameters": [query()]}, {"parameters": [query(schema={"type": "integer"})]}, "request_type_changed"),
    "required body added": ({}, sends(OBJECT, required=True), "request_body_required"),
    "body becomes required": (sends(OBJECT), sends(OBJECT, required=True), "request_body_required"),
    "allowed value removed": (
        sends(with_field({"enum": ["new", "paid"]})), sends(with_field({"enum": ["new"]})), "request_enum_narrowed"),
    "free text becomes a fixed list": (
        sends(with_field(TEXT)), sends(with_field({**TEXT, "enum": ["new"]})), "request_enum_narrowed"),
    "maximum length lowered": (
        sends(with_field({"maxLength": 50})), sends(with_field({"maxLength": 5})), "request_limit_tightened"),
    "minimum added": (
        sends(with_field({"type": "integer"})), sends(with_field({"type": "integer", "minimum": 1})),
        "request_limit_tightened"),
    "pattern added": (sends(with_field(TEXT)), sends(with_field({**TEXT, "pattern": "^A"})), "request_pattern_changed"),
    "request content type removed": (
        {"requestBody": {"content": {"application/json": {}, "text/csv": {}}}},
        {"requestBody": {"content": {"application/json": {}}}}, "request_media_type_removed"),
    "response content type removed": (
        returns(OBJECT), returns(TEXT, media="text/csv"), "response_media_type_removed"),
    "success code replaced": (returns(OBJECT), returns(OBJECT, status="202"), "success_response_removed"),
    "response field may be missing": (
        returns(with_field(TEXT, required=["status"])), returns(with_field(TEXT)), "response_field_optional"),
    "new response value": (
        returns(with_field({"enum": ["new"]})), returns(with_field({"enum": ["new", "paid"]})),
        "response_enum_widened"),
    "login added": ({}, {"security": [{"apiKey": []}]}, "security_tightened"),
    "extra permission needed": (
        {"security": [{"oauth": ["read"]}]}, {"security": [{"oauth": ["read", "write"]}]}, "security_tightened"),
    "one login method dropped": (
        {"security": [{"apiKey": []}, {"oauth": []}]}, {"security": [{"oauth": []}]}, "security_tightened"),
}


@pytest.mark.parametrize("before, after, rule", BREAKING.values(), ids=BREAKING.keys())
def test_breaking_change_is_reported_once(check, before, after, rule):
    assert rules(check(before, after)) == [rule]


SAFE = {
    "optional parameter added": ({}, {"parameters": [query()]}),
    "parameter becomes optional": ({"parameters": [query(required=True)]}, {"parameters": [query()]}),
    "optional body added": ({}, sends(OBJECT)),
    "allowed value added": (sends(with_field({"enum": ["new"]})), sends(with_field({"enum": ["new", "paid"]}))),
    "maximum length raised": (sends(with_field({"maxLength": 5})), sends(with_field({"maxLength": 50}))),
    "minimum length of zero added": (sends(with_field(TEXT)), sends(with_field({**TEXT, "minLength": 0}))),
    "response value removed": (returns(with_field({"enum": ["new", "paid"]})), returns(with_field({"enum": ["new"]}))),
    "response field becomes guaranteed": (
        returns(with_field(TEXT)), returns(with_field(TEXT, required=["status"]))),
    "request accepts a wider content type": (
        sends(OBJECT), {"requestBody": {"content": {"application/*": {"schema": OBJECT}}}}),
    "content type gains a charset": (returns(OBJECT), returns(OBJECT, media="application/json; charset=utf-8")),
    "success code covered by a range": (returns(OBJECT), returns(OBJECT, status="2XX")),
    "login removed": ({"security": [{"apiKey": []}]}, {}),
    "login becomes optional": ({"security": [{"apiKey": []}]}, {"security": [{"apiKey": []}, {}]}),
    "write-only field removed from response": (
        returns(with_field({**TEXT, "writeOnly": True})), returns(OBJECT)),
}


@pytest.mark.parametrize("before, after", SAFE.values(), ids=SAFE.keys())
def test_safe_change_is_not_reported(check, before, after):
    report = check(before, after)
    assert report["findings"] == []
    assert report["warnings"] == []


def test_path_placeholder_can_be_renamed_but_its_type_is_still_checked(check):
    def path_parameter(name, kind):
        return {"parameters": [{"name": name, "in": "path", "required": True, "schema": {"type": kind}}]}
    routes = ("/orders/{id}", "/orders/{orderId}")
    assert check(path_parameter("id", "string"), path_parameter("orderId", "string"), routes=routes)["findings"] == []
    finding, = check(path_parameter("id", "string"), path_parameter("orderId", "integer"), routes=routes)["findings"]
    assert finding["rule"] == "request_type_changed"
    assert finding["field"] == ["orderId"]


@pytest.mark.parametrize("direction, before, after, expected", [
    (returns, {}, {"nullable": True}, ["response_type_changed"]),
    (returns, {"nullable": True}, {}, []),
    (sends, {"nullable": True}, {}, ["request_type_changed"]),
    (sends, {}, {"nullable": True}, []),
])
def test_nullable_depends_on_direction(check, direction, before, after, expected):
    report = check(direction(with_field({**TEXT, **before})), direction(with_field({**TEXT, **after})), version="3.0.3")
    assert rules(report) == expected


def test_moving_from_openapi_30_to_31_keeps_nullable_fields_equal():
    def spec(version, schema):
        return {"openapi": version, "paths": {"/orders": {"get": returns(with_field(schema))}}}
    assert compare(spec("3.0.3", {**TEXT, "nullable": True}), spec("3.1.0", {"type": ["string", "null"]}))["findings"] == []


def test_operation_parameter_overrides_shared_parameter():
    def spec(shared, own):
        return {"openapi": "3.1.0", "paths": {"/orders": {"parameters": [shared], "get": {"parameters": [own]}}}}
    assert compare(spec(query(), query()), spec(query(required=True), query()))["findings"] == []


def test_api_wide_login_applies_and_an_operation_can_opt_out(check):
    login = {"security": [{"apiKey": []}]}
    finding, = check({}, {}, root=({}, login))["findings"]
    assert finding["rule"] == "security_tightened"
    assert finding["after"]["pointer"] == "/security"
    assert check({}, {"security": []}, root=({}, login))["findings"] == []


def test_evidence_points_to_the_new_parameter(check):
    finding, = check({}, {"parameters": [query(), query(required=True, name="currency")]})["findings"]
    assert finding["field"] == ["currency"]
    assert finding["location"] == "Query parameter"
    assert finding["after"] == {"pointer": "/paths/~1orders/post/parameters/1/required", "value": True}


def test_unreadable_old_parameter_gives_a_warning_not_a_false_alarm(check):
    report = check({"parameters": [{"$ref": "shared.json#/Region"}]}, {"parameters": [query(required=True)]})
    assert report["findings"] == []
    assert "same-document" in report["warnings"][0]


def test_summary_counts_both_priorities(check):
    before = {**sends(OBJECT), **returns(with_field({"enum": ["new"]}))}
    after = {**sends(OBJECT, required=True), **returns(with_field({"enum": ["new", "paid"]}))}
    assert check(before, after)["summary"] == {"total": 2, "high": 1, "medium": 1}


@pytest.mark.parametrize("operation", [
    {"parameters": {}}, {"parameters": [{"in": "query"}]}, {"security": "apiKey"}, {"security": [{"apiKey": None}]},
])
def test_malformed_operation_is_rejected_clearly(check, operation):
    with pytest.raises(SpecError):
        check({}, operation)
