"""Tests that chat widget UI_STRINGS translations match English keys."""

from pathlib import Path
import re
from typing import Dict, Iterable, List
import unittest


CHAT_JS_PATH = Path(__file__).resolve().parents[2] / "static" / "js" / "widget" / "chat.js"

# Languages still missing keys compared to `en`. Remove a language once complete.
INCOMPLETE_LANGUAGES: List[str] = []

_UI_STRINGS_RE = re.compile(r"\bconst\s+UI_STRINGS\s*=\s*\{(.*?)\n\s*\};", re.DOTALL)
_LANG_LINE_RE = re.compile(r"^\s*(\w+)\s*:\s*\{(.*)\}\s*,?\s*$")
_PAIR_RE = re.compile(r'(\w+)\s*:\s*"((?:\\.|[^"\\])*)"')


def extract_ui_strings(js_source: str) -> Dict[str, Dict[str, str]]:
    block_match = _UI_STRINGS_RE.search(js_source)
    if not block_match:
        raise ValueError("Could not locate `const UI_STRINGS = { ... };` in chat.js")

    ui_strings: Dict[str, Dict[str, str]] = {}
    for raw_line in block_match.group(1).splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("//"):
            continue
        line_match = _LANG_LINE_RE.match(raw_line)
        if not line_match:
            raise ValueError(f"Unrecognized line in UI_STRINGS: {raw_line!r}")
        lang, body = line_match.groups()
        ui_strings[lang] = {
            key: value.replace('\\"', '"').replace("\\\\", "\\")
            for key, value in _PAIR_RE.findall(body)
        }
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
        self.assertGreaterEqual(len(ui_strings), 17)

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
