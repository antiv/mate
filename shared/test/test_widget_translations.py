"""Tests that chat widget UI_STRINGS translations match English keys."""

from pathlib import Path
import re
from typing import Dict, Iterable, List, Tuple
import unittest


CHAT_JS_PATH = Path(__file__).resolve().parents[2] / "static" / "js" / "widget" / "chat.js"

# Languages still missing keys compared to `en`. Remove a language once complete.
INCOMPLETE_LANGUAGES: List[str] = []


def _tokenize_js_object(source: str) -> List[Tuple[str, str]]:
    tokens: List[Tuple[str, str]] = []
    index = 0
    length = len(source)

    while index < length:
        ch = source[index]
        if ch.isspace():
            index += 1
            continue
        if source.startswith("//", index):
            newline = source.find("\n", index + 2)
            index = length if newline == -1 else newline + 1
            continue
        if source.startswith("/*", index):
            end = source.find("*/", index + 2)
            if end == -1:
                raise ValueError("Unterminated block comment in UI_STRINGS")
            index = end + 2
            continue
        if ch in "{}:,":
            tokens.append((ch, ch))
            index += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            index += 1
            chars: List[str] = []
            while index < length:
                cur = source[index]
                if cur == "\\":
                    index += 1
                    if index >= length:
                        raise ValueError("Unterminated escape sequence in UI_STRINGS")
                    esc = source[index]
                    if esc == "u" and index + 4 < length:
                        chars.append(chr(int(source[index + 1 : index + 5], 16)))
                        index += 5
                        continue
                    escape_map = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", '"': '"', "'": "'"}
                    chars.append(escape_map.get(esc, esc))
                    index += 1
                    continue
                if cur == quote:
                    index += 1
                    break
                chars.append(cur)
                index += 1
            else:
                raise ValueError("Unterminated string literal in UI_STRINGS")
            tokens.append(("STR", "".join(chars)))
            continue
        ident_match = re.match(r"[A-Za-z_$][A-Za-z0-9_$]*", source[index:])
        if ident_match:
            ident = ident_match.group(0)
            tokens.append(("IDENT", ident))
            index += len(ident)
            continue
        raise ValueError(f"Unexpected character {ch!r} at offset {index} in UI_STRINGS")

    return tokens


def extract_ui_strings(js_source: str) -> Dict[str, Dict[str, str]]:
    match = re.search(r"\bconst\s+UI_STRINGS\s*=\s*\{", js_source)
    if not match:
        raise ValueError("Could not locate `const UI_STRINGS = {` in chat.js")

    brace_start = js_source.index("{", match.start())
    depth = 0
    in_string = ""
    escaped = False
    brace_end = -1
    for idx in range(brace_start, len(js_source)):
        ch = js_source[idx]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_string:
                in_string = ""
            continue
        if ch in ('"', "'"):
            in_string = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                brace_end = idx
                break

    if brace_end == -1:
        raise ValueError("Unbalanced braces in `UI_STRINGS` definition")

    tokens = _tokenize_js_object(js_source[brace_start : brace_end + 1])
    pos = 0

    def expect(kind: str) -> str:
        nonlocal pos
        if pos >= len(tokens) or tokens[pos][0] != kind:
            got = tokens[pos] if pos < len(tokens) else ("EOF", "")
            raise ValueError(f"Expected {kind}, got {got}")
        val = tokens[pos][1]
        pos += 1
        return val

    def expect_key() -> str:
        nonlocal pos
        if pos >= len(tokens) or tokens[pos][0] not in ("IDENT", "STR"):
            got = tokens[pos] if pos < len(tokens) else ("EOF", "")
            raise ValueError(f"Expected object key, got {got}")
        val = tokens[pos][1]
        pos += 1
        return val

    ui_strings: Dict[str, Dict[str, str]] = {}
    expect("{")
    while pos < len(tokens) and tokens[pos][0] != "}":
        lang = expect_key()
        expect(":")
        expect("{")
        entries: Dict[str, str] = {}
        while pos < len(tokens) and tokens[pos][0] != "}":
            key = expect_key()
            expect(":")
            value = expect("STR")
            entries[key] = value
            if pos < len(tokens) and tokens[pos][0] == ",":
                pos += 1
        expect("}")
        ui_strings[lang] = entries
        if pos < len(tokens) and tokens[pos][0] == ",":
            pos += 1
    expect("}")
    return ui_strings


def check_ui_strings_completeness(
    ui_strings: Dict[str, Dict[str, str]],
    incomplete_languages: Iterable[str],
) -> List[str]:
    errors: List[str] = []
    if "en" not in ui_strings:
        return ["Missing reference language 'en' in UI_STRINGS"]

    en_keys = set(ui_strings["en"].keys())
    incomplete_set = set(incomplete_languages)

    unknown_incomplete = sorted(incomplete_set - set(ui_strings.keys()))
    if unknown_incomplete:
        errors.append(f"Languages in INCOMPLETE_LANGUAGES not found in UI_STRINGS: {unknown_incomplete}")

    for lang, strings in ui_strings.items():
        empty_keys = sorted(k for k, v in strings.items() if not isinstance(v, str) or not v.strip())
        if empty_keys:
            errors.append(f"Language '{lang}' has empty translation values for: {empty_keys}")

        if lang == "en":
            continue

        extra_keys = sorted(set(strings.keys()) - en_keys)
        if extra_keys:
            errors.append(f"Language '{lang}' defines unknown keys not in 'en': {extra_keys}")

        missing_keys = sorted(en_keys - set(strings.keys()))
        if lang in incomplete_set:
            if not missing_keys:
                errors.append(
                    f"Language '{lang}' has every key 'en' has; remove it from INCOMPLETE_LANGUAGES"
                )
        elif missing_keys:
            errors.append(f"Language '{lang}' is missing {len(missing_keys)} key(s): {missing_keys}")

    return errors


class TestWidgetTranslations(unittest.TestCase):
    def test_chat_js_translations_match_english(self) -> None:
        js_source = CHAT_JS_PATH.read_text(encoding="utf-8")
        ui_strings = extract_ui_strings(js_source)

        self.assertIn("en", ui_strings)
        self.assertGreaterEqual(len(ui_strings["en"]), 33)
        self.assertEqual(len(ui_strings), 17)

        errors = check_ui_strings_completeness(ui_strings, INCOMPLETE_LANGUAGES)
        self.assertEqual(errors, [], "\n".join(errors))

    def test_incomplete_allowlist_enforcement(self) -> None:
        sample = {
            "en": {"send": "Send", "endChat": "End chat"},
            "de": {"send": "Senden"},
            "sr": {"send": "Pošalji", "endChat": "Završi"},
        }
        # Fails when a language not on the incomplete list misses a key.
        errors_unlisted = check_ui_strings_completeness(sample, [])
        self.assertEqual(len(errors_unlisted), 1)
        self.assertIn("'de'", errors_unlisted[0])
        self.assertIn("endChat", errors_unlisted[0])

        # Passes when the incomplete language is explicitly listed.
        self.assertEqual(check_ui_strings_completeness(sample, ["de"]), [])

        # Fails when a complete language remains on the incomplete list.
        errors_stale = check_ui_strings_completeness(sample, ["de", "sr"])
        self.assertEqual(len(errors_stale), 1)
        self.assertIn("'sr'", errors_stale[0])


if __name__ == "__main__":
    unittest.main()
