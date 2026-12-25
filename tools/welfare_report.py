"""Daily report for the welfare job radar: shortlist, then publish.

The report is written by a person or an assistant who reads the adverts; this
tool does the two mechanical halves around that judgement.

  candidates   print source health and the posts worth reading, each with a
               short id, so the writer can decide what to say about them
  publish      take the writer's decisions (ids plus one-line notes, and any
               posts found by hand elsewhere), fill in titles, links and dates
               from the radar data, check them, write dist/data/report.json
               and print the same report as text

Titles, links, deadlines and levels of radar posts always come from the data,
never from the decisions file, so a report cannot cite a post that is not
there or link it to the wrong page.

    python3 -I tools/welfare_report.py candidates
    python3 -I tools/welfare_report.py publish decisions.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

HKT = timezone(timedelta(hours=8))
LEVELS = {'degree': '學位級', 'diploma': '文憑或以上', 'unknown': '學歷未列明'}
SECTIONS = [('notable', '值得留意'), ('less', '非首選（院舍、學校社工、復康及精神健康、偏遠地區）'), ('other', '其他社工職位')]
BOARDS = ('官方網站', 'JobsDB', 'CTgoodjobs', '明報 JUMP', '社聯職位板')
TELLING = re.compile(r'社工|社會工作|學位|文憑|經驗|工作地點|地點|地區|截止|輪班|通宵|留宿|合約|半職|兼職|薪|'
                     r'social work|degree|diploma|experience|location|contract|shift|salary', re.I)
# The report goes on a public page: it describes posts, never the reader.
PERSONAL = re.compile(r'朋友|你個|佢得|佢有')
WEEKDAYS = '一二三四五六日'


def parse(stamp: str | None):
    return datetime.fromisoformat(stamp.replace('Z', '+00:00')) if stamp else None


def load(root: Path) -> dict:
    """Every post the radar holds. The page's own feed leaves out posts listed
    more than a month ago, but such a post can still be open and closing soon."""
    for name in ('jobs-archive.json', 'jobs.json'):
        try:
            with (root / 'dist/data' / name).open(encoding='utf-8') as handle:
                return json.load(handle)
        except FileNotFoundError:
            continue
    raise SystemExit('搵唔到職位資料（dist/data/jobs.json）')


def tags_of(job: dict) -> list[dict]:
    return job.get('subjects') or []


def less_preferred(job: dict) -> list[str]:
    return [tag['label'].split('：', 1)[-1] for tag in tags_of(job) if tag['id'].startswith('less-')]


def is_open(job: dict, today: str) -> bool:
    return job.get('status') in (None, 'open') and not (job.get('deadline') and job['deadline'] < today)


def effective_date(job: dict) -> str:
    """The day a post appeared: the advert's own date, else when the radar first saw it."""
    first = parse(job.get('first_seen'))
    return job.get('posted_date') or (first.astimezone(HKT).strftime('%Y-%m-%d') if first else '')


def baseline(feed: dict):
    """When the radar's records begin. Posts first seen then were not new that
    day; they were simply the first ones it ever read."""
    seen = [parse(job.get('first_seen')) for job in feed['jobs'] if job.get('first_seen')]
    return min(seen) if seen else None


def new_today(job: dict, now: datetime, start) -> bool:
    first = parse(job.get('first_seen'))
    return bool(first and now - first <= timedelta(hours=30) and start and first - start > timedelta(hours=12))


def closing_soon(job: dict, now: datetime) -> bool:
    if job.get('deadline_type') != 'closing' or not job.get('deadline'):
        return False
    today = now.astimezone(HKT).date()
    return 0 <= (datetime.fromisoformat(job['deadline']).date() - today).days <= 3


def brief(job: dict, limit: int) -> str:
    """The lines of an advert that say who can apply and where the work is."""
    lines = [line.strip() for line in (job.get('description') or '').splitlines() if line.strip()]
    chosen = [line for line in lines if TELLING.search(line)] or lines
    return ' / '.join(chosen)[:limit]


