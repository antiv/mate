"""
OpenAI's `response_format` on /v1/chat/completions: what a request may ask for, and
whether the agent's answer is it.

The key of an app is public, so the schema and the answer checked against it are
anybody's. The check runs in the auth server, which answers everyone: a schema is
bounded in size and depth once its references are written out, and the regular
expressions in it, which can be made to run for hours, are left to the model.
"""

import json
import re
from typing import Any, Dict, List, Optional

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from jsonschema.validators import extend

MAX_SCHEMA_BYTES = 64 * 1024
MAX_SCHEMA_NODES = 2000
MAX_SCHEMA_DEPTH = 20
# The parts its references bring in, all together: a few KB can stand for many MB
MAX_REFERENCED_BYTES = 256 * 1024

ERROR_CODE = "response_format_mismatch"

_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# Keywords whose value is data, not a schema
_DATA = frozenset({"enum", "const", "default", "examples", "required", "type"})
_NOT_TAKEN = ("patternProperties", "$dynamicRef", "$recursiveRef")


def _unchecked(validator: Any, value: Any, instance: Any, schema: Any) -> None:
    return None


_Validator = extend(Draft202012Validator, {
    "pattern": _unchecked, "unevaluatedProperties": _unchecked, "unevaluatedItems": _unchecked})


class ResponseFormatRefused(ValueError):
    """Why a request's response_format isn't taken."""


class AnswerMismatch(Exception):
    """The agent's answer isn't what response_format asked for. `answer` is what it said."""

    def __init__(self, reason: str, answer: str) -> None:
        super().__init__(f"The agent's answer doesn't match response_format: {reason}")
        self.answer = answer

    def error(self) -> Dict[str, Any]:
        """OpenAI's error object, with the text the agent gave instead."""
        return {"message": str(self), "type": "invalid_response", "code": ERROR_CODE, "answer": self.answer}


def _written_out(schema: Dict[str, Any]) -> Dict[str, Any]:
    """The schema with each reference replaced by what it refers to: not every provider
    takes $ref, and a few of them can stand for a schema of any size."""
    nodes = 0
    referenced = 0

    def target(ref: str) -> Any:
        nonlocal referenced
        found: Any = schema
        if ref != "#" and not ref.startswith("#/"):
            raise ResponseFormatRefused(f"the schema's $ref '{ref[:100]}' is not within the schema")
        for step in ref.split("/")[1:]:
            step = step.replace("~1", "/").replace("~0", "~")
            found = found.get(step) if isinstance(found, dict) else None
        if not isinstance(found, dict):
            raise ResponseFormatRefused(f"the schema's $ref '{ref[:100]}' refers to nothing")
        referenced += len(json.dumps(found))
        if referenced > MAX_REFERENCED_BYTES:
            raise ResponseFormatRefused(
                f"the schema is larger than {MAX_REFERENCED_BYTES // 1024} KB once its references are written out")
        return found

    def walk(node: Any, depth: int) -> Any:
        nonlocal nodes
        if isinstance(node, list):
            return [walk(item, depth) for item in node]
        if not isinstance(node, dict):
            return node
        nodes += 1
        if depth > MAX_SCHEMA_DEPTH or nodes > MAX_SCHEMA_NODES:
            raise ResponseFormatRefused(
                f"the schema is recursive, deeper than {MAX_SCHEMA_DEPTH} levels or larger than "
                f"{MAX_SCHEMA_NODES} parts")
        for keyword in _NOT_TAKEN:
            if keyword in node:
                raise ResponseFormatRefused(f"{keyword} is not supported in the schema")
        written: Dict[str, Any] = {}
        if isinstance(node.get("$ref"), str):
            written = dict(walk(target(node["$ref"]), depth + 1))
        for key, value in node.items():
            if key in ("$ref", "$defs", "definitions"):
                continue
            if key in ("properties", "dependentSchemas") and isinstance(value, dict):
                written[key] = {name: walk(part, depth + 1) for name, part in value.items()}
            else:
                written[key] = value if key in _DATA else walk(value, depth + 1)
        return written

    return walk(schema, 0)


def parse(raw: Any) -> Optional[Dict[str, Any]]:
    """The request's response_format as the runtimes take it, None for plain text."""
    if raw is None:
        return None
    kind = raw.get("type") if isinstance(raw, dict) else None
    if kind == "text":
        return None
    if kind == "json_object":
        return {"type": "json_object"}
    if kind != "json_schema":
        raise ResponseFormatRefused("its type must be text, json_object or json_schema")

    given = raw.get("json_schema")
    schema = given.get("schema") if isinstance(given, dict) else None
    if not isinstance(schema, dict):
        raise ResponseFormatRefused("json_schema.schema is missing")
    name = given.get("name") or "response"
    if not isinstance(name, str) or not _NAME.match(name):
        raise ResponseFormatRefused("json_schema.name may have only letters, digits, _ and -, at most 64")
    if len(json.dumps(schema)) > MAX_SCHEMA_BYTES:
        raise ResponseFormatRefused(f"the schema is larger than {MAX_SCHEMA_BYTES // 1024} KB")
    schema = _written_out(schema)
    if schema.get("type") != "object":
        raise ResponseFormatRefused("the schema's type must be object")
    try:
        _Validator.check_schema(schema)
    except SchemaError as e:
        raise ResponseFormatRefused(f"the schema is not valid JSON Schema: {e.message[:300]}")
    taken: Dict[str, Any] = {"name": name, "schema": schema}
    for key, kind_of in (("strict", bool), ("description", str)):
        if isinstance(given.get(key), kind_of):
            taken[key] = given[key]
    return {"type": "json_schema", "json_schema": taken}


def own_schema(raw: Any) -> Optional[Dict[str, Any]]:
    """An agent's own output_schema, None when it has none the runtimes would use."""
    try:
        schema = json.loads(raw) if isinstance(raw, str) and raw else raw
    except ValueError:
        return None
    return schema if isinstance(schema, dict) and schema.get("type") == "object" else None


def _no_constant(name: str) -> None:
    raise ValueError(f"{name} is not JSON")


def checked(answer: str, response_format: Dict[str, Any], cut_off: bool = False) -> str:
    """The agent's answer as JSON text, without a Markdown fence around it. Raises
    AnswerMismatch. Blocking."""
    text = answer.strip()
    # Not a regular expression: one that spans the answer can be made slow by it
    first_line, _, rest = text.partition("\n")
    if first_line.startswith("```") and rest.endswith("```"):
        text = rest[:-3].strip()
    if not text:
        raise AnswerMismatch("it gave no answer", answer)
    try:
        value = json.loads(text, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        raise AnswerMismatch("it was cut off by the token limit" if cut_off else "it is not JSON", answer)
    if not isinstance(value, dict):
        raise AnswerMismatch("it is not a JSON object", answer)
    schema = (response_format.get("json_schema") or {}).get("schema")
    if schema is not None:
        error = next(_Validator(schema).iter_errors(value), None)
        if error is not None:
            place: List[str] = [str(step) for step in error.absolute_path]
            raise AnswerMismatch(f"{'.'.join(place) + ': ' if place else ''}{error.message[:300]}", answer)
    return text
