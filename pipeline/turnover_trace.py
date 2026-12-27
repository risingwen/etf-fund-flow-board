"""仅在本次采集进程与父进程之间传递日度候选明细，不写发布文件。"""
import json
import math
import os
import re
from decimal import Decimal

PREFIX = 'ETF_TURNOVER_TRACE '
DAY = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}')
CODE = re.compile(r'[0-9]{6}')
OUTCOMES = {'东财': {'直接采用'}, '通达信': {'空对象', '请求失败', '响应解析失败'}}


def candidate(day, start, end, funds, sources, amount):
    if os.getenv('ETF_TRACE_DAILY') != '1':
        return
    try:
        rows = [[code, *sources[code], prices[day][1]] for code, (prices, _) in funds.items()]
        print(PREFIX + json.dumps([day, start, end, amount, rows], ensure_ascii=False))
    except Exception:
        print('日度逐券诊断不可用')


def separate_output(output, traces):
    """先从完整 stdout 提取记录，再截取普通输出；记录仅随本次父进程存活。"""
    ordinary = []
    for line in output.splitlines():
        if not line.startswith(PREFIX):
            ordinary.append(line)
            continue
        try:
            day, start, end, amount, rows = json.loads(line[len(PREFIX):])
            if not all(DAY.fullmatch(value) for value in (day, start, end)) or not start < day <= end:
                continue
            if len(rows) != 20 or len({row[0] for row in rows}) != 20:
                continue
            if not all(CODE.fullmatch(c) and outcome in OUTCOMES.get(s, ()) and math.isfinite(v) and v >= 0
                       for c, s, outcome, v in rows):
                continue
            if round(sum(v for _, _, _, v in rows) / 1e8, 2) == amount:
                traces[day] = start, end, amount, rows
        except (ValueError, TypeError, OverflowError, IndexError):
            continue
    return '\n'.join(ordinary)[-5000:]


def report(error, traces):
    match = re.match(r'^(\d{4}-\d{2}-\d{2}) 日成交额与分钟收盘额不一致。', str(error))
    if not match:
        return
    day = match[1]
    if day not in traces:
        print(f'{day} 本次无可用的候选逐券记录')
        return
    start, end, amount, rows = traces[day]
    for code, source, reason, yuan in rows:
        outcome = reason if source == '东财' else f'东财{reason}回退后采用'
        print(f'{day} {code} {source} {outcome} 请求范围 {start} 至 {end} 成交额 {yuan} 元')
    total = sum(Decimal(str(v)) for _, _, _, v in rows)
    print(f'{day} 共 {len(rows)} 券，原金额合计 {total} 元，候选日度 {amount} 亿元')