def short(job: dict) -> str:
    return job['id'][:10]


def describe(job: dict) -> str:
    areas = [tag['label'] for tag in tags_of(job) if not tag['id'].startswith(('level-', 'years-', 'less-', 'senior'))]
    years = job.get('required_years')
    parts = [LEVELS.get(job.get('level'), '—'), '冇年資要求' if years == 0 else (f'要 {years} 年' if years else '年資未知')]
    if any(tag['id'] == 'senior' for tag in tags_of(job)):
        parts.append('主管／督導')
    if less_preferred(job):
        parts.append('非首選：' + '、'.join(less_preferred(job)))
    return '｜'.join(parts + areas)


def source_lines(feed: dict) -> list[dict]:
    rows = []
    for source in feed['sources']:
        if source.get('status') == 'ok':
            continue
        rows.append({'id': source['id'], 'name': source.get('institution', source['id']), 'status': source.get('status'),
                     'url': source.get('url'), 'errors': ' / '.join(source.get('errors') or [])[:160]})
    return rows


def last_report(root: Path) -> dict:
    """The report now on the site: what the reader has already been shown."""
    try:
        with (root / 'dist/data/report.json').open(encoding='utf-8') as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


KEEP_REPORTED_DAYS = 45
SHOWN_DAYS = 7  # today's report and the six days before it stay on the page


def triple(item: dict) -> tuple:
    # Several posts of one organisation can share a page and a title; the reference tells them apart.
    return (item.get('url'), item.get('title'), item.get('reference') or '')


def keys_of(item: dict) -> set:
    return {triple(item)} | ({item['id']} if item.get('id') else set())


def reported_rows(previous: dict, today: str) -> list[dict]:
    """Every post an earlier report showed, with the day it was first shown.

    Each report carries this list forward, so a post is known as reported long
    after the report that showed it has been replaced. A report of the same
    day is an earlier version of today's, not an earlier report."""
    rows = {}

    def add(item: dict, day: str, by_hand: bool):
        known = rows.get(triple(item))
        if known is None or day < known['date']:
            rows[triple(item)] = {'url': item.get('url'), 'title': item.get('title'), 'reference': item.get('reference') or '',
                                  **({'id': item['id']} if item.get('id') else {}), 'date': day, **({'by_hand': True} if by_hand else {})}
    for row in previous.get('reported', []):
        if isinstance(row, dict) and row.get('date') and row.get('url'):
            add(row, row['date'], bool(row.get('by_hand')))
    if previous.get('date') and previous['date'] < today:
        for section in previous.get('sections', []):
            for item in section.get('items', []):
                add(item, previous['date'], bool(item.get('source')))
    cutoff = (date.fromisoformat(today) - timedelta(days=KEEP_REPORTED_DAYS)).isoformat()
    return sorted((row for row in rows.values() if row['date'] >= cutoff), key=lambda row: (row['date'], row['url'] or '', row['title'] or ''))


def first_reported(rows: list[dict]) -> dict:
    return {key: row for row in rows for key in keys_of(row)}


