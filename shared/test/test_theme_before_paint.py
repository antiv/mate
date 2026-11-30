#!/usr/bin/env python3
"""
The dashboard's theme is set before the page is drawn: base.html's <head> adds the
dark class before any stylesheet and before <body>. Set at the end of the body, a page
was drawn light and turned dark, and every page change flashed.
"""

import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class TestThemeBeforePaint(unittest.TestCase):

    def test_the_head_sets_the_theme_first(self) -> None:
        with open(os.path.join(ROOT, "templates", "base.html"), encoding="utf-8") as f:
            source = f.read()
        sets = source.index("document.documentElement.classList.add('dark')")
        self.assertLess(sets, source.index("</head>"))
        self.assertLess(sets, source.index('rel="stylesheet"'))
        script = source.rindex("<script", 0, sets)
        self.assertIn('nonce="{{ request.state.csp_nonce }}"', source[script:sets])


if __name__ == "__main__":
    unittest.main()
