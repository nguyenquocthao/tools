# SPDX-License-Identifier: AGPL-3.0-only
"""Tests use generated saves; no personal game files are needed."""

import contextlib
import io
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib

from ..__main__ import main
from ..checks import SaveError
from ..saves.decode import decode_save
from ..saves.files import SaveFile, newest_save
from ..saves.tracker import Catalog, progress


def u64(value):
    return struct.pack("<Q", value)


def sized(data):
    return u64(len(data)) + data


def save_bytes(records, *, farm=b"terrain", marker=b"\0", wrong_size=False):
    chunks = [(k.encode(), json.dumps(v, ensure_ascii=False).encode()) for k, v in records.items()]
    payloads = b"".join(sized(name) + sized(data) for name, data in chunks)
    lengths = b"".join(sized(name) + u64(len(data) + wrong_size) for name, data in chunks)
    return zlib.compress(u64(len(chunks)) + payloads + marker + sized(farm) + u64(len(chunks)) + lengths)


class SaveTests(unittest.TestCase):
    def test_decode(self):
        records = {"player": {"name": "Hélen"}, "npcs": {}}
        self.assertEqual(decode_save(save_bytes(records)), records)

    def test_rejects_corrupted_or_incomplete_saves(self):
        records = {"player": {}}
        save = save_bytes(records)
        examples = (
            (save[:-2], "incomplete zlib stream"),
            (b"not a save", "invalid zlib"),
            (save + b"!", "after the zlib stream"),
            (save_bytes(records, marker=b"\1"), "farm marker"),
            (save_bytes(records, wrong_size=True), "record sizes"),
            (save_bytes({"../player": {}}), "invalid record"),
            (zlib.compress(zlib.decompress(save)[:-3]), "truncated"),
        )
        for data, message in examples:
            with self.subTest(message=message), self.assertRaisesRegex(SaveError, message):
                decode_save(data)

    def test_limits_inflated_size(self):
        with patch("fields_of_mistria.saves.decode.MAX_DECODED_BYTES", 10):
            with self.assertRaisesRegex(SaveError, "decoded size limit"):
                decode_save(save_bytes({"player": {}}))


class ProgressTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = Catalog()

    def test_all_checklists_from_save_records(self):
        records = {
            "player": {
                "items_acquired": ["alda_bronze_sword", "alda_bronze_sword", "small_barn", "not_a_catalog_item"],
                "morning_recipe_unlocks": ["big_bell"],
                "cosmetic_unlocks": ["head_beret"],
                "perks": ["green_thumb"],
                "stats": {"perks_active": {"green_thumb": False}},
                "animal_variant_unlocks": {"cow": ["brown"], "chicken": ["white"]},
                "animal_cosmetic_unlocks": {},
                "pet_cosmetic_sets_unlocked": [],
                "date_history": [{"npc": "adeline", "date": "inn_meal"}],
            },
            "npcs": {"adeline": {"gifts_given": ["coffee", "coffee", "unknown"]}},
            "gamedata": {"museum_progress": ["aldarian_sword"]},
            "date_photos": {"photos": [{"npc": "adeline", "date": "beach"}, {"npc": "adeline", "date": "inn_meal"}]},
        }
        result = progress(decode_save(save_bytes(records)), self.catalog)
        self.assertEqual({key: row["completed"] for key, row in result.items()}, dict.fromkeys(result, 1) | {"dates": 2})
        self.assertEqual(result["perks"]["disabled"], ["green_thumb"])

    def test_missing_and_empty_records_are_different(self):
        records = {"wrapper": [{"skill_xp": {}, "items_acquired": []}, {"museum_progress": ["aldarian_sword"]}]}
        result = progress(records, self.catalog, show_missing=True)
        self.assertIsNone(result["gifts"]["completed"])
        self.assertNotIn("missing", result["gifts"])
        self.assertEqual(result["almanac"]["completed"], 0)
        self.assertEqual(result["museum"]["completed"], 1)
        missing = {item["id"] for item in result["museum"]["missing"]}
        self.assertNotIn("aldarian_sword", missing)
        self.assertIn("caldosian_sword", missing)


class WatchTests(unittest.TestCase):
    def test_newest_save_and_specific_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "game").mkdir()
            old, new = root / "old.sav", root / "game" / "current.SAV"
            for i, path in enumerate((old, new, root / "newer.sav.bak"), 1):
                path.touch()
                os.utime(path, (i, i))
            self.assertEqual(newest_save(root).path, new)
            self.assertEqual(newest_save(old).path, old)
            self.assertIsNone(newest_save(root / "missing"))

    def test_save_modified_before_read_is_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "auto.sav"
            path.write_bytes(save_bytes({"player": {"items_acquired": []}}))
            save = SaveFile.scan(path)
            path.write_bytes(b"incomplete")
            with self.assertRaisesRegex(SaveError, "changed during the read"):
                save.read()

    def test_watch_ignores_unchanged_file_and_recovers_from_partial_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            save = Path(tmp) / "auto.sav"
            save.write_bytes(save_bytes({"gamedata": {"museum_progress": []}}))
            stages = iter([None, b"partial", None, save_bytes({"gamedata": {"museum_progress": ["aldarian_sword"]}})])

            def tick(_):
                try:
                    data = next(stages)
                except StopIteration:
                    raise KeyboardInterrupt from None
                if data is not None:
                    save.write_bytes(data)

            output, errors = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors), patch(
                "fields_of_mistria.__main__.time.sleep", side_effect=tick
            ):
                self.assertEqual(main([tmp, "--json", "--category", "museum"]), 0)
            reports = [json.loads(line) for line in output.getvalue().splitlines()]
            self.assertEqual([r["categories"]["museum"]["completed"] for r in reports], [0, 1])
            self.assertEqual(errors.getvalue().count("invalid zlib stream"), 1)


if __name__ == "__main__":
    unittest.main()