def earlier_days(previous: dict, today: str, feed: dict, now: datetime, shown_today: set) -> list[dict]:
    """The six days before today, for the reader who missed one: what each day's
    report showed, less what has since closed and what today's report shows again."""
    days = {}
    if previous.get('date') and previous['date'] < today:
        days[previous['date']] = [{**item, 'group': section.get('id')} for section in previous.get('sections', [])
                                  if section.get('id') in ('notable', 'less') for item in section.get('items', [])]
    for day in previous.get('earlier', []):
        if isinstance(day, dict) and day.get('date') and day['date'] not in days:
            days[day['date']] = [item for item in day.get('items', []) if isinstance(item, dict)]
    oldest = (date.fromisoformat(today) - timedelta(days=SHOWN_DAYS - 1)).isoformat()
    still_open = {key: job for job in feed['jobs'] if is_open(job, today) for key in keys_of(job)}
    kept_days = []
    for day in sorted(days, reverse=True):
        if not oldest <= day < today:
            continue
        kept = []
        for item in days[day]:
            if keys_of(item) & shown_today:
                continue  # back in today's report
            if item.get('source'):
                # Found by hand on a job board: the radar cannot tell when it is taken down.
                if item.get('deadline') and item['deadline'] < today:
                    continue
                closing = bool(item.get('deadline') and (date.fromisoformat(item['deadline']) - date.fromisoformat(today)).days <= 3)
            else:
                job = next((still_open[key] for key in keys_of(item) if key in still_open), None)
                if job is None:
                    continue  # closed, withdrawn or past its deadline
                item = {**item, 'id': job['id'], 'deadline': job.get('deadline') if job.get('deadline_type') == 'closing' else None}
                closing = closing_soon(job, now)
            kept.append({**item, 'new_today': False, 'closing_soon': closing, 'reported_on': None})
        if kept:
            kept_days.append({'date': day, 'items': kept})
    return kept_days


def candidates(root: Path, days: int, limit: int, now=None) -> str:
    feed = load(root)
    last = last_report(root)
    now = now or datetime.now(timezone.utc)
    today, since = now.astimezone(HKT).strftime('%Y-%m-%d'), (now.astimezone(HKT) - timedelta(days=days - 1)).strftime('%Y-%m-%d')
    reported = first_reported(reported_rows(last, today))
    start = baseline(feed)
    out = [f"DATA {feed['meta'].get('generated_at')} | NOW {now.astimezone(HKT):%Y-%m-%d %H:%M} HKT | posts since {since} | records begin {start.astimezone(HKT):%Y-%m-%d %H:%M}" if start else 'NO DATA']
    out.append(f"LAST REPORT {last.get('date') or 'none'} | {len(reported_rows(last, today))} posts reported in the last {KEEP_REPORTED_DAYS} days")
    for row in source_lines(feed):
        out.append(f"SOURCE {row['id']} {row['name']} {row['status']} | {row['url']} | {row['errors']}")
    open_jobs = [job for job in feed['jobs'] if is_open(job, today) and job.get('role') == 'social-worker']
    recent = [job for job in open_jobs if effective_date(job) >= since]
    groups = {
        'A 啱申請（最近新出）': [job for job in recent if job.get('matches') and not less_preferred(job)],
        'B 啱申請但非首選（最近新出）': [job for job in recent if job.get('matches') and less_preferred(job)],
        'D 三日內截止（啱申請，唔計幾時刊登）': [job for job in open_jobs if job.get('matches') and closing_soon(job, now) and effective_date(job) < since],
    }
    for name, jobs in groups.items():
        out.append(f'\n== {name}：{len(jobs)} 個')
        def earlier_of(job):
            return next((reported[key] for key in keys_of(job) if key in reported), None)
        for job in sorted(jobs, key=lambda j: (bool(earlier_of(j)), not new_today(j, now, start), j.get('deadline') or '9999', j['institution'])):
            earlier = earlier_of(job)
            flags = ' '.join(flag for flag, on in (('今日新增', new_today(job, now, start) and not earlier), ('快截止', closing_soon(job, now)),
                                                    (f"上次已報({earlier['date'][5:]})" if earlier else '', earlier)) if on)
            out.append(f"[{short(job)}] {flags} {job['institution']}｜{job['title']}"
                       f"{'｜' + job['reference'] if job.get('reference') else ''}\n    {describe(job)}｜截止 {job.get('deadline') or '未列'}"
                       f"｜出現 {effective_date(job)}\n    {job['url']}\n    {brief(job, limit)}")
    others = [job for job in recent if not job.get('matches')]
    out.append(f'\n== C 其他社工職位（最近新出，唔符合條件）：{len(others)} 個')
    for job in sorted(others, key=lambda j: (j['institution'], j['title'])):
        out.append(f"[{short(job)}] {job['institution']}｜{job['title']}｜{describe(job)}｜截止 {job.get('deadline') or '未列'}")
    by_hand = [row for row in reported_rows(last, today) if row.get('by_hand')]
    out.append(f"\n== 之前報告人手補查過嘅職位（再見到就唔使重複報，除非快截止）：{len(by_hand)} 個")
    for row in sorted(by_hand, key=lambda row: row['date'], reverse=True):
        out.append(f"已報({row['date'][5:]})｜{row['title']}｜{row['url']}")
    return '\n'.join(out)


