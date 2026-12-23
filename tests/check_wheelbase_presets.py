#!/usr/bin/env python3
"""Verify local preset storage without a connected wheelbase."""

import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from wheelbase_presets import delete_preset, list_presets, load_preset, save_preset


class WheelbasePresetTests(unittest.TestCase):
    def setUp(self):
        config = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"XDG_CONFIG_HOME": config}))
        self.directory = Path(config) / "assetto-corsa-ffb" / "wheelbase-presets"
        self.scope = "Alpha Ultimate", "v195"
        self.values = {"max_angle": 900, "ff_strength": -40, "mechanical_damper": 20}

    def test_round_trip_private_versioned_storage_and_delete(self):
        self.assertEqual(list_presets(*self.scope), [])
        self.assertFalse(self.directory.exists())
        save_preset(*self.scope, "Porsche – Nürburgring", self.values, firmware_number=18195)
        self.assertEqual(list_presets(*self.scope, firmware_number=18195), ["Porsche – Nürburgring"])
        self.assertEqual(load_preset(*self.scope, "Porsche – Nürburgring", firmware_number=18195), self.values)
        file, = self.directory.iterdir()
        self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o700)
        self.assertEqual(json.loads(file.read_text(encoding="utf-8")), {
            "version": 1, "name": "Porsche – Nürburgring", "model": "Alpha Ultimate", "firmware": "v195",
            "firmware_number": 18195, "settings": self.values,
        })

        delete_preset(*self.scope, "Porsche – Nürburgring", firmware_number=18195)
        self.assertEqual(list_presets(*self.scope, firmware_number=18195), [])
        with self.assertRaises(FileNotFoundError):
            load_preset(*self.scope, "Porsche – Nürburgring", firmware_number=18195)

    def test_same_name_can_be_used_by_other_models_and_firmware(self):
        save_preset(*self.scope, "Road", self.values, firmware_number=18195)
        for model, firmware, firmware_number in (
            ("Alpha Mini", "v195", 18195), ("Alpha Ultimate", "v194", 18194),
            ("Alpha Ultimate", "v195", 17195),
        ):
            with self.subTest(model=model, firmware=firmware, firmware_number=firmware_number):
                self.assertEqual(list_presets(model, firmware, firmware_number=firmware_number), [])
                with self.assertRaises(FileNotFoundError):
                    load_preset(model, firmware, "Road", firmware_number=firmware_number)
                save_preset(model, firmware, "Road", {"max_angle": 540}, firmware_number=firmware_number)
                self.assertEqual(load_preset(model, firmware, "Road", firmware_number=firmware_number),
                                 {"max_angle": 540})
        self.assertEqual(load_preset(*self.scope, "Road", firmware_number=18195), self.values)

    def test_overwrite_is_explicit_and_partial_presets_are_supported(self):
        save_preset(*self.scope, "Road", self.values)
        with self.assertRaises(FileExistsError):
            save_preset(*self.scope, "Road", {"max_angle": 720})
        self.assertEqual(load_preset(*self.scope, "Road"), self.values)
        save_preset(*self.scope, "Road", {"max_angle": 720}, overwrite=True)
        save_preset(*self.scope, "classic", {"ff_strength": 15})
        self.assertEqual(load_preset(*self.scope, "Road"), {"max_angle": 720})
        self.assertEqual(list_presets(*self.scope), ["classic", "Road"])
        self.assertEqual(len(list(self.directory.iterdir())), 2)

    def test_invalid_names_values_and_scope_do_not_create_storage(self):
        for name in ("", " road", "road ", "a" * 65, "a/b", "a\\b", "..", "with\nnewline", "\ud800"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                save_preset(*self.scope, name, self.values)
        for values in ({}, {"unknown": 1}, {"max_angle": 89}, {"ff_strength": 101},
                       {"mechanical_damper": False}, {"mechanical_damper": 20.0}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                save_preset(*self.scope, "Road", values)
        for model, version, number in (("Unknown", "v195", 18195), ("Alpha Ultimate", "v1", 18195),
                                       ("Alpha Ultimate", "v1", True), ("Alpha Ultimate", "v0", 18000)):
            with self.subTest(model=model, version=version, number=number), self.assertRaises(ValueError):
                save_preset(model, version, "Road", self.values, firmware_number=number)
        self.assertFalse(self.directory.exists())

    def test_bad_json_schema_and_values_leave_other_presets_usable(self):
        save_preset(*self.scope, "Bad", self.values)
        file, = self.directory.iterdir()
        original = json.loads(file.read_text(encoding="utf-8"))
        save_preset(*self.scope, "Good", self.values)
        for encoded in (
            b"[]", b"\xff", b"{" * 9000, b"[" * 1500 + b"]" * 1500,
            b'{"version": 1, "version": 1}',
            json.dumps(dict(original, version=True)).encode(),
            json.dumps(dict(original, version=2)).encode(),
            json.dumps(dict(original, name="Different")).encode(),
            json.dumps(dict(original, model="Alpha Mini")).encode(),
            json.dumps(dict(original, serial="Device123")).encode(),
            json.dumps(dict(original, settings={"ff_strength": -101})).encode(),
        ):
            with self.subTest(encoded=encoded[:100]):
                file.write_bytes(encoded)
                self.assertEqual(list_presets(*self.scope), ["Good"])
                with self.assertRaises(ValueError):
                    load_preset(*self.scope, "Bad")

    def test_public_or_indirect_storage_is_rejected(self):
        save_preset(*self.scope, "Road", self.values)
        file, = self.directory.iterdir()
        file.chmod(0o644)
        self.assertEqual(list_presets(*self.scope), [])
        with self.assertRaises(ValueError):
            load_preset(*self.scope, "Road")

        file.chmod(0o600)
        moved = file.rename(self.directory / "external.json")
        file.symlink_to(moved)
        self.assertEqual(list_presets(*self.scope), [])
        with self.assertRaises(OSError):
            load_preset(*self.scope, "Road")

        self.directory.chmod(0o755)
        with self.assertRaises(PermissionError):
            list_presets(*self.scope)

    def test_failed_atomic_write_preserves_existing_preset_and_cleans_up(self):
        save_preset(*self.scope, "Road", self.values)
        with patch.object(Path, "replace", side_effect=OSError("write failed")):
            with self.assertRaisesRegex(OSError, "write failed"):
                save_preset(*self.scope, "Road", {"max_angle": 720}, overwrite=True)
        self.assertEqual(load_preset(*self.scope, "Road"), self.values)
        self.assertEqual(len(list(self.directory.iterdir())), 1)


if __name__ == "__main__":
    unittest.main()
