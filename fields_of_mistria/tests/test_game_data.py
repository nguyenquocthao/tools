# SPDX-License-Identifier: AGPL-3.0-only
"""Exercise game-data lookups with synthetic install data and saves."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from ..game_data import main
from ..steam import archive_path
from .test_tracker import save_bytes


class GameDataTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.game = self.home / (
            ".var/app/com.valvesoftware.Steam/.local/share/Steam/steamapps/common/Fields of Mistria"
        )
        self.game.mkdir(parents=True)
        self.archive = self.game / "assets.zip"
        with ZipFile(self.archive, "w") as archive:
            archive.writestr("fiddle/weather.toml", '\ufefftitle = "rain weather"\n[days]\nspring = [4, 6]\n')
            archive.writestr("gml/Weather.gml", "function rain() {}\n// rain twice\n")
            archive.writestr("gml/Elsewhere/Weather.gml", "// example\n")
            archive.writestr("t2/NPC Lines.toml", 'line = "rain"\n')
            archive.writestr("animations/weather.meta.toml", 'tag = "rain"\n')
            archive.writestr("fiddle/image.png", b"rain")
            archive.writestr("gml/invalid.gml", b"\xffrain")

    def run_cli(self, *args, archive=True):
        command = ["--archive", str(self.game)] if archive else []
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = main([*command, *args])
        return result, out.getvalue(), err.getvalue()

    def test_detects_flatpak_archive(self):
        with patch("fields_of_mistria.game_data.Path.home", return_value=self.home), patch.dict(
            "os.environ", {}, clear=True
        ):
            self.assertEqual(archive_path(None), self.archive)
        self.assertEqual(archive_path(self.archive), self.archive)

    def test_files_only_lists_text_and_default_scope_excludes_art(self):
        code, out, err = self.run_cli("files", "weather")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out.splitlines(), ["fiddle/weather.toml", "gml/Elsewhere/Weather.gml", "gml/Weather.gml"])
        self.assertEqual(self.run_cli("files", "image")[:2], (1, ""))

    def test_search_regex_literal_limits_and_explicit_scope(self):
        code, out, err = self.run_cli("search", "rain", "--limit", "2")
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), ['fiddle/weather.toml:1: title = "rain weather"',
                                           "gml/Weather.gml:1: function rain() {}"])
        self.assertIn("More results", err)
        self.assertEqual(self.run_cli("search", "rain()", "--in", "GML/*")[:2],
                         (0, "gml/Weather.gml:1: function rain() {}\n"))
        self.assertEqual(self.run_cli("search", "^// rain", "--regex", "--in", "gml/*")[:2],
                         (0, "gml/Weather.gml:2: // rain twice\n"))
        self.assertEqual(self.run_cli("search", "rain", "--in", "t2/*")[:2],
                         (0, 't2/NPC Lines.toml:1: line = "rain"\n'))
        self.assertEqual(self.run_cli("search", "not there")[:2], (1, ""))
        self.assertEqual(self.run_cli("search", "[", "--regex")[0], 2)

    def test_show_inclusive_range_and_ambiguous_names(self):
        self.assertEqual(self.run_cli("show", "gml/Weather.gml", "--lines", "2:2")[:2],
                         (0, "gml/Weather.gml:2: // rain twice\n"))
        self.assertEqual(self.run_cli("show", "WEATHER.TOML", "--lines", "1:1")[:2],
                         (0, 'fiddle/weather.toml:1: title = "rain weather"\n'))
        code, _, err = self.run_cli("show", "Weather.gml")
        self.assertEqual(code, 2)
        self.assertIn("ambiguous", err)

    @unittest.skipIf(sys.version_info < (3, 11), "tomllib is available since Python 3.11")
    def test_toml_values_as_json(self):
        code, out, err = self.run_cli("toml", "weather.toml", "days", "spring")
        self.assertEqual((code, json.loads(out), err), (0, [4, 6], ""))
        self.assertEqual(self.run_cli("toml", "weather.toml", "days", "spring", "1")[:2], (0, "6\n"))
        self.assertEqual(self.run_cli("toml", "weather.toml", "missing")[0], 2)

    def test_save_without_installed_game_lookup(self):
        path = self.home / "test.sav"
        blob = save_bytes({"gamedata": {"weather": {"forecast": ["calm", "inclement"]}}})
        path.write_bytes(blob)
        prefix = ("save", str(path), "gamedata", "weather", "forecast")
        with patch("fields_of_mistria.steam.archive_path", side_effect=AssertionError):
            self.assertEqual(self.run_cli(*prefix, "1", archive=False)[:2], (0, '"inclement"\n'))
            self.assertIn("key or index not found", self.run_cli(*prefix, "2", archive=False)[2])
        self.assertEqual(path.read_bytes(), blob)