def checked_url(value: str) -> str:
    bits = urlsplit(str(value or ''))
    if bits.scheme != 'https' or not bits.netloc or bits.username or bits.password:
        raise ValueError(f'連結要係 https 官方或求職網網址：{value!r}')
    return str(value)


def checked_text(value, limit: int, what: str) -> str:
    text = ' '.join(str(value or '').split())
    if len(text) > limit:
        raise ValueError(f'{what}太長（最多 {limit} 字）：{text[:30]}…')
    if PERSONAL.search(text):
        raise ValueError(f'{what}唔可以提及任何人，只寫職位本身：{text[:40]}')
    return text


def radar_item(job: dict, note: str, now: datetime, start) -> dict:
    years = job.get('required_years')
    return {'id': job['id'], 'institution': job['institution'], 'title': job['title'], 'url': checked_url(job['url']),
            'reference': job.get('reference') or '', 'source': '',
            'level': LEVELS.get(job.get('level'), ''), 'years': '' if years is None else ('冇年資要求' if years == 0 else f'要 {years} 年經驗'),
            'deadline': job.get('deadline') if job.get('deadline_type') == 'closing' else None,
            # 'posted' is the advert's own date; 'seen' is the day the radar first found it.
            'listed': effective_date(job) or None, 'listed_basis': 'posted' if job.get('posted_date') else 'seen',
            'new_today': new_today(job, now, start), 'closing_soon': closing_soon(job, now),
            # Only the 'not preferred' marks: the note says what the service is, in the advert's own terms.
            'tags': [tag['label'] for tag in tags_of(job) if tag['id'].startswith('less-')], 'note': note}


