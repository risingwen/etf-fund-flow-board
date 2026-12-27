"""本次来源、截尾与拒绝日绑定，全部使用独立合成数据。"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import json
from datetime import datetime
from tempfile import TemporaryDirectory
import os
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import data_quality as quality
import refresh_all as refresh
import public_quotes
import turnover_trace as trace
import update_daily as daily


class SourceTraceTests(unittest.TestCase):
    def test_select_provider_once_for_requested_range(self):
        start, end = '2026-12-01', '2026-12-04'
        rows = {'2026-12-02': (1., 12.345)}
        payload = {'code': '510000', 'klines': ['2026-12-02,1,1,1,1,1,12.345']}
        response = Mock()
        sources = {}
        def fetch():
            return daily.kline('1.510000', start, end, sources)
        with patch.object(daily.requests, 'get', return_value=response), patch.object(public_quotes, 'tdx_daily', return_value=rows) as fallback:
            response.json.return_value = {'data': payload}
            self.assertEqual(fetch(), rows)
            self.assertNotIn(end, fetch())
            self.assertEqual(sources['510000'], ('东财', '直接采用'))
            for malformed in ({'code': '510001'}, {'code': '510000', 'klines': ['bad']}):
                response.json.return_value = {'data': malformed}
                with self.assertRaises(ValueError):
                    fetch()
            fallback.assert_not_called()
            for reason in ('空对象', '响应解析失败', '请求失败'):
                response.json.return_value = {'data': None}
                if reason == '响应解析失败':
                    response.json.side_effect = ValueError('模拟非 JSON')
                if reason == '请求失败':
                    response.raise_for_status.side_effect = daily.requests.HTTPError()
                self.assertEqual(fetch(), rows)
                self.assertEqual(sources['510000'], ('通达信', reason))
                fallback.assert_called_with('1.510000', start, end)
            fallback.side_effect = RuntimeError('模拟回退失败')
            with self.assertRaises(RuntimeError):
                fetch()

    def test_earliest_rejection_keeps_twenty_rows_across_long_stdout(self):
        days = ['2026-12-02', '2026-12-03', '2026-12-04']
        codes = [str(510000+i) for i in range(20)]
        sources = {c: ('通达信','空对象') if i%2 else ('东财','直接采用') for i,c in enumerate(codes)}
        funds = {c: ({d: (1., 150001.125 + i + k) for k,d in enumerate(days)}, {}) for i,c in enumerate(codes)}
        capture = StringIO()
        with redirect_stdout(capture), patch.dict(os.environ, ETF_TRACE_DAILY='1'):
            start = '2026-12-01'
            board = {'daily': {k: [] for k in ('dates','amount','netflow','idx','nfCov','amtCov')},
                     'meta': {'basket': [{'code': c} for c in codes]}, 'support': [], 'recent': []}
            board['daily']['dates'].append(start)
            def kline(secid, first, last, observed=None):
                self.assertEqual((first,last), (start, days[-1]))
                if observed is None:
                    return {d:(1.,1.) for d in [start,*days]}
                code = secid.split('.')[1]
                observed[code] = sources[code]
                return funds[code][0]
            with (patch.object(daily, 'kline', side_effect=kline),
                  patch.object(daily, 'nav_values', return_value={d:1. for d in days}),
                  patch.object(daily, 'szse_shares', return_value={(d,c):1. for d in [start,*days] for c in codes}),
                  patch.object(daily, '_sse_one', return_value={}),
                  patch.object(daily, 'share_factor', return_value=1.)):
                self.assertEqual(daily.update(board, days[-1]), 3)
            print('正常输出' * 3000)
        traces = {}
        ordinary = trace.separate_output(capture.getvalue(), traces)
        self.assertEqual(len(ordinary), 5000)
        self.assertNotIn(trace.PREFIX, ordinary)
        self.assertEqual(set(traces), set(days))
        out = StringIO()
        board_amounts = board['daily']['amount']
        self.assertEqual(board_amounts, [0.03]*3)
        with TemporaryDirectory() as folder:
            root = Path(folder)
            site = root / 'site'
            site.mkdir()
            board = site / 'data.js'
            old = b'window.__DATA = {"daily":{"dates":[],"amount":[]}};'
            board.write_bytes(old)
            (site / 'broad.js').write_text('window.__BROAD = {};')
            (site / 'minute-history.json').write_text(json.dumps({'days': {d: [0] for d in days}}))
            candidate = 'window.__DATA = ' + json.dumps({'daily': {'dates': days, 'amount': board_amounts}}) + ';'
            with (patch.object(quality, 'ROOT', root), patch.object(quality, 'SITE', site),
                  patch.object(quality, 'validate', return_value={}),
                  patch.object(quality, 'latest', return_value=days[0]),
                  patch.object(refresh, 'warnings', return_value=[])):
                saved = refresh.snapshot(['site/data.js'])
                def validate():
                    board.write_text(candidate)
                    refresh.validate_related_or_restore(saved, ['daily'], {'daily': {'ok': True}},
                                                        {}, days, datetime(2026,12,4,18), traces)
                with redirect_stdout(out):
                    validate()
                self.assertEqual(board.read_bytes(), old)
                with patch.object(trace, 'report', side_effect=OSError('模拟日志不可写')):
                    validate()
                self.assertEqual(board.read_bytes(), old)
                (site / 'minute-history.json').write_text(json.dumps({'days': {d: [0.03] for d in days}}))
                with patch.object(trace, 'report') as emit:
                    validate()
                    emit.assert_not_called()
                self.assertEqual(board.read_bytes(), candidate.encode())
                self.assertEqual({f.name for f in site.iterdir()}, {'data.js','broad.js','minute-history.json'})
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 21)
        for i, c in enumerate(codes):
            self.assertIn(f'{days[0]} {c} {sources[c][0]} ', lines[i])
            self.assertIn('东财空对象回退后采用' if i%2 else '直接采用', lines[i])
            self.assertIn('2026-12-01 至 2026-12-04', lines[i])
            self.assertIn(f'{150001.125+i} 元', lines[i])
        self.assertIn('3000212.500 元，候选日度 0.03 亿元', lines[-1])
