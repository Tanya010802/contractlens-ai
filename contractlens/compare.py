"""Deterministic, evidence-backed compatibility checks for OpenAPI JSON."""
from collections import Counter
from urllib.parse import unquote
from fnmatch import fnmatchcase
import json
import re

METHODS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
COMPOSITION = {"allOf", "anyOf", "oneOf", "not", "if", "$id", "$dynamicRef", "prefixItems"}
REF_SIBLINGS = COMPOSITION | {"type", "required", "properties", "items", "enum"}
UPPER_LIMITS = ("maxLength", "maxItems", "maxProperties", "maximum")
LOWER_LIMITS = ("minLength", "minItems", "minProperties", "minimum")
# OpenAPI describes these headers elsewhere and ignores them as parameters.
IGNORED_HEADERS = {"accept", "content-type", "authorization"}

# rule: (priority, impact). "high" can make existing calls fail.
# "medium" depends on how a client uses the value.
RULES = {
    "operation_removed": ("high", "Applications calling this endpoint may fail."),
    "security_tightened": ("high", "Clients using the previous login method, or none, may be refused."),
    "parameter_required": ("high", "Calls that previously omitted this parameter may now fail."),
    "request_body_required": ("high", "Calls that previously sent no body may now fail."),
    "request_field_required": ("high", "Requests that previously omitted this field may now fail validation."),
    "request_type_changed": ("high", "The type change may affect payloads supported by existing clients."),
    "request_enum_narrowed": ("high", "Requests using a value that is no longer allowed may now fail."),
    "request_limit_tightened": ("high", "Values that were within the old limit may now be rejected."),
    "request_pattern_changed": ("medium", "Values that matched the old pattern may now be rejected."),
    "request_media_type_removed": ("high", "Clients sending this content type may be refused."),
    "success_response_removed": ("high", "Clients that expect this success code may treat the call as failed."),
    "response_media_type_removed": ("high", "Clients that read this content type may stop working."),
    "response_field_removed": ("high", "Clients that read this response field may need to change."),
    "response_type_changed": ("high", "The type change may affect payloads supported by existing clients."),
    "response_field_optional": ("medium", "Clients that expect this field in every response may fail when it is missing."),
    "response_enum_widened": ("medium", "Clients may receive a value they do not handle."),
}


class SpecError(ValueError):
    """An input specification cannot be read safely by the comparison engine."""


def pointer(path):
    return "".join("/" + part.replace("~", "~0").replace("/", "~1") for part in path)


class Document:
    def __init__(self, data, label, warnings):
        if (not isinstance(data, dict)
                or not re.fullmatch(r"3\.[01]\.\d+", str(data.get("openapi", "")))
                or not isinstance(data.get("paths"), dict)):
            raise SpecError(f"{label}: expected an OpenAPI 3.0 or 3.1 JSON document with a paths object")
        self.data = data
        self.is_30 = data["openapi"].startswith("3.0.")
        self.label = label
        self.warnings = warnings

    def warn(self, path, reason):
        message = f"{self.label} {pointer(path) or '/'}: {reason}"
        if message not in self.warnings:
            self.warnings.append(message)

    def read(self, path):
        node = self.data
        for part in path:
            if isinstance(node, list):
                if not re.fullmatch(r"0|[1-9][0-9]*", part):
                    raise KeyError(part)
                node = node[int(part)]
            else:
                node = node[part]
        return node

    def resolve(self, path):
        seen = set()
        while True:
            if path in seen:
                raise SpecError(f"{self.label} {pointer(path)}: circular reference chain")
            seen.add(path)
            try:
                node = self.read(path)
            except (KeyError, TypeError, IndexError, ValueError) as exc:
                raise SpecError(f"{self.label} {pointer(path)}: reference target not found") from exc
            if not isinstance(node, dict):
                self.warn(path, "expected an object; skipped")
                return None, path
            if "$ref" not in node:
                return node, path
            ref = node["$ref"]
            if not isinstance(ref, str) or not ref.startswith("#/"):
                self.warn(path, "only same-document JSON Pointer references are supported; skipped")
                return None, path
            if node.keys() & REF_SIBLINGS:
                self.warn(path, "reference with adjacent validation keywords; skipped")
                return None, path
            parts = unquote(ref[1:]).split("/")[1:]
            if any(re.search(r"~(?![01])", part) for part in parts):
                raise SpecError(f"{self.label} {pointer(path)}: invalid JSON Pointer escape")
            path = tuple(part.replace("~1", "/").replace("~0", "~") for part in parts)