def build(feed: dict, decisions: dict, manual: list[dict], now=None, previous: dict | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(HKT).strftime('%Y-%m-%d')
    start = baseline(feed)
    by_prefix = {}
    for job in feed['jobs']:
        by_prefix.setdefault(short(job), []).append(job)
    used, sections = set(), []
    extras, placed = decisions.get('extra', []), set()

    def by_hand(entry: dict) -> dict:
        if entry.get('source') not in BOARDS:
            raise ValueError(f"人手補查嘅職位要寫明來源（{'、'.join(BOARDS)}）：{entry.get('title')}")
        deadline = entry.get('deadline')
        if deadline and not re.fullmatch(r'20\d\d-\d\d-\d\d', deadline):
            raise ValueError(f'截止日期要寫 yyyy-mm-dd：{deadline!r}')
        item = {'institution': checked_text(entry.get('institution'), 60, '機構'), 'title': checked_text(entry.get('title'), 140, '職位'),
                'url': checked_url(entry.get('url')), 'reference': checked_text(entry.get('reference'), 60, '編號'),
                'source': entry['source'], 'level': checked_text(entry.get('level'), 12, '級別'),
                'years': checked_text(entry.get('years'), 20, '年資'), 'deadline': deadline or None,
                'listed': entry.get('listed') or None, 'listed_basis': 'posted' if entry.get('listed') else '',
                'new_today': bool(entry.get('new_today')),
                'closing_soon': bool(deadline and 0 <= (datetime.fromisoformat(deadline).date() - now.astimezone(HKT).date()).days <= 3),
                'tags': [checked_text(tag, 16, '標籤') for tag in entry.get('tags', [])][:5],
                'note': checked_text(entry.get('note'), 220, '說明')}
        if not item['institution'] or not item['title']:
            raise ValueError('人手補查嘅職位要有機構同職位名')
        return item

    for key, title in SECTIONS:
        items = []
        for entry in decisions.get(key, []):
            if 'extra' in entry:
                # A post found by hand, placed among the radar's posts: {"extra": its place in the extra list, from 0}.
                index = entry['extra']
                if not isinstance(index, int) or not 0 <= index < len(extras) or index in placed:
                    raise ValueError(f'extra 嘅編號唔啱或者重複：{index!r}')
                if extras[index].get('section', 'notable') != key:
                    raise ValueError(f"人手補查嘅職位放錯咗組：{extras[index].get('title')}")
                placed.add(index)
                items.append(by_hand(extras[index]))
                continue
            found = by_prefix.get(str(entry.get('id', ''))[:10], [])
            if len(found) != 1:
                raise ValueError(f"搵唔到職位 id {entry.get('id')!r}；id 要照 candidates 印出嚟嗰個")
            job = found[0]
            if job['id'] in used:
                raise ValueError(f"職位重複出現：{job['title']}")
            if not is_open(job, today):
                raise ValueError(f"職位已截止或者已消失，唔好再報：{job['title']}")
            used.add(job['id'])
            items.append(radar_item(job, checked_text(entry.get('note'), 220, '說明'), now, start))
        # Posts found by hand that were given no place follow the radar's posts.
        items += [by_hand(entry) for index, entry in enumerate(extras) if index not in placed and entry.get('section', 'notable') == key]
        sections.append({'id': key, 'title': title, 'items': items})
    unknown = [entry for entry in decisions.get('extra', []) if entry.get('section', 'notable') not in dict(SECTIONS)]
    if unknown:
        raise ValueError(f"extra 嘅 section 只可以係 {', '.join(dict(SECTIONS))}")
    notes = {entry['id']: checked_text(entry.get('note'), 200, '來源說明') for entry in decisions.get('sources', []) if entry.get('id')}
    sources = [{'name': row['name'], 'url': row['url'], 'status': {'manual': '要自己睇', 'unreachable': '今日讀唔到', 'partial': '未讀齊', 'error': '讀取出錯'}.get(row['status'], row['status']),
                'note': notes.get(row['id'], '')} for row in source_lines(feed)]
    # A post that an earlier report showed is back for a reason (it closes soon); it is not new.
    rows = reported_rows(previous or {}, today)
    before = first_reported(rows)
    for section in sections:
        for item in section['items']:
            earlier = next((before[key] for key in keys_of(item) if key in before), None)
            item['reported_on'] = earlier['date'] if earlier else None
            item['new_today'] = item['new_today'] and not earlier
    shown_today = {key for section in sections for item in section['items'] for key in keys_of(item)}
    counts = {key: len(section['items']) for key, section in zip(dict(SECTIONS), sections)}
    flat = [item for section in sections[:2] for item in section['items']]
    counts.update(new_today=sum(item['new_today'] for item in flat), closing_soon=sum(item['closing_soon'] for item in flat))
    headline = checked_text(decisions.get('headline'), 120, '標題') or (
        f"今日有 {counts['notable']} 個值得留意嘅社工職位" + (f"，其中 {counts['new_today']} 個今日新增" if counts['new_today'] else ''))
    return {'schema_version': 1, 'date': today, 'generated_at': now.astimezone(HKT).isoformat(timespec='minutes'),
            'data_generated_at': feed['meta'].get('generated_at'), 'headline': headline,
            'summary': checked_text(decisions.get('summary'), 400, '摘要'), 'counts': counts, 'sections': sections,
            'boards_checked': [checked_text(line, 160, '補查說明') for line in decisions.get('boards_checked', [])][:8],
            'sources': sources, 'manual': manual,
            'remarks': [checked_text(line, 240, '備註') for line in decisions.get('remarks', [])][:6],
            'earlier': earlier_days(previous or {}, today, feed, now, shown_today), 'reported': rows}


def listed_text(item: dict) -> str:
    """'12月22日刊登' from the advert's own date, or '12月24日首次見到' when only the radar's first sighting is known."""
    try:
        day = date.fromisoformat(item.get('listed') or '')
    except ValueError:
        return ''
    return f"{day.month}月{day.day}日" + ('刊登' if item.get('listed_basis') == 'posted' else '首次見到')


def line_for(item: dict) -> str:
    facts = [fact for fact in (item['level'], item['years'], listed_text(item), f"截止 {item['deadline']}" if item['deadline'] else '', *item['tags']) if fact]
    marks = ''.join(mark for mark, on in (('【今日新增】', item['new_today']), ('【快截止】', item['closing_soon']),
                                          ('【之前報過】', item.get('reported_on'))) if on)
    via = f"（{item['source']}）" if item['source'] else ''
    tail = f" — {item['note']}" if item['note'] else ''
    # Several posts of one organisation often share a title; the reference tells them apart.
    ref = f"（{item['reference']}）" if item['reference'] and item['reference'] not in item['title'] else ''
    return f"- {marks}{item['institution']}：[{item['title']}]({item['url']}){ref}{via}｜{'、'.join(facts)}{tail}"


def render(report: dict, site: str) -> str:
    day = datetime.fromisoformat(report['date'])
    out = [f"**社福雷達每日職位報告　{day.month}月{day.day}日（星期{WEEKDAYS[day.weekday()]}）**", '', report['headline'] + '。', f'網站：{site}']
    if report['summary']:
        out += ['', report['summary']]
    for section in report['sections']:
        if section['items']:
            out += ['', f"**{section['title']}（{len(section['items'])}）**"] + [line_for(item) for item in section['items']]
    if report['boards_checked']:
        out += ['', '**求職網補查**'] + [f'- {line}' for line in report['boards_checked']]
    if report['sources']:
        out += ['', '**讀唔齊嘅來源**'] + [f"- [{row['name']}]({row['url']})：{row['status']}{'；' + row['note'] if row['note'] else ''}" for row in report['sources']]
    if report['manual']:
        out += ['', '**程式冇涵蓋、要自己睇嘅機構**', '、'.join(f"[{row['name']}]({row['url']})" for row in report['manual'])]
    if report['remarks']:
        out += [''] + [f'- {line}' for line in report['remarks']]
    return '\n'.join(out)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('command', choices=['candidates', 'publish'])
    parser.add_argument('decisions', nargs='?')
    parser.add_argument('--root', default='.')
    parser.add_argument('--days', type=int, default=7)
    parser.add_argument('--text', type=int, default=420, help='characters of each advert to print')
    args = parser.parse_args(argv)
    root = Path(args.root)
    if args.command == 'candidates':
        print(candidates(root, args.days, args.text))
        return
    if not args.decisions:
        raise SystemExit('publish 要畀 decisions JSON 檔')
    feed = load(root)
    with open(args.decisions, encoding='utf-8') as handle:
        decisions = json.load(handle)
    with (root / 'dist/manual-sources.json').open(encoding='utf-8') as handle:
        manual = json.load(handle)
    with (root / 'dist/feed-config.json').open(encoding='utf-8') as handle:
        site = json.load(handle).get('site', '')
    try:
        report = build(feed, decisions, manual, previous=last_report(root))
    except ValueError as error:
        raise SystemExit(f'報告未發布：{error}')
    target = root / 'dist/data/report.json'
    target.write_text(json.dumps(report, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    print(render(report, site))
    print(f'\n已寫入 {target}', file=sys.stderr)


if __name__ == '__main__':
    main()
