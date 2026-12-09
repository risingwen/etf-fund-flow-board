"""损坏数据与网络故障注入：证明错误能在发布前被发现和回滚。"""
import copy
import csv
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import data_quality as q
import update_funds as uf
from refresh_all import transaction,freshness
from update_funds import complete_sz_shares


class QualityTests(unittest.TestCase):
    def modified(self,file,change,check):
        original=q.read;value=copy.deepcopy(original(file));change(value)
        def read(name):return value if name in (file,'site/'+file) else original(name)
        with patch.object(q,'read',side_effect=read):
            with self.assertRaises((ValueError,KeyError,TypeError)):check()

    def test_real_release_files_pass(self):
        for name in q.MODULES:q.validate(name)
        q.cross_validate()

    def test_duplicate_date_is_rejected(self):
        self.modified('data.js',lambda x:x['daily']['dates'].__setitem__(-1,x['daily']['dates'][-2]),lambda:q.validate('daily'))

    def test_missing_whole_day_is_rejected(self):
        calendar=q.read('data-quality.json')['calendar']['dates']
        def change(x):
            for k in ('dates','amount','netflow','idx','nfCov','amtCov'):x['daily'][k].pop(-2)
        self.modified('data.js',change,lambda:q.check_calendar('daily',calendar))

    def test_incomplete_share_report_is_refetched_by_day(self):
        members={'158009':{'listed':'2026-08-06'}};days=['2026-11-16','2026-11-17']
        with patch('update_funds.szse_shares',side_effect=[{(days[0],'158009'):10},{(days[1],'158009'):11}]) as source:
            result=complete_sz_shares(members,days)
            self.assertEqual(result[(days[1],'158009')],11)
            self.assertEqual(source.call_args.args[1:],(days[1],days[1]))
        with patch('update_funds.szse_shares',return_value={}):
            with self.assertRaisesRegex(ValueError,'不填零'):complete_sz_shares(members,days)

    def test_first_listing_enters_fund_archive_on_the_first_eligible_day(self):
        cutoff, listing = '2026-11-30', '2026-12-01'
        member = {'code': '562690', 'listed': listing, 'groups': ['养殖'], 'kind': '主题'}
        with tempfile.TemporaryDirectory() as tmp, patch.object(uf, 'ROOT', Path(tmp)), \
                patch.object(uf, 'PATH', Path(tmp) / 'funds.json'), \
                patch.object(uf, 'universe', return_value={'562690': member}), \
                patch.object(uf, 'complete_sz_shares', return_value={}), \
                patch.object(uf, '_sse_one', return_value={str(code): (100,) for code in range(562500, 563000)}), \
                patch.object(uf, 'nav_values', return_value={listing: 1.0}), \
                patch.object(uf, 'datetime', wraps=datetime) as clock, \
                patch.object(uf, 'tdx_daily') as source:
            # 北京时间 12 月 8 日计算出的截止日为 12 月 7 日；11 月 30 日正好落后 7 天。
            clock.now.return_value = datetime(2026, 12, 8, 9, tzinfo=uf.EAST_ASIA)
            source.return_value = {day: (1, 100) for day in ['2026-11-26', '2026-11-27', cutoff]}
            first = uf.update()
            self.assertEqual(first['dates'][-1], cutoff)
            self.assertNotIn('562690', first['funds'])
            source.return_value[listing] = (1, 100)
            first_day = uf.update()['funds']['562690']['daily']
            self.assertEqual([row['date'] for row in first_day], [listing])
            self.assertIsNone(first_day[0]['flow'])

    def test_fund_calendar_eight_days_behind_cutoff_is_rejected(self):
        with patch.object(uf, 'datetime', wraps=datetime) as clock, \
                patch.object(uf, 'read_json', return_value={'funds': {}, 'dates': []}), \
                patch.object(uf, 'tdx_daily', return_value={'2026-11-30': (1, 100)}) as source:
            clock.now.return_value = datetime(2026, 12, 9, 9, tzinfo=uf.EAST_ASIA)
            with self.assertRaisesRegex(ValueError, '交易日历尚未更新'):
                uf.update()
            clock.now.assert_called_once_with(uf.EAST_ASIA)
            source.assert_called_once_with('1.000001', '2025-01-01', '2026-12-08')

    def test_future_directory_member_is_required_only_from_listing(self):
        archive = q.read('funds.json')
        cutoff = date.fromisoformat(archive['dates'][-1])
        themes = copy.deepcopy(q.read('themes.json'))
        with (q.ROOT / 'reference/data/broad_members.csv').open(encoding='utf-8', newline='') as stream:
            used = {row['code'] for row in csv.DictReader(stream)}
        used.update(archive['funds'])
        used.update(row['code'] for group in themes['groups'] for row in group['members'])
        code = next(str(value) for value in range(999999, 899999, -1) if str(value) not in used)
        member = {'code': code, 'listed': (cutoff + timedelta(days=1)).isoformat()}
        themes['groups'][0]['members'].append(member)
        fixtures = {'site/funds.json': archive, 'themes.json': themes}
        with patch.object(q, 'read', side_effect=fixtures.__getitem__):
            q.validate('funds')
            member['listed'] = cutoff.isoformat()
            with self.assertRaisesRegex(ValueError, '目录覆盖不一致'):
                q.validate('funds')

    def test_listed_fund_rejects_empty_duplicate_and_reversed_dates(self):
        for change in (lambda rows: rows.clear(), lambda rows: rows.append(rows[-1]), lambda rows: rows.reverse()):
            with self.subTest(change=change):
                self.modified('funds.json', lambda x: change(x['funds']['510300']['daily']), lambda: q.validate('funds'))

    def test_missing_constituent_is_rejected(self):
        self.modified('funds.json',lambda x:x['funds'].pop('510300'),lambda:q.validate('funds'))

    def test_cross_module_gate_rejects_incomplete_directory_update(self):
        self.modified('funds.json',lambda x:x['funds'].pop('510300'),q.cross_validate)

    def test_flow_cannot_change_without_shares(self):
        self.modified('funds.json',lambda x:x['funds']['510300']['daily'][-1].__setitem__('flow',99999),lambda:q.validate('funds'))

    def test_wrong_amount_units_are_rejected(self):
        self.modified('data.js',lambda x:x['daily']['amount'].__setitem__(-1,x['daily']['amount'][-1]*10000),q.cross_validate)

    def test_missing_minute_cannot_be_zero_filled(self):
        self.modified('minute-history.json',lambda x:x['days'][x['calendar'][-1]].__setitem__(30,0),lambda:q.validate('minute'))

    def test_margin_audit_is_bound_to_published_numbers(self):
        self.modified('site/audit/market-coverage.json',lambda x:x['rows'][0].__setitem__('balanceYuan',1),lambda:q.validate('margin'))

    def test_null_nav_with_share_change_is_rejected(self):
        def change(x):
            a=x['funds']['510300']['daily'][-1];a.update(nav=None,aum=None,premium=None,shares=a['shares']+10)
        self.modified('funds.json',change,lambda:q.validate('funds'))

    def test_rounded_zero_flow_is_not_missing(self):
        x=q.read('funds.json');rows=[r for f in x['funds'].values() for r in f['daily']]
        self.assertTrue(any(r['flow']==0 for r in rows));q.validate('funds')

    def test_split_is_not_counted_as_subscription(self):
        rows={r['date']:r for r in q.read('funds.json')['funds']['512220']['daily']}
        before,after=rows['2026-11-04'],rows['2026-11-05']
        expected=(after['shares']-before['shares']*3)*after['nav']
        self.assertAlmostEqual(after['flow'],expected,places=5)
        self.assertLess(after['flow'],0)
        self.assertAlmostEqual(after['premium'],(after['close']/3/after['nav']-1)*100,places=3)

    def test_unknown_nav_jump_is_blocked_even_when_identities_match(self):
        def change(x):
            r=x['funds']['510300']['daily'][-1];r['nav']/=3;r['aum']=round(r['shares']*r['nav'],6)
            r['flow']=round((r['shares']-x['funds']['510300']['daily'][-2]['shares'])*r['nav'],6)
            r['premium']=round((r['close']/r['nav']-1)*100,4)
        self.modified('funds.json',change,lambda:q.validate('funds'))

    def test_weekend_lag_uses_trading_days(self):
        cal=['2026-11-12','2026-11-13','2026-11-16','2026-11-17']
        self.assertEqual(freshness('daily','2026-11-13',cal,datetime(2026,11,16,9,tzinfo=q.ZONE))['lag'],0)
        self.assertEqual(freshness('daily','2026-11-13',cal,datetime(2026,11,17,9,tzinfo=q.ZONE))['lag'],1)
        self.assertEqual(freshness('themes','2026-11-16',cal,datetime(2026,11,17,14,tzinfo=q.ZONE))['lag'],0)
        self.assertEqual(freshness('themes','2026-11-16',cal,datetime(2026,11,17,16,tzinfo=q.ZONE))['lag'],1)

    def test_failed_candidate_is_restored_and_other_module_continues(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);(root/'a').write_bytes(b'valid');(root/'b').write_bytes(b'other')
            with patch.object(q,'ROOT',root),patch.object(q,'MODULES',{'a':['a'],'b':['b']}),patch.object(q,'latest',return_value='2026-11-16'),patch.object(q,'validate',return_value={}),patch.object(q,'cross_validate'):
                def bad():
                    (root/'a').write_bytes(b'partial')
                    raise ConnectionError('源站中断')
                result=transaction('a',bad)
                self.assertFalse(result['ok']);self.assertEqual(result['failureType'],'source');self.assertEqual((root/'a').read_bytes(),b'valid')
                result=transaction('b',lambda:(root/'b').write_bytes(b'newvalid'))
                self.assertTrue(result['ok']);self.assertEqual((root/'b').read_bytes(),b'newvalid')
                with patch.object(q,'validate',side_effect=ValueError('单位错误')):
                    result=transaction('a',lambda:(root/'a').write_bytes(b'badunits'))
                    self.assertEqual(result['failureType'],'validation');self.assertEqual((root/'a').read_bytes(),b'valid')

    def test_file_changed_after_validation_cannot_publish(self):
        with patch.object(q,'hashes',return_value={'x':'changed'}):
            with self.assertRaisesRegex(ValueError,'尚未完成校验'):q.validate_release()


if __name__=='__main__':unittest.main()