def mapping(node, key):
    value = node.get(key, {})
    if not isinstance(value, dict):
        raise SpecError(f"expected {key!r} to be an object")
    return value


def required(node):
    value = node.get("required", [])
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise SpecError("schema 'required' must be an array of strings")
    return value


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def route_shape(route):
    """Hide placeholder names: clients never see {id} or {userId}."""
    return re.sub(r"\{[^}]*\}", "{}", route)


def find_media_type(media, options):
    """Find the declared type or range, such as application/*, that covers a content type."""
    def clean(value):
        return value.split(";")[0].strip().lower()
    if media in options:
        return media
    exact = [option for option in options if clean(option) == clean(media)]
    ranges = [option for option in options if "*" in option and fnmatchcase(clean(media), clean(option))]
    return next(iter(exact + ranges), None)


def schema_types(doc, node):
    if "type" not in node:
        return None
    types = node["type"] if isinstance(node["type"], list) else [node["type"]]
    # OpenAPI 3.0 writes nullable: true where 3.1 adds "null" to the type list.
    return types + ["null"] if doc.is_30 and node.get("nullable") is True else types


def fits(candidates, accepted):
    # JSON Schema integers also satisfy a number schema.
    return all(kind in accepted or (kind == "integer" and "number" in accepted) for kind in candidates)


