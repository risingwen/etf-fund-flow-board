import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import update_minute_history as history


class MinutePrefixTests(unittest.TestCase):
    def exercise(self, mode):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            archive = Path(temp) / "minute-history.json"
            original = json.loads(history.ARCHIVE.read_text())
            first = original["calendar"][-1]
            dates = [first, "2026-12-09", "2026-12-10", "2026-12-11"]
            times = original["times"]
            curve = [10000 * (i + 1) for i in range(len(times))]
            archive.write_bytes(history.ARCHIVE.read_bytes())
            before = archive.read_bytes()
            stack.enter_context(patch.object(history, "ARCHIVE", archive))
            stack.enter_context(patch.object(sys, "argv", ["update_minute_history.py"]))
            days = dates[1:] if mode == "normal" else dates[2:]
            window = {day: curve for day in days}
            earliest = dates[1] if mode == "incomplete" else days[0]
            stack.enter_context(patch.object(history, "tencent_window",
                                             side_effect=lambda *args: (dict(window), earliest)))
            source = stack.enter_context(patch.object(history, "tdx_curves",
                                         return_value={} if mode == "gap" else {dates[1]: curve}))
            total = curve[-1] + (5000 if mode == "mismatch" else 0)
            stack.enter_context(patch.object(history, "kline", return_value={d: (1, total) for d in dates}))
            if mode in ("normal", "prefix"):
                history.main()
                result = json.loads(archive.read_text())
                self.assertEqual(result["calendar"], original["calendar"] + dates[1:])
                self.assertTrue(all(result["days"][d] == v for d, v in original["days"].items()))
            else:
                with self.assertRaises(ValueError):
                    history.main()
                self.assertEqual(archive.read_bytes(), before)
            if mode in ("normal", "incomplete"):
                source.assert_not_called()
            if mode == "prefix":
                self.assertEqual(source.call_count, 20)
                for call in source.call_args_list:
                    self.assertEqual((call.args[-1], call.kwargs["start"]), (dates[1], dates[1]))

    def test_tencent_complete(self):
        self.exercise("normal")

    def test_verified_prefix(self):
        self.exercise("prefix")

    def test_incomplete_inside_window(self):
        self.exercise("incomplete")

    def test_missing_prefix_is_atomic(self):
        self.exercise("gap")

    def test_close_mismatch_is_atomic(self):
        self.exercise("mismatch")
