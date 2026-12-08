import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from ui.preferences import FoldState, load_fold_state, save_fold_state


class FoldPreferencesTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "config" / "ui-state.json"

    def test_saves_each_fold_and_allows_both_network_sections_closed(self):
        state = FoldState(local_transcription=False, network_transcription=True,
                          connection=False, download_advanced=True)
        save_fold_state(state, self.path)
        self.assertEqual(load_fold_state(self.path), state)

        closed = FoldState(connection=False)
        save_fold_state(closed, self.path)
        self.assertEqual(load_fold_state(self.path), closed)

    def test_uses_defaults_for_missing_or_damaged_files(self):
        self.assertEqual(load_fold_state(self.path), FoldState())
        self.path.parent.mkdir()
        for contents in (b"{", b"[]", b"\xff", b'{"connection": 1}'):
            with self.subTest(contents=contents):
                self.path.write_bytes(contents)
                self.assertEqual(load_fold_state(self.path), FoldState())

    def test_recovers_conflicting_network_folds_and_accepts_missing_fields(self):
        self.path.parent.mkdir()
        self.path.write_text(json.dumps({"connection": True, "network_transcription": True,
                                        "download_advanced": True}), encoding="utf-8")
        self.assertEqual(load_fold_state(self.path), FoldState(download_advanced=True))

    def test_restores_source_mode_and_preserves_folds_if_it_is_invalid(self):
        state = FoldState(source_mode="Local", connection=False, local_transcription=False)
        save_fold_state(state, self.path)
        self.assertEqual(load_fold_state(self.path), state)
        self.path.write_text(json.dumps({"source_mode": "other", "connection": False}), encoding="utf-8")
        self.assertEqual(load_fold_state(self.path), FoldState(connection=False))

    def test_failed_replace_preserves_previous_preferences(self):
        saved = FoldState(download_advanced=True)
        save_fold_state(saved, self.path)
        with patch.object(Path, "replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                save_fold_state(FoldState(local_transcription=False), self.path)
        self.assertEqual(load_fold_state(self.path), saved)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])


if __name__ == "__main__":
    unittest.main()
