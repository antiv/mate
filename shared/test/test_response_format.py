#!/usr/bin/env python3
"""
response_format on /v1 (server/response_format.py): what a request may ask for, and
whether an answer is it.
"""

import json
import time
import unittest

from server.response_format import MAX_SCHEMA_DEPTH, AnswerMismatch, ResponseFormatRefused, checked, own_schema, parse

WEATHER = {"type": "object", "required": ["city", "temp"], "additionalProperties": False,
           "properties": {"city": {"type": "string", "enum": ["Oslo", "Bergen"]}, "temp": {"type": "integer"}}}


def _format(schema, **more):
    return {"type": "json_schema", "json_schema": {"name": "weather", "schema": schema, **more}}


class TestWhatIsTaken(unittest.TestCase):

    def _refused(self, raw, why):
        with self.assertRaisesRegex(ResponseFormatRefused, why):
            parse(raw)

    def test_text_is_no_format(self):
        self.assertIsNone(parse(None))
        self.assertIsNone(parse({"type": "text"}))

    def test_the_two_formats(self):
        self.assertEqual(parse({"type": "json_object"}), {"type": "json_object"})
        self.assertEqual(parse(_format(WEATHER, strict=True, other=1)), _format(WEATHER, strict=True))

    def test_what_is_refused_says_why(self):
        self._refused({"type": "xml"}, "json_object or json_schema")
        self._refused("json", "json_object or json_schema")
        self._refused({"type": "json_schema"}, "schema is missing")
        self._refused(_format({"type": "array", "items": {}}), "must be object")
        self._refused(_format({"type": "object", "properties": {"a": {"type": "STRING"}}}), "not valid JSON Schema")
        self._refused(_format(WEATHER, name="a b"), "name")
        self._refused(_format({"type": "object", "description": "x" * 70000}), "larger than 64 KB")
        self._refused(_format({"type": "object", "patternProperties": {"(a+)+$": {}}}), "patternProperties")

    def test_references_are_written_out(self):
        schema = {"type": "object", "$defs": {"line": {"type": "object", "properties": {"n": {"type": "integer"}}}},
                  "properties": {"lines": {"type": "array", "items": {"$ref": "#/$defs/line"}},
                                 "first": {"$ref": "#/$defs/line", "description": "The first"}}}
        self.assertEqual(parse(_format(schema))["json_schema"]["schema"], {
            "type": "object", "properties": {
                "lines": {"type": "array", "items": {"type": "object", "properties": {"n": {"type": "integer"}}}},
                "first": {"type": "object", "properties": {"n": {"type": "integer"}}, "description": "The first"}}})

    def test_a_property_may_have_a_keyword_s_name(self):
        schema = {"type": "object", "properties": {"$defs": {"type": "string"}, "enum": {"type": "integer"},
                                                   "pattern": {"type": "string"}}}
        self.assertEqual(parse(_format(schema))["json_schema"]["schema"], schema)

    def test_a_reference_reaches_nothing_outside(self):
        for ref in ("https://example.com/s.json", "file:///etc/passwd", "other.json", "#anchor", "#/$defs/none"):
            self._refused(_format({"type": "object", "properties": {"a": {"$ref": ref}}}), r"\$ref")

    def test_a_schema_that_grows_without_end_is_refused_at_once(self):
        doubling = {f"a{i}": {"allOf": [{"$ref": f"#/$defs/a{i + 1}"}] * 2} for i in range(MAX_SCHEMA_DEPTH)}
        doubling[f"a{MAX_SCHEMA_DEPTH}"] = {"type": "string"}
        started = time.monotonic()
        self._refused(_format({"type": "object", "$defs": doubling, "properties": {"a": {"$ref": "#/$defs/a0"}}}),
                      "recursive, deeper")
        self._refused(_format({"type": "object", "properties": {"next": {"$ref": "#"}}}), "recursive")
        self.assertLess(time.monotonic() - started, 5)

    def test_references_to_a_long_text_are_refused(self):
        long = {"type": "string", "description": "d" * 20_000}
        many = {f"p{i}": {"$ref": "#/$defs/a"} for i in range(500)}
        self._refused(_format({"type": "object", "$defs": {"a": long}, "properties": many}), "written out")

    def test_an_agent_s_own_schema(self):
        self.assertEqual(own_schema(json.dumps(WEATHER)), WEATHER)
        for raw in (None, "", "{bad", '{"type": "string"}', "[]"):
            self.assertIsNone(own_schema(raw))


class TestTheAnswer(unittest.TestCase):

    def _mismatch(self, answer, why, response_format=None, **kwargs):
        with self.assertRaisesRegex(AnswerMismatch, why) as caught:
            checked(answer, response_format or parse(_format(WEATHER)), **kwargs)
        return caught.exception

    def test_a_match_is_returned_as_json(self):
        good = '{"city": "Oslo", "temp": 4}'
        for answer in (good, f"  {good}\n", f"```json\n{good}\n```"):
            self.assertEqual(checked(answer, parse(_format(WEATHER))), good)
        self.assertEqual(checked('{"any": 1}', {"type": "json_object"}), '{"any": 1}')

    def test_a_mismatch_says_what_and_keeps_the_answer(self):
        mismatch = self._mismatch('{"city": "Oslo", "temp": "4"}', "temp: '4' is not of type 'integer'")
        self.assertEqual(mismatch.error()["code"], "response_format_mismatch")
        self.assertEqual(mismatch.error()["answer"], '{"city": "Oslo", "temp": "4"}')
        self._mismatch('{"city": "Rome", "temp": 4}', "city: ")
        self._mismatch('{"city": "Oslo"}', "'temp' is a required property")
        self._mismatch("Sorry.", "it is not JSON")
        self._mismatch("", "it gave no answer")
        self._mismatch('{"city": "Os', "cut off by the token limit", cut_off=True)
        self._mismatch("[1]", "not a JSON object", {"type": "json_object"})
        self._mismatch('{"a": NaN}', "it is not JSON", {"type": "json_object"})
        self._mismatch("[" * 100000, "it is not JSON", {"type": "json_object"})

    def test_a_schema_s_regular_expression_is_not_run(self):
        slow = parse(_format({"type": "object", "properties": {"a": {"type": "string", "pattern": "^(a+)+$"}}}))
        answer = json.dumps({"a": "a" * 60 + "!"})
        self.assertEqual(checked(answer, slow), answer)

    def test_an_answer_can_t_make_the_check_slow(self):
        started = time.monotonic()
        with self.assertRaises(AnswerMismatch):
            checked("```" + "\n" * 100_000 + "x", {"type": "json_object"})
        self.assertLess(time.monotonic() - started, 1)


if __name__ == "__main__":
    unittest.main()
