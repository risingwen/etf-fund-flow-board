import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import update_minute_history as history


def trading_slots():
    return [f"{minute // 60:02}:{minute % 60:02}"
            for start in (9 * 60 + 31, 13 * 60 + 1)
            for minute in range(start, start + 120)]


class MinutePrefixTests(unittest.TestCase):
    def exercise(self, mode):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            archive = Path(temp) / "minute-history.json"
            dates = ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08"]
            times = trading_slots()
            codes = [f"{510000 + i}" for i in range(20)]
            curve = [10000 * (i + 1) for i in range(len(times))]
            original = dict(version=1, codes=codes, times=times, calendar=dates[:1],
                            days={dates[0]: curve})
            archive.write_text(json.dumps(original))
            board = {"meta": {"basket": [{"code": code} for code in codes]}, "init": {"times": times}}
            data = Path(temp) / "data.js"
            data.write_text(history.PREFIX + json.dumps(board) + ";")
            stack.enter_context(patch.object(history, "DATA_FILE", data))
            clock = stack.enter_context(patch.object(history, "datetime", wraps=datetime))
            clock.now.return_value = datetime(2026, 1, 8, 16, tzinfo=history.EAST_ASIA)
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

    def test_external_archive_can_advance(self):
        with tempfile.TemporaryDirectory() as temp:
            external = Path(temp) / "archive.json"
            external.write_text(json.dumps({"calendar": ["2027-01-04"]}))
            before = external.read_bytes()
            with patch.object(history, "ARCHIVE", external):
                self.exercise("prefix")
            self.assertEqual(external.read_bytes(), before)


class TdxPaginationTests(unittest.TestCase):
    def fetch(self, alteration=None):
        times = trading_slots()
        day = "2026-01-07"
        bars = [SimpleNamespace(time=datetime.fromisoformat(day + "T" + slot), amount=1)
                for slot in times]
        if alteration == "shifted":
            for bar in bars:
                bar.time += timedelta(minutes=1)
        if alteration == "missing":
            bars.pop(119)
        if alteration == "duplicate":
            bars.insert(120, bars[119])
        older = SimpleNamespace(time=datetime.fromisoformat("2026-01-06T15:00"), amount=2)
        pages = [bars[120:], [older, *bars[:120]]]
        session = MagicMock()
        getter = session.return_value.__enter__.return_value.bars.get
        getter.side_effect = [SimpleNamespace(bars=page) for page in pages]
        with patch.dict(sys.modules, {"eltdx": SimpleNamespace(TdxClient=session)}):
            result = history.tdx_curves("510300", times, day, start=day)
        self.assertEqual([call.kwargs["start"] for call in getter.call_args_list], [0, len(pages[0])])
        for call in getter.call_args_list:
            self.assertEqual(call.kwargs["period"], "1m")
            self.assertEqual(call.kwargs["bar_time"], "start")
        return result

    def test_short_pages_complete_boundary_day(self):
        self.assertEqual(self.fetch(), {"2026-01-07": list(range(1, 241))})

    def test_missing_slot_excludes_day(self):
        self.assertEqual(self.fetch("missing"), {})

    def test_duplicate_across_pages_rejected(self):
        with self.assertRaisesRegex(ValueError, "分钟时间异常"):
            self.fetch("duplicate")

    def test_shifted_session_rejected(self):
        with self.assertRaisesRegex(ValueError, "分钟时间异常"):
            self.fetch("shifted")
