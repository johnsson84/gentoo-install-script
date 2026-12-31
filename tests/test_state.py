import json
import os
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gentoo_install import state as st  # noqa: E402


class TestStateRoundTrip(unittest.TestCase):
    def test_save_and_load_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "state.json"
            original = st.State(current_index=2, completed=["a", "b"], data={"k": "v"})
            st.save_state(original, path)
            loaded = st.load_state(path)
            self.assertEqual(loaded.current_index, 2)
            self.assertEqual(loaded.completed, ["a", "b"])
            self.assertEqual(loaded.data, {"k": "v"})
            self.assertEqual(loaded.version, st.STATE_VERSION)
            self.assertIsNotNone(loaded.updated_at)

    def test_save_is_valid_json_and_no_temp_left(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            st.save_state(st.State(), path)
            json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["state.json"])

    def test_missing_file_yields_fresh_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            loaded = st.load_state(Path(tmp) / "nope.json")
            self.assertEqual(loaded.current_index, 0)
            self.assertEqual(loaded.completed, [])
            self.assertEqual(loaded.data, {})

    def test_corrupt_json_yields_fresh_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            path.write_text("{not json", encoding="utf-8")
            loaded = st.load_state(path)
            self.assertEqual(loaded.current_index, 0)
            self.assertEqual(loaded.completed, [])

    def test_malformed_payloads_yield_fresh_state(self):
        bad_payloads = [
            [],
            "hello",
            {"version": 999, "current_index": 0},
            {"version": st.STATE_VERSION, "current_index": -1},
            {"version": st.STATE_VERSION, "current_index": "1"},
            {"version": st.STATE_VERSION, "completed": "demo"},
            {"version": st.STATE_VERSION, "data": [1, 2]},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for payload in bad_payloads:
                path = Path(tmp) / "state.json"
                path.write_text(json.dumps(payload), encoding="utf-8")
                with self.subTest(payload=payload):
                    self.assertEqual(st.load_state(path).current_index, 0)
                    self.assertEqual(st.load_state(path).completed, [])

    def test_mark_completed_deduplicates(self):
        s = st.fresh_state()
        st.mark_completed(s, "demo")
        st.mark_completed(s, "demo")
        self.assertEqual(s.completed, ["demo"])


class TestProgressAndClear(unittest.TestCase):
    def test_fresh_state_has_no_progress(self):
        self.assertFalse(st.has_progress(st.State()))

    def test_completed_or_moved_pointer_is_progress(self):
        self.assertTrue(st.has_progress(st.State(completed=["a"])))
        self.assertTrue(st.has_progress(st.State(current_index=1)))
        self.assertTrue(st.has_progress(st.State(data={"k": "v"})))

    def test_clear_state_file_removes_only_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            keep = Path(tmp) / "keep.txt"
            st.save_state(st.State(completed=["a"]), path)
            keep.write_text("keep me")
            self.assertTrue(st.clear_state_file(path))
            self.assertFalse(path.exists())
            self.assertEqual(keep.read_text(), "keep me")
            self.assertFalse(st.clear_state_file(path))  # already gone


class TestDefaultPaths(unittest.TestCase):
    def test_explicit_paths_win(self):
        self.assertEqual(st.default_state_path("/tmp/x.json"), Path("/tmp/x.json"))
        self.assertEqual(st.default_log_dir("/tmp/logs"), Path("/tmp/logs"))

    def test_env_vars_win_over_defaults(self):
        with unittest.mock.patch.dict(os.environ, {st.ENV_STATE: "/env/state.json",
                                                    st.ENV_LOG_DIR: "/env/logs"}):
            self.assertEqual(st.default_state_path(), Path("/env/state.json"))
            self.assertEqual(st.default_log_dir(), Path("/env/logs"))

    def test_default_state_path_is_absolute(self):
        self.assertTrue(st.default_state_path().is_absolute())
        self.assertTrue(st.default_log_dir().is_absolute())


if __name__ == "__main__":
    unittest.main()
