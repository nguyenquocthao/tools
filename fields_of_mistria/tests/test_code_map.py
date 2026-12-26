# SPDX-License-Identifier: AGPL-3.0-only

import ast
from pathlib import Path
import re
from unittest import TestCase

ROOT = Path(__file__).parents[1]
# What each layer may import. Commands at the package root may use anything.
LAYERS = {
    "checks": set(),
    "command_log": set(),
    "steam": {"checks"},
    "saves": {"checks", "steam"},
    "vision": {"checks", "steam"},
    "play": {"checks", "command_log", "steam", "saves", "vision"},
}


def modules():
    return [path for path in sorted(ROOT.rglob("*.py")) if "tests" not in path.relative_to(ROOT).parts]


class CodeMapTests(TestCase):
    def test_every_module_is_in_the_code_map(self):
        text = (ROOT / "CODEMAP.md").read_text(encoding="utf-8")
        listed = set(re.findall(r"`([\w/]+\.py)`", text))
        actual = {path.relative_to(ROOT).as_posix() for path in modules() if path.stat().st_size}
        packages = {name for name in actual if name.endswith(("__init__.py", "/__main__.py"))}
        self.assertEqual(actual - packages - listed, set(), "add these modules to CODEMAP.md")
        missing = {name for name in listed if "/" in name and not (ROOT / name).exists()}
        self.assertEqual(missing, set(), "CODEMAP.md names files that no longer exist")

    def test_layers_only_import_downward(self):
        for path in modules():
            parts = path.relative_to(ROOT).with_suffix("").parts
            if parts[0] not in LAYERS:
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if not isinstance(node, ast.ImportFrom) or not node.level:
                    continue
                target = [*parts[:-node.level], *(node.module or "").split(".")]
                names = [target[0]] if target[0] else [alias.name for alias in node.names]
                for name in names:
                    with self.subTest(module="/".join(parts), imports=name):
                        self.assertIn(name, LAYERS[parts[0]] | ({parts[0]} if len(parts) > 1 else set()))

    def test_document_links_resolve(self):
        for path in (*ROOT.glob("*.md"), *(ROOT / "docs").glob("*.md")):
            for link in re.findall(r"\]\(([^)#\s]+)[^)]*\)", path.read_text(encoding="utf-8")):
                if "://" not in link:
                    with self.subTest(document=path.name, link=link):
                        self.assertTrue((path.parent / link).exists())