class Comparison:
    def __init__(self, before, after):
        self.warnings = []
        self.before = Document(before, "before", self.warnings)
        self.after = Document(after, "after", self.warnings)
        self.findings = []
        self.operation = ""
        self.location = ""

    def add(self, rule, field, old_path, new_path, old_value, new_value):
        priority, impact = RULES[rule]
        finding = {
            "id": f"F{len(self.findings) + 1:03}",
            "rule": rule, "priority": priority, "operation": self.operation,
            "location": self.location, "field": list(field), "impact": impact,
            "before": {"pointer": pointer(old_path), "value": old_value},
            "after": {"pointer": pointer(new_path), "value": new_value},
        }
        self.findings.append(finding)

    def content(self, old_path, new_path, direction):
        old, old_path = self.before.resolve(old_path)
        new, new_path = self.after.resolve(new_path)
        if old is None or new is None:
            return
        label = self.location
        old_media, new_media = mapping(old, "content"), mapping(new, "content")
        for media in sorted(old_media):
            match = find_media_type(media, new_media)
            if match is None:
                if direction == "response" and any(find_media_type(option, [media]) for option in new_media):
                    continue  # A range such as application/* was replaced by a type inside it.
                self.add(f"{direction}_media_type_removed", (media,), old_path + ("content", media),
                         new_path + (("content",) if "content" in new else ()), "declared", "not declared")
                continue
            self.location = f"{label} · {media}"
            old_item, new_item = old_media[media], new_media[match]
            if isinstance(old_item, dict) and isinstance(new_item, dict) and "schema" in old_item and "schema" in new_item:
                self.schema(old_path + ("content", media, "schema"),
                            new_path + ("content", match, "schema"), direction, (), set())
            self.location = label

    def schema(self, old_path, new_path, direction, field, ancestors):
        if len(field) > 64:
            self.after.warn(new_path, "schema traversal depth limit reached")
            return
        old, old_path = self.before.resolve(old_path)
        new, new_path = self.after.resolve(new_path)
        pair = (old_path, new_path)
        if old is None or new is None or pair in ancestors:
            return
        # Clients never send readOnly fields and never receive writeOnly ones.
        if old.get("readOnly" if direction == "request" else "writeOnly") is True:
            return
        for doc, path, node in ((self.before, old_path, old), (self.after, new_path, new)):
            if node.keys() & COMPOSITION:
                doc.warn(path, "schema composition or resource boundary; skipped")
                return
        old_props, new_props = mapping(old, "properties"), mapping(new, "properties")
        if direction == "request":
            self.request_fields(old, new, old_path, new_path, field, new_props)
            self.request_limits(old, new, old_path, new_path, field)
        else:
            self.response_fields(old, new, old_path, new_path, field, old_props, new_props)
        self.types(old, new, old_path, new_path, direction, field)
        self.enums(old, new, old_path, new_path, direction, field)

        children = [(("properties", name), (name,)) for name in sorted(old_props.keys() & new_props.keys())]
        if "items" in old and "items" in new:
            children.append((("items",), ("[]",)))
        for suffix, child in children:
            self.schema(old_path + suffix, new_path + suffix, direction, field + child, ancestors | {pair})

    def types(self, old, new, old_path, new_path, direction, field):
        old_types, new_types = schema_types(self.before, old), schema_types(self.after, new)
        if old_types is None or new_types is None:
            return
        # Old requests must fit the new schema. New responses must fit the old one.
        if fits(old_types, new_types) if direction == "request" else fits(new_types, old_types):
            return
        if old["type"] == new["type"]:  # Only nullable changed.
            self.add(f"{direction}_type_changed", field,
                     old_path + (("nullable",) if "nullable" in old else ()),
                     new_path + (("nullable",) if "nullable" in new else ()),
                     {"nullable": old.get("nullable", False)}, {"nullable": new.get("nullable", False)})
        else:
            self.add(f"{direction}_type_changed", field,
                     old_path + ("type",), new_path + ("type",), old["type"], new["type"])

    def enums(self, old, new, old_path, new_path, direction, field):
        old_values, new_values = old.get("enum"), new.get("enum")
        # A schema without an enum accepts any value.
        narrower, wider = (new_values, old_values) if direction == "request" else (old_values, new_values)
        if not isinstance(narrower, list):
            return
        if isinstance(wider, list):
            known = {json.dumps(value, sort_keys=True) for value in narrower}
            if all(json.dumps(value, sort_keys=True) in known for value in wider):
                return
        self.add("request_enum_narrowed" if direction == "request" else "response_enum_widened", field,
                 old_path + (("enum",) if "enum" in old else ()), new_path + (("enum",) if "enum" in new else ()),
                 old.get("enum", "any value"), new.get("enum", "any value"))

    def request_limits(self, old, new, old_path, new_path, field):
        for key in UPPER_LIMITS + LOWER_LIMITS:
            limit, previous = new.get(key), old.get(key)
            if not is_number(limit):
                continue
            if key in UPPER_LIMITS:
                tighter = not is_number(previous) or limit < previous
            elif key == "minimum":
                tighter = not is_number(previous) or limit > previous
            else:  # Lengths and counts start at 0.
                tighter = limit > (previous if is_number(previous) else 0)
            if tighter:
                self.add("request_limit_tightened", field, old_path + ((key,) if key in old else ()),
                         new_path + (key,), {key: old.get(key, "no limit")}, {key: limit})
        if "pattern" in new and new["pattern"] != old.get("pattern"):
            self.add("request_pattern_changed", field, old_path + (("pattern",) if "pattern" in old else ()),
                     new_path + ("pattern",), old.get("pattern", "any value"), new["pattern"])

    def response_fields(self, old, new, old_path, new_path, field, old_props, new_props):
        for name in sorted(old_props.keys() - new_props.keys()):
            property_schema, _ = self.before.resolve(old_path + ("properties", name))
            if property_schema is not None and property_schema.get("writeOnly") is True:
                continue
            self.add("response_field_removed", field + (name,), old_path + ("properties", name),
                     new_path + (("properties",) if "properties" in new else ()), "declared", "not declared")
        new_required = required(new)
        for index, name in enumerate(required(old)):
            if name not in old_props or name not in new_props or name in new_required:
                continue
            property_schema, _ = self.before.resolve(old_path + ("properties", name))
            if property_schema is not None and property_schema.get("writeOnly") is True:
                continue
            self.add("response_field_optional", field + (name,), old_path + ("required", str(index)),
                     new_path + (("required",) if "required" in new else ()), name, new_required)

    def request_fields(self, old, new, old_path, new_path, field, new_props):
        old_required = required(old)
        for index, name in enumerate(required(new)):
            if name in old_required:
                continue
            if name in new_props:
                property_schema, _ = self.after.resolve(new_path + ("properties", name))
                if property_schema is not None and property_schema.get("readOnly") is True:
                    continue
            self.add("request_field_required", field + (name,),
                     old_path + (("required",) if "required" in old else ()),
                     new_path + ("required", str(index)), old_required, name)

    def operations(self, doc):
        result = {}
        for route in sorted(doc.data["paths"]):
            if not route.startswith("/"):
                continue
            path = ("paths", route)
            item, path = doc.resolve(path)
            if item is not None:
                for method in sorted(item.keys() & METHODS):
                    if not isinstance(item[method], dict):
                        raise SpecError(f"{doc.label} {pointer(path + (method,))}: invalid operation")
                    result[(route, method)] = (item[method], path + (method,), route)
        return result

    def parameters(self, doc, route, operation_path):
        """Return operation parameters, including shared ones, and whether all could be read."""
        placeholders = re.findall(r"\{([^}]*)\}", route)
        result, complete = {}, True
        for base in (operation_path[:-1], operation_path):  # An operation overrides its path item.
            declared = doc.read(base).get("parameters", [])
            if not isinstance(declared, list):
                raise SpecError(f"{doc.label} {pointer(base)}: 'parameters' must be an array")
            for index in range(len(declared)):
                node, path = doc.resolve(base + ("parameters", str(index)))
                if node is None:
                    complete = False
                    continue
                name, place = node.get("name"), node.get("in")
                if not isinstance(name, str) or not isinstance(place, str):
                    raise SpecError(f"{doc.label} {pointer(path)}: a parameter needs 'name' and 'in'")
                key = name.lower() if place == "header" else name
                if place == "header" and key in IGNORED_HEADERS:
                    continue
                if place == "path" and name in placeholders:
                    key = placeholders.index(name)  # Match by position, so renaming is safe.
                result[(place, key)] = (node, path)
        return result, complete

    def compare_parameters(self, old_route, new_route, old_path, new_path):
        old_params, complete = self.parameters(self.before, old_route, old_path)
        new_params, _ = self.parameters(self.after, new_route, new_path)
        for key, (new, new_param_path) in new_params.items():
            self.location = f"{key[0].capitalize()} parameter"
            field = (new["name"],)
            old, old_param_path = old_params.get(key, (None, old_path))
            if old is None and not complete:
                continue  # The old parameter may be behind a skipped reference.
            if new.get("required") is True and (old is None or old.get("required") is not True):
                self.add("parameter_required", field,
                         old_param_path + (("required",) if old and "required" in old else ()),
                         new_param_path + ("required",), "optional" if old else "not declared", True)
            if old is None:
                continue
            if "schema" in old and "schema" in new:
                self.schema(old_param_path + ("schema",), new_param_path + ("schema",), "request", field, set())
            elif "content" in old and "content" in new:
                self.content(old_param_path, new_param_path, "request")

    def security(self, old, new, old_path, new_path):
        def read(doc, operation, path):
            if "security" in operation:
                path, value = path + ("security",), operation["security"]
            elif "security" in doc.data:
                path, value = ("security",), doc.data["security"]
            else:
                value = []
            if (not isinstance(value, list) or any(not isinstance(option, dict) for option in value)
                    or any(not isinstance(scopes, list) for option in value for scopes in option.values())):
                raise SpecError(f"{doc.label} {pointer(path)}: invalid security requirement")
            return value or [{}], path  # An empty list means no login is needed.

        old_options, old_source = read(self.before, old, old_path)
        new_options, new_source = read(self.after, new, new_path)

        def still_accepted(option):
            return any(all(scheme in option and set(scopes) <= set(option[scheme])
                           for scheme, scopes in candidate.items()) for candidate in new_options)

        if not all(still_accepted(option) for option in old_options):
            self.location = "Security"
            self.add("security_tightened", (), old_source, new_source, old_options, new_options)

    def request_body(self, old, new, old_path, new_path):
        if "requestBody" not in new:
            return
        self.location = "Request body"
        new_body, new_body_path = self.after.resolve(new_path + ("requestBody",))
        old_body, old_body_path = None, old_path
        if "requestBody" in old:
            old_body, old_body_path = self.before.resolve(old_path + ("requestBody",))
            if old_body is None:
                return
        if new_body is None:
            return
        if new_body.get("required") is True and (old_body is None or old_body.get("required") is not True):
            self.add("request_body_required", (),
                     old_body_path + (("required",) if old_body and "required" in old_body else ()),
                     new_body_path + ("required",), "not declared" if old_body is None else "optional", True)
        if old_body is not None:
            self.content(old_body_path, new_body_path, "request")

    def run(self):
        old_ops, new_ops = self.operations(self.before), self.operations(self.after)
        new_shapes = {}
        for (route, method), operation in new_ops.items():
            new_shapes.setdefault((route_shape(route), method), operation)
        new_paths = self.after.data["paths"]
        for (route, method), (old, old_path, _) in old_ops.items():
            self.operation = f"{method.upper()} {route}"
            match = new_ops.get((route, method)) or new_shapes.get((route_shape(route), method))
            if match is None:
                new_route = next((item for item in [route, *new_paths]
                                  if item in new_paths and route_shape(item) == route_shape(route)), None)
                # A skipped path item can hide operations, so avoid reporting it as removed.
                if new_route is not None and self.after.resolve(("paths", new_route))[0] is None:
                    continue
                self.location = "Operation"
                self.add("operation_removed", (), old_path,
                         ("paths",) if new_route is None else ("paths", new_route), "declared", "not declared")
                continue
            new, new_path, new_route = match
            self.security(old, new, old_path, new_path)
            self.compare_parameters(route, new_route, old_path, new_path)
            self.request_body(old, new, old_path, new_path)
            self.responses(old, new, old_path, new_path)

        summary = Counter(finding["priority"] for finding in self.findings)
        return {"findings": self.findings, "warnings": self.warnings,
                "summary": {"total": len(self.findings), "high": summary["high"], "medium": summary["medium"]}}

    def responses(self, old, new, old_path, new_path):
        old_responses, new_responses = mapping(old, "responses"), mapping(new, "responses")
        for status in sorted(old_responses):
            self.location = f"Response {status}"
            match = next((code for code in (status, f"{status[:1]}XX") if code in new_responses), None)
            if match is not None:
                self.content(old_path + ("responses", status), new_path + ("responses", match), "response")
            elif status.startswith("2") and not (
                    status == "2XX" and any(code.startswith("2") for code in new_responses)):
                self.add("success_response_removed", (), old_path + ("responses", status),
                         new_path + (("responses",) if "responses" in new else ()), "declared", "not declared")


def compare(before: dict, after: dict) -> dict:
    return Comparison(before, after).run()
