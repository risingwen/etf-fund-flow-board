"""独立候选文件验证跨模块成交额门限及回滚后的诊断。"""
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import data_quality as quality
from datetime import datetime
import refresh_all as refresh


class TurnoverDiagnosticTests(unittest.TestCase):
    def test_candidate_values_survive_rollback_and_valid_update_is_kept(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            site = root / 'site'
            site.mkdir()
            daily = site / 'data.js'
            original = b'window.__DATA = {"daily":{"dates":["2026-12-16"],"amount":[0]}};\n'
            daily.write_bytes(original)
            (site / 'broad.js').write_text('window.__BROAD = {};')
            (site / 'minute-history.json').write_text('{"days":{"2026-12-16":[0]}}')
            minute = site / 'minute-history.json'
            original_minute = minute.read_bytes()
            calendar = ['2026-12-16']
            now = datetime(2026, 12, 16, 18)
            with (patch.object(quality, 'ROOT', root),
                  patch.object(quality, 'SITE', site),
                  patch.object(quality, 'validate', return_value={}),
                  patch.object(quality, 'latest', return_value=calendar[0]),
                  patch.object(refresh, 'warnings', return_value=[])):
                saved = refresh.snapshot(['site/data.js', 'site/minute-history.json'])
                state = {'daily': {'ok': True}, 'minute': {'ok': True}}

                def update(amount):
                    daily.write_bytes(original.replace(b'[0]', f'[{amount}]'.encode()))
                    minute.write_bytes(original_minute + b'\n')
                    refresh.validate_related_or_restore(saved, list(state), state,
                                                       {}, calendar, now)

                update(0.03)
                for result in state.values():
                    self.assertFalse(result['ok'])
                    self.assertEqual(result['failureType'], 'validation')
                    for value in ('2026-12-16', '候选日度 0.03 亿元', '候选分钟收盘 0 亿元',
                                  '+0.030000000 亿元', '严格小于 0.03 亿元'):
                        self.assertIn(value, result['error'])
                self.assertEqual(daily.read_bytes(), original)
                self.assertEqual(minute.read_bytes(), original_minute)
                state = {'daily': {'ok': True}, 'minute': {'ok': True}}
                update(0.02)
                self.assertTrue(all(result['ok'] for result in state.values()))
                self.assertEqual(daily.read_bytes(), original.replace(b'[0]', b'[0.02]'))
                self.assertEqual(minute.read_bytes(), original_minute + b'\n')
