"""Collectors for the social-welfare edition.

Welfare agencies publish vacancies in four shapes, and each gets one
config-driven collector here:

* ``wp_jobs``     a WordPress job-listing REST API (HKCSS job board)
* ``link_list``   a page of links, one advertisement per link (HTML or PDF)
* ``bulletin``    one PDF that holds every current vacancy
* ``page_posts``  one HTML page that holds every current vacancy
* ``table_bulletins``  a table of posts whose rows link to weekly PDFs, each
  PDF holding every post advertised that week

Nothing here guesses at an API or works round a block: every request goes
through PublicClient, which honours robots.txt, allowed hosts and pacing.
"""
from __future__ import annotations

import hashlib
import html
import io
import json
import re
from datetime import datetime, timedelta
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit

from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from .adapters import Batch, apply_deadline, body_text, soup_of
from .http import CrawlError, detail_jobs, mark_detail_failure, mark_detail_success
from .model import canonical_url, clean_text, parse_date, posted_from, record

# Posts that never need a social-work qualification are dropped at the list,
# so no request is spent on their advertisement.
SKIP_TITLES = (r'護士|護理員|護理助理|治療師|治療助理|司機|廚|文員|文書|秘書|照顧員|保健員|工友|職工|清潔|會計|教師|藥劑|中醫|配藥|庶務|維修|技工|保安|'
               r'船主|舍監|心理學家|導師|訓練員|服務員|事務員|助理員|活動助理|程序助理|院舍助理|服務助理|家務|[代替正副]家長|宿舍家長|幼兒工作員|福利工作員|復康工作員|'
               r'朋輩支援|校長|醫師|醫生|牙科|傳道|福音幹事|售貨員|'
               r'nurse|therapist|driver|cook|clerk|account|pharmac|technician|janitor|psychologist|instructor|\bIT\b')
GENERIC_LABEL = re.compile(r'^(?:(?:read|learn|view) more|more(?: details)?|view(?: details)?|details?|詳情|更多|更多詳情|詳細內容|詳細資料|查看|查看更多|查看詳情|了解更多|按此|'
                           r'apply(?: now| for job)?\.?|申請|立即申請|下載|download|pdf)?$', re.I)
# A date or a language badge that a list prints above the title, inside the same link.
BEFORE_TITLE = re.compile(r'^(?:20\d{2}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日|20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.]20\d{2}|(?:(?:EN|ENG|English|中|中文|繁|簡|简|繁體|簡體|简体|繁體中文|简体中文)[\s|/]*)+|NEW|HOT)$', re.I)
# 'Ref: ABC/SWA' names a grade but is not the post's title.
REFERENCE_LABEL = re.compile(r'^(?:職位|空缺)?編號\s*[:：]|^ref(?:erence)?\.?\s*(?:no\.?)?\s*[:：]', re.I)
SOCIAL_WORK_LINE = re.compile(r'社工|社會工作|social\s*worker|\bASWO\b|\bSWA\b', re.I)
REQUIREMENT_LINE = re.compile(r'[。；]|持|須|必須|負責|具備|具有|經驗|或以上|學歷|required|holder|registered under|responsib|experience', re.I)
QUALIFIED = re.compile(r'註冊社工|註冊社會工作者|registered social worker|社會工作[^，。；\n]{0,8}(?:學位|文憑)', re.I)
JOB_TITLE_LINE = re.compile(r'^[^，。；：,;:]{2,30}$')
JOB_TITLE_WORD = re.compile(r'員|主任|助理|幹事|師|經理|導師|officer|assistant|worker|manager|nurse|driver|coordinator', re.I)
# An English label needs "No"/"Code" or a colon after it, so that "refer to"
# and "reference to" in ordinary sentences are not read as a label.
REFERENCE = re.compile(r'(?:(?:職位|參考)編號\s*[:：︰]?|(?<![檔案電話牌照註冊登記])編號\s*[:：︰]|'
                       r'(?<![A-Za-z])Ref(?:erence)?\b\.?\s*(?:(?:No|Code|Number)\b\.?\s*[:：]?|[:：]))\s*'
                       r'(?:[(（]\s*(?:申請|工作)?(?:職位|參考)編號\s*[)）]\s*)?'
                       r'([A-Za-z0-9][A-Za-z0-9/()&_.\-]*(?:[ \t]?[-–][ \t]?[A-Za-z0-9/()&_.]+|[ \t]\d{2,5})?)', re.I)
# A heading that names a part of an advertisement, not a post.
SECTION_LABEL = re.compile(r'^(?:(?:key |main |major |job )?(?:responsibilities|duties|requirements|qualifications?|descriptions?)|applications?|how to apply|'
                           r'remarks?(?: ?/ ?statement)?|benefits|(?:主要)?職責|工作(?:範圍|內容|性質)|(?:入職)?(?:要求|條件)|資歷(?:要求)?|申請(?:方法|手續)|'
                           r'薪酬(?:及福利)?|福利|備註|職位空缺)\s*[:：]?$', re.I)
NUMBERED_POST = re.compile(
    r'(?m)^[ \t]*[(（]?(\d{1,3})[)）.、][ \t]*\n?[ \t]*(?P<title>[^\n【]{2,60}?)[ \t]*'
    r'(?:【\s*職位編號\s*[:：]\s*(?P<a>[^】\n]+)】|[(（]\s*(?:職位編號|Ref\.?(?:\s*No\.?)?)\s*[:：]?\s*(?P<c>[^)）\n]+)[)）]'
    r'|職位編號\s*[:：]\s*(?P<b>[A-Za-z0-9][A-Za-z0-9/&()\-]*(?:[ \t]\d{2,5})?))(?P<rest>[^\n]*)')
# A link that only says the full text is on the page in the other language.
POINTER_LABEL = re.compile(r'請參閱(?:英文|中文)版本?|see (?:the )?(?:english|chinese) version|(?:english|chinese) version only', re.I)
STUB_BODY = re.compile(r'請參閱(?:英文|中文)版本?|refer to (?:the )?(?:english|chinese) version', re.I)
DATED_LINE = re.compile(r'^(?P<label>[^\d\n]{0,14}?)\s*[:：]?\s*(?P<date>20\d{2}[-/.]\d{1,2}[-/.]\d{1,2})$')
SECTION_START = re.compile(r'(?m)^[ \t]*(\d{1,2})\.[ \t]*(?=\S)')
SECTION_REFERENCE = re.compile(r'[(（]?\s*(?:(?:職位)?編號|Ref\.?(?:\s*No\.?)?)\s*[:：︰]\s*(?P<ref>[^\n]+)')
FORM_LABEL = re.compile(r'^(?:your name|name|姓名|\*?姓名)$', re.I)
PLACEHOLDER_TITLE = '（標題待讀取）'
MARK = '\u2063'  # invisible: flags a line that the page marked up as a heading


def wanted(title: str, source: dict) -> bool:
    if source.get('skip_titles_extra') and re.search(source['skip_titles_extra'], title, re.I):
        return False
    # A title that names social work is always kept, whatever else it mentions.
    return bool(SOCIAL_WORK_LINE.search(title)) or not re.search(SKIP_TITLES, title, re.I)


def tight_dates(text: str) -> str:
    """'2026 年 12 月 25 日' written with spaces, closed up so the date is read."""
    # Some pages break one date over several lines ('2027' / '年1' / '月1' / '日'); only a whole date is joined up.
    text = re.sub(r'(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日', r'\1年\2月\3日', text)
    return re.sub(r'(?<=\d)[ \t]+(?=[年月日])|(?<=[年月])[ \t]+(?=\d)', '', text)


def pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    try:
        reader = PdfReader(io.BytesIO(data))
        return clean_text('\n'.join(page.extract_text() or '' for page in reader.pages))
    except Exception as error:  # pypdf raises several unrelated types
        raise CrawlError(f'PDF 未能讀取（{type(error).__name__}）。') from None


def main_text(soup, selector: str | None = None) -> str:
    node = soup.select_one(selector) if selector else None
    if node is None:
        node = next((found for found in (soup.select_one(css) for css in ('main', 'article', '[role=main]', '#content', '.content', 'body')) if found), None)
    if node is None:
        return ''
    copy = BeautifulSoup(str(node), 'html.parser')
    # ASP.NET pages wrap the whole body in one <form>, so forms must stay.
    for junk in copy.select('header, nav, footer, aside, .breadcrumb, .menu'):
        junk.decompose()
    return body_text(copy)


def reference_in(text: str) -> str:
    match = REFERENCE.search(text or '')
    if not match:
        return ''
    found = clean_text(match.group(1)).strip(' -–.')
    found = found.rstrip(')') if found.count(')') > found.count('(') else found
    return found if re.search(r'\d|[A-Z]{2}', found) else ''  # a plain word is not a reference


def with_page(url: str, param: str, page: int) -> str:
    bits = urlsplit(url)
    query = [(key, value) for key, value in parse_qsl(bits.query, keep_blank_values=True) if key != param] + [(param, str(page))]
    return urlunsplit((bits.scheme, bits.netloc, bits.path, urlencode(query), ''))


def between(text: str, marks) -> str:
    """The advert itself, on a site whose pages print their menus and footer in
    the same block: what follows the first mark and comes before the second."""
    start, end = marks
    at = text.find(start)
    if at != -1:
        text = text[at + len(start):]
    at = text.find(end)
    text = (text[:at] if at != -1 else text).strip()
    # Such pages also print a label and its value on separate lines ('截止日期：' then the date).
    return re.sub(r'\s*[:：][ \t]*\n[ \t]*(?=\S)', '：', text)


def day_first_dates(text: str) -> str:
    """'31/12/2026' rewritten as 2026-12-31, for a source whose pages were seen
    to write dates day first. The date reader itself never guesses the order."""
    def rewrite(match):
        day, month, year = int(match.group(1)), int(match.group(2)), match.group(3)
        return f'{year}-{month:02d}-{day:02d}' if 1 <= month <= 12 and 1 <= day <= 31 else match.group(0)
    return re.sub(r'(?<![\d/.-])(\d{1,2})[/.-](\d{1,2})[/.-](20\d{2})(?![\d/.-])', rewrite, text)


def without_params(url: str, names) -> str:
    """The address without query parameters that change from visit to visit
    (a timestamp, a 'back' marker) and so are no part of which post it is."""
    bits = urlsplit(url)
    kept = [(key, value) for key, value in parse_qsl(bits.query, keep_blank_values=True) if key not in names]
    return urlunsplit((bits.scheme, bits.netloc, bits.path, urlencode(kept), bits.fragment))


def slug_title(href: str) -> str:
    part = unquote(urlsplit(href).path.rstrip('/').rsplit('/', 1)[-1])
    part = re.sub(r'\.(?:pdf|html?|php|aspx)$', '', part, flags=re.I)
    part = re.sub(r'^\d+[-_]', '', part)
    words = re.sub(r'[-_]+', ' ', part).strip()
    return words if re.search(r'[A-Za-z\u4e00-\u9fff]{2}', words) and not re.fullmatch(r'[\d\s.]+|web posting[\d\s.]*', words, re.I) else ''


def row_label(anchor) -> str:
    """Title of a row whose own link only says 'details' or shows an icon."""
    node = anchor
    for _ in range(4):
        node = node.parent
        if node is None or node.name in ('body', 'html', 'main'):
            break
        if node.name in ('tr', 'li', 'article', 'div', 'section'):
            lines = [line for line in clean_text(node.get_text('\n', strip=True)).splitlines()
                     if not GENERIC_LABEL.match(line.strip()) and not BEFORE_TITLE.match(line.strip())]
            if lines and 2 <= len(lines[0]) <= 120 and len(lines) <= 12:
                return lines[0]
    return ''


def finish(job: dict, text: str):
    job.update(description=text, match_text=job['title'] + '\n' + text, detail_complete=True)
    if not job.get('reference'):
        job['reference'] = reference_in(job['title']) or reference_in(text[:1500])
    if re.search(r'半職|兼職|part[\s-]*time|half[\s-]*time', job['title'], re.I):
        job['employment_type'] = 'part-time'
    apply_deadline(job, tight_dates(text))
    if not job.get('posted_date'):
        # Where the advert prints its own posting date ('刊登日期：…'), that is when it was listed.
        job['posted_date'] = posted_from(tight_dates(text))


def collect_gov_vacancies(source: dict, client) -> Batch:
    """The Government's own open data on the vacancies it is advertising (Civil Service Bureau, published
    on data.gov.hk and refreshed hourly): every department's posts in one file. Only posts for social
    workers are kept: a post whose name says social work, or a post of a department named in
    `departments` whose entry requirements ask for a social-work qualification. The advertisement
    itself sits in an enquiry system that needs a browser, so every post links to that system's door."""
    response = client.response(source['api'])
    try:
        data = json.loads(response.content.decode('utf-8-sig'))
    except (ValueError, UnicodeDecodeError):
        raise CrawlError('政府職位空缺資料唔係 JSON，需要檢查。') from None
    groups = data.get('common') if isinstance(data, dict) else None
    rows = [row for group in groups or [] if isinstance(group, dict) for row in group.get('vacancies') or [] if isinstance(row, dict)]
    if not rows or not all(row.get('jobname') and row.get('deptnamejve') for row in rows):
        raise CrawlError('政府職位空缺資料格式已改變，或者入面冇任何職位；未當作零職位處理。')
    departments = re.compile(source.get('departments') or r'(?!)')
    result = Batch(pages=1)
    for row in rows:
        def value(key):
            found = str(row.get(key) or '').replace('\r', '').replace('\t', ' ').strip()
            return '' if found == 'None' else found
        title, department = value('jobname'), value('deptnamejve')
        if not (SOCIAL_WORK_LINE.search(title) or (departments.search(department) and QUALIFIED.search(value('entreq')))):
            continue
        parts = (('職責', 'duties'), ('入職條件', 'entreq'), ('薪酬', 'entrypay'), ('聘用條款', 'appterm'), ('申請手續', 'appmethod'))
        text = '\n'.join(f'{label}：\n{value(key)}' for label, key in parts if value(key))
        closing = value('enddate')[:10]
        if closing and not closing.startswith('2099'):  # 2099 is the file's way of saying there is no closing date
            text += f'\n截止申請日期：{closing}'
        job = record(source, title, source['url'], reference=value('jobid'), institution=department,
                     department=value('division'), posted_date=parse_date(value('pubdate')[:10]))
        finish(job, text)
        result.jobs.append(job)
    result.listing_complete = True
    result.explicit_empty = not result.jobs
    if not result.jobs:
        result.notes.append(f'政府職位空缺資料已讀取（{len(rows)} 個職位），當中未見社工職位。')
    return result


def collect_wp_jobs(source: dict, client) -> Batch:
    api, per_page = source['api'], int(source.get('per_page', 10))
    result, page, total_pages, seen = Batch(), 1, 1, set()
    while page <= total_pages:
        if page > int(source.get('max_pages', 40)):
            raise CrawlError('分頁超過安全上限，尚未完成檢索。')
        try:
            response = client.response(f'{api}?per_page={per_page}&page={page}')
        except CrawlError:
            if page > 1 and result.metrics.get('total_pages_unknown'):
                break  # ran one page past the end of a list that gave no page count
            raise
        try:
            items = response.json()
        except ValueError:
            raise CrawlError('職位 API 回傳的不是 JSON，需要檢查。') from None
        if not isinstance(items, list):
            raise CrawlError('職位 API 格式已改變，需要檢查。')
        if page == 1 and not items:
            raise CrawlError('職位 API 沒有任何項目；未當作零職位處理。')
        header = response.headers.get('X-WP-TotalPages')
        if header and str(header).isdigit():
            total_pages = int(header)
        else:
            result.metrics['total_pages_unknown'] = True
            total_pages = page + 1 if len(items) == per_page else page
        for item in items:
            link = item.get('link') or ''
            title = clean_text(html.unescape(BeautifulSoup((item.get('title') or {}).get('rendered', ''), 'html.parser').get_text(' ')))
            if not link or not title:
                raise CrawlError('職位 API 項目缺少標題或連結。')
            if link in seen or not wanted(title, source):
                continue
            seen.add(link)
            meta = item.get('meta') if isinstance(item.get('meta'), dict) else {}
            institution = clean_text(str(meta.get('_company_name') or '')) or source['institution']
            if source.get('skip_institutions') and re.search(source['skip_institutions'], institution):
                continue  # read from that organisation's own page, with the link to its own advert
            text = body_text(soup_of((item.get('content') or {}).get('rendered', '')))
            job = record(source, title, link, institution=institution, posted_date=parse_date(str(item.get('date') or '')[:10]))
            finish(job, text)
            result.jobs.append(job)
        result.pages += 1
        page += 1
    result.listing_complete = True
    return result


def page_links(soup, url: str, pattern):
    for anchor in soup.select('a[href]'):
        href = urljoin(url, anchor['href'])
        if not pattern.search(href):
            continue
        lines = clean_text(anchor.get_text('\n', strip=True)).splitlines()
        posted = None
        while lines and BEFORE_TITLE.match(lines[0].strip()):
            day = parse_date(tight_dates(lines[0]))
            if day and day <= datetime.now(ZoneInfo('Asia/Hong_Kong')).date().isoformat():
                posted = posted or day  # a day already past is when it was listed, not when it closes
            lines = lines[1:]
        label = lines[0] if lines else ''
        pointer = bool(POINTER_LABEL.search(label))
        if pointer:
            label = ''
        elif GENERIC_LABEL.match(label):
            label = row_label(anchor)  # also when the link held nothing but a date or a badge
        yield {'url': href, 'label': label, 'extra': ' '.join(lines[1:]), 'pointer': pointer, 'posted': posted}


def table_rows(soup, url: str, pattern):
    """One item per table row: the post named in the first cell, a date from
    the other cells, and the row's link where it has one."""
    for row in soup.select('tr'):
        cells = row.find_all('td')
        if len(cells) < 2:
            continue
        title = ' '.join(cells[0].get_text(' ', strip=True).split())
        if not title:
            continue
        posted = next((day for day in (parse_date(cell.get_text(' ', strip=True)) for cell in cells[1:]) if day), None)
        href = next((link for link in (urljoin(url, a['href']) for a in row.select('a[href]')) if pattern.search(link)), None)
        yield {'url': href, 'label': title, 'extra': '', 'pointer': False, 'posted': posted}


def listed_links(source: dict, client, result: Batch) -> dict:
    pattern = re.compile(source['link_pattern'])
    same_post = re.compile(source['same_post']) if source.get('same_post') else None
    items_on = table_rows if source.get('rows') == 'table' else page_links
    param, max_pages = source.get('page_param'), int(source.get('max_pages', 1))
    oldest = None
    if source.get('max_age_days'):
        today = datetime.now(ZoneInfo('Asia/Hong_Kong')).date()
        oldest = (today - timedelta(days=int(source['max_age_days']))).isoformat()
    found, first_page_count = {}, 0
    for page in range(1, max_pages + 1):
        url = source['url'] if page == 1 or not param else with_page(source['url'], param, page)
        try:
            soup = soup_of(client.get(url))
        except CrawlError as error:
            # Some sites answer a page past the last one with an error page.
            if page > 1 and found and not error.stop_source and re.search(r'HTTP (?:4|5)\d\d', str(error)):
                result.notes.append(f'第 {page} 頁沒有內容（{str(error)[:40]}），視為已到最後一頁。')
                break
            raise
        fresh = stale = 0
        if source.get('list_within'):
            soup = soup.select_one(source['list_within']) or BeautifulSoup('', 'html.parser')
        for item in items_on(soup, url, pattern):
            if item['url'] and source.get('ignore_params'):
                item['url'] = without_params(item['url'], source['ignore_params'])
            if source.get('label_whole') and item['extra']:
                # The title is printed in pieces ('項目主任' / 'I' / '(合約)'); all of the link's text is the title.
                item.update(label=re.sub(r'\s+([)）])|([(（])\s+', r'\1\2', f"{item['label']} {item['extra']}".strip()), extra='')
            if oldest and item['posted'] and item['posted'] < oldest:
                stale += 1
                continue
            if item['url']:
                post = same_post.search(item['url']) if same_post else None
                key = 'post:' + post.group(1) if post else canonical_url(item['url'])
            else:
                key = 'row:' + hashlib.sha1(f"{item['label']}\0{item['posted']}".encode()).hexdigest()[:12]
            known = found.get(key)
            if known is None:
                found[key], fresh = {**item, 'key': key, 'read': item['url'] if item['pointer'] else None}, fresh + 1
            elif item['pointer']:
                known['read'] = item['url']  # the site says the full text is on this page
            else:
                if known['pointer']:
                    known.update(url=item['url'], pointer=False)
                if len(item['label']) > len(known['label']):
                    known.update(label=item['label'], extra=item['extra'])
        result.pages += 1
        first_page_count = first_page_count or fresh
        # Lists run newest first, so a page that reaches past the age limit is the
        # last one needed. Where every page but the last is full, a short page ends it too.
        if not param or not fresh or stale or (source.get('last_page_is_short') and fresh < first_page_count):
            break
    return found


def collect_link_list(source: dict, client) -> Batch:
    result = Batch()
    found = listed_links(source, client, result)
    if not found:
        raise CrawlError('來源沒有符合規則的職位連結；未當作零職位處理。')
    from_detail = source.get('title_from') == 'detail'
    for item in found.values():
        if not item['url']:
            # Listed without a page or file of its own: the row is all there is.
            if wanted(item['label'], source):
                job = record(source, item['label'], f"{source['url']}#{item['key'][4:]}", posted_date=item['posted'])
                job['url'] = source['url']
                result.jobs.append(job)
            continue
        title = slug_title(item['url']) if from_detail else (item['label'] or slug_title(item['url']))
        if title and not wanted(title, source):
            continue
        job = record(source, title or PLACEHOLDER_TITLE, item['url'], posted_date=item['posted'], detail_complete=False)
        job['url'] = item['read'] or item['url']  # same post, but the page that carries the text
        job['title_pending'] = from_detail or not title
        if source.get('list_date') == 'posted':
            # This list prints when each post went up, after its title; that is not a closing date.
            job['posted_date'] = job.get('posted_date') or parse_date(tight_dates(item['extra']))
        else:
            apply_deadline(job, 'Closing date: ' + item['extra'])
        result.jobs.append(job)
    # Social-work titles first, so a per-run request allowance is spent on them.
    result.jobs.sort(key=lambda job: 0 if SOCIAL_WORK_LINE.search(job['title']) else 1)
    result.listing_complete = True
    attachment = re.compile(source['detail_pdf_pattern']) if source.get('detail_pdf_pattern') else None
    for job in detail_jobs(client, result.jobs):
        try:
            if urlsplit(job['url']).path.lower().endswith('.pdf'):
                text, heading = pdf_text(client.get_bytes(job['url'])), ''
            else:
                soup = soup_of(client.get(job['url']))
                text = main_text(soup, source.get('detail_body'))
                if source.get('body_between'):
                    text = between(text, source['body_between'])
                if source.get('day_first'):
                    text = day_first_dates(text)
                node = soup.select_one('h1')
                # Only the first line of the heading is the title; some sites print a date under it.
                printed = clean_text(node.get_text('\n', strip=True)).splitlines() if node else []
                heading = '' if not printed or FORM_LABEL.match(printed[0]) or BEFORE_TITLE.match(printed[0]) else printed[0]
                if printed and not job.get('posted_date'):
                    job['posted_date'] = posted_from(tight_dates(' '.join(printed)))
                if attachment:
                    # The page only carries the advertisement as a PDF attachment.
                    pdf = next((link for link in (urljoin(job['url'], a['href']) for a in soup.select('a[href]')) if attachment.search(link)), None)
                    if pdf:
                        text = clean_text(text + '\n' + pdf_text(client.get_bytes(pdf)))
            if len(text) < 40:
                raise CrawlError('詳情頁沒有可讀職位內文。')
            if job.get('title_pending'):
                job['title'] = heading or next((line for line in text.splitlines()
                                                if not FORM_LABEL.match(line) and not BEFORE_TITLE.match(line.strip())), job['title'])[:120]
            finish(job, text)
            mark_detail_success(client, job)
        except CrawlError as error:
            mark_detail_failure(client, job)
            result.complete = False
            result.errors.append(str(error))
            if error.stop_source:
                break
    for job in result.jobs:
        if job['title'] != PLACEHOLDER_TITLE:
            job.pop('title_pending', None)
        if not job.get('reference'):  # also for adverts whose text came from the cache
            job['reference'] = reference_in(job['title']) or reference_in((job.get('description') or '')[:1500])
    return result


def catalogue_posts(text: str) -> list[dict]:
    """Posts on a page that first lists every post as 'date / title /
    reference' and then repeats each title above its full advertisement.
    Returns nothing unless the page really has that shape."""
    lines = [line.lstrip(MARK).strip() for line in text.splitlines()]
    entries = []
    for at in range(len(lines) - 1):
        dated = DATED_LINE.match(lines[at])
        if not dated or DATED_LINE.match(lines[at + 1]):
            continue
        extra, cursor = [], at + 2
        while cursor < len(lines) and len(extra) < 3 and not DATED_LINE.match(lines[cursor]):
            extra.append(lines[cursor])
            cursor += 1
        entries.append({'at': at, 'title': lines[at + 1], 'dated': lines[at], 'date': dated.group('date'), 'extra': extra})
    if len(entries) < 3:
        return []
    titles = {entry['title'] for entry in entries}
    heads = [at for at in range(entries[-1]['at'] + 2, len(lines)) if lines[at] in titles]
    if len(heads) * 2 < len(entries):
        return []
    blocks = [{'title': lines[at], 'text': '\n'.join(lines[at + 1:heads[n + 1] if n + 1 < len(heads) else len(lines)]), 'used': False}
              for n, at in enumerate(heads)]
    # The last entry's trailing lines run into the first advertisement.
    entries[-1]['extra'] = [line for line in entries[-1]['extra'] if line not in titles][:2]
    posts = []
    for entry in entries:
        listed = [line for line in entry['extra'] if line not in titles]
        reference = next((found for found in map(reference_in, listed) if found), '')
        same = [block for block in blocks if block['title'] == entry['title'] and not block['used']]
        # Two posts can share a title; the reference or the date tells their advertisements apart.
        block = next((b for b in same if reference and reference in b['text']), None) \
            or next((b for b in same if entry['date'] in b['text']), None) or (same[0] if same else None)
        if block:
            block['used'] = True
        closing = re.search(r'deadline|closing|截止', entry['dated'], re.I)
        posts.append({'title': entry['title'], 'reference': reference, 'dated': entry['dated'],
                      'deadline': parse_date(entry['date']) if closing else None,
                      'body': clean_text('\n'.join([entry['dated'], *listed, block['text'] if block else '']))})
    return posts


def keep_listed_deadline(job: dict, post: dict):
    """The closing date printed beside a post in the list is the post's own;
    a date found somewhere in the advertisement text must not replace it."""
    if post.get('deadline'):
        job.update(deadline=post['deadline'], deadline_type='closing', deadline_raw=post['dated'])


def numbered_sections(text: str) -> list[dict]:
    """Posts in a bulletin that numbers them 1., 2., 3. … with the title on
    the numbered line and a reference line under it."""
    starts, expected = [], 1
    for match in SECTION_START.finditer(text):
        if int(match.group(1)) == expected:
            starts.append(match)
            expected += 1
    if len(starts) < 2:
        return []
    posts = []
    for n, match in enumerate(starts):
        lines = text[match.end():starts[n + 1].start() if n + 1 < len(starts) else len(text)].splitlines()
        head, reference = [], ''
        for index, line in enumerate(lines[:5]):
            labelled = SECTION_REFERENCE.search(line)
            if labelled:
                if index == 0:
                    head.append(line[:labelled.start()])
                found = labelled.group('ref').strip().rstrip('*').strip()
                reference = found[:-1].strip() if found.endswith((')', '）')) and found.count(')') + found.count('）') > found.count('(') + found.count('（') else found
                break
            if SECTION_LABEL.match(line.strip()) or re.match(r'職責|申請資格|入職要求|工作範圍', line.strip()):
                break
            head.append(line)
        title = ' '.join(' '.join(head).split())
        if title:
            posts.append({'title': title, 'reference': reference, 'body': clean_text('\n'.join(lines))})
    return posts


def split_posts(text: str, must: str | None = None) -> list[dict]:
    """One dict per advertised post: a dated catalogue or numbered posts with a
    reference where the document has them, otherwise the text under each
    social-work title. `must` is for a page that prints unit names and section
    labels like titles: there only a line matching it (say, one carrying the
    post's reference) starts a post."""
    titled = re.compile(must) if must else None
    listed = catalogue_posts(text)
    if listed:
        return listed
    heads = list(NUMBERED_POST.finditer(text))
    posts = []
    if len(heads) >= 3:
        for index, head in enumerate(heads):
            end = heads[index + 1].start() if index + 1 < len(heads) else len(text)
            body = clean_text(head.group('rest') + '\n' + text[head.end():end])
            posts.append({'title': clean_text(head.group('title') + ' ' + head.group('rest')).strip(' ：:'),
                          'reference': clean_text(head.group('a') or head.group('b') or head.group('c') or ''), 'body': body})
        # Several posts can share the description printed under the last one.
        for index in range(len(posts) - 2, -1, -1):
            if len(posts[index]['body']) < 15:
                posts[index]['body'] = posts[index + 1]['body']
        return posts
    lines, index = text.splitlines(), 0
    marked = any(line.startswith(MARK) for line in lines)

    def heading(line: str) -> bool:
        if titled:
            return bool(line) and len(line) <= 120 and bool(titled.search(line)) and bool(SOCIAL_WORK_LINE.search(line))
        return (bool(line) and len(line) <= 70 and bool(SOCIAL_WORK_LINE.search(line)) and not REQUIREMENT_LINE.search(line)
                and not REFERENCE_LABEL.match(line))

    def named_by_reference(at: int) -> bool:
        """'活動幹事' with '職位編號：ABC/SWA' on the next line: a social-work post whose title does not say so."""
        if marked or titled or at + 1 >= len(lines):
            return False
        title, under = lines[at].strip(), lines[at + 1].strip()
        return (bool(REFERENCE_LABEL.match(under)) and bool(SOCIAL_WORK_LINE.search(under)) and 2 <= len(title) <= 70
                and not SOCIAL_WORK_LINE.search(title) and not REQUIREMENT_LINE.search(title) and not REFERENCE_LABEL.match(title))

    def next_post(line: str) -> bool:
        if marked:
            return line.startswith(MARK)
        if titled:
            return bool(line) and len(line) <= 120 and bool(titled.search(line))
        return (heading(line) or bool(re.match(r'[(（]?\d{1,3}[)）.、]\s*\S', line))
                or bool(JOB_TITLE_LINE.match(line) and JOB_TITLE_WORD.search(line)))
    while index < len(lines):
        raw = lines[index].strip()
        line = raw.lstrip(MARK).strip()
        by_reference = named_by_reference(index)
        if marked and not raw.startswith(MARK) or not marked and not heading(line) and not by_reference:
            index += 1
            continue
        body, cursor = [], index + 1
        while cursor < len(lines) and len(body) < 40:
            following = lines[cursor].strip()
            if (body or marked) and (next_post(following) or named_by_reference(cursor)):
                break
            body.append(following)
            cursor += 1
        text_body = clean_text('\n'.join(body))
        if heading(line) or by_reference or (marked and len(line) <= 90 and QUALIFIED.search(text_body)):
            posts.append({'title': line, 'reference': reference_in(line) or (reference_in(body[0]) if by_reference and body else ''), 'body': text_body})
        index = cursor
    return posts


def posts_batch(source: dict, text: str, document_url: str) -> Batch:
    if len(text) < 200:
        raise CrawlError('文件內文過短，未能確認職位內容。')
    result, ids = Batch(pages=1), set()
    for post in split_posts(text, source.get('title_must_match')):
        if not wanted(post['title'], source):
            continue
        if post['reference']:
            job = record(source, post['title'], document_url, post['reference'])
        else:
            mark = hashlib.sha1((post['title'] + '\0' + post['body'][:80]).encode()).hexdigest()[:10]
            job = record(source, post['title'], f"{source['url']}#{mark}")
            job['url'] = document_url
        if job['id'] in ids:
            continue
        ids.add(job['id'])
        finish(job, post['body'])
        keep_listed_deadline(job, post)
        if job['deadline_type'] == 'unknown':
            apply_deadline(job, text)  # one closing date printed for the whole document
        result.jobs.append(job)
    if not result.jobs:
        result.explicit_empty = True
        # Say what was read, so a wrong file or unreadable text is visible on the status page.
        result.notes.append(f'文件已讀取（{unquote(document_url).rsplit("/", 1)[-1][:60]}，{len(text)} 字），未見需要社工資格的職位標題。'
                            f'開頭：{text[:80]!r}')
    result.listing_complete = True
    return result


def collect_bulletin(source: dict, client) -> Batch:
    url = source['url']
    page = client.get(url)
    soup = soup_of(page)
    hop = source.get('via_link_text')
    if hop:
        anchor = next((a for a in soup.select('a[href]') if hop in a.get_text(' ', strip=True)), None)
        if not anchor:
            raise CrawlError('找不到指定的職位公告連結。')
        url = urljoin(url, anchor['href'])
        page = client.get(url)
        soup = soup_of(page)
    pattern = re.compile(source['pdf_pattern'])
    # The PDF may be a link, an embedded viewer, or only named in a script.
    named = [node.get(attr) for css, attr in (('a[href]', 'href'), ('iframe[src]', 'src'), ('embed[src]', 'src'), ('object[data]', 'data'))
             for node in soup.select(css)]
    named += re.findall(r'''["']([^"'<>\s]+\.pdf)["']''', page, flags=re.I)
    links = [link for link in (urljoin(url, html.unescape(value)) for value in named if value)
             if pattern.search(link) or pattern.search(unquote(link))]
    if not links:
        raise CrawlError('找不到職位 PDF 連結；未當作零職位處理。')
    document = links[0]
    result = posts_batch(source, pdf_text(client.get_bytes(document)), document)
    result.pages = 2 + bool(hop)
    return result


def page_posts_text(source: dict, page: str) -> str:
    soup = soup_of(page)
    # Most sites print each post under a second- to fifth-level heading; a source can say otherwise.
    headings = soup.select(source.get('heading_tags') or 'h2, h3, h4, h5')
    if len(headings) >= 3 and not source.get('title_must_match'):
        # The page marks each post up as a heading; use that instead of guessing from the text.
        for node in headings:
            if not SECTION_LABEL.match(clean_text(node.get_text(' ', strip=True))):
                node.insert(0, MARK)
    return main_text(soup, source.get('detail_body'))


def collect_page_posts(source: dict, client) -> Batch:
    result = posts_batch(source, page_posts_text(source, client.get(source['url'])), source['url'])
    language = source.get('alternate_language')
    stubs = [job for job in result.jobs if STUB_BODY.search(job['description'])]
    if language and stubs:
        # Some posts are advertised in one language only; the same address
        # serves the other language to a reader who asks for it.
        try:
            session = getattr(client, 'session', None)
            if session is not None:
                session.cookies.clear()  # the first reply may have fixed the language in a cookie
            other = page_posts_text(source, client.response(source['url'], headers={'Accept-Language': language}).text)
            twins = {}
            for post in split_posts(other, source.get('title_must_match')):
                twins.setdefault(post['reference'] or post['title'], post)
            for job in stubs:
                twin = twins.get(job['reference'] or job['title'])
                if twin and not STUB_BODY.search(twin['body']):
                    listed = {'deadline': job['deadline'], 'dated': job['deadline_raw']} if job['deadline_type'] == 'closing' else twin
                    finish(job, twin['body'])
                    keep_listed_deadline(job, listed)
            result.pages += 1
        except CrawlError:
            result.notes.append('另一語言版本未能讀取；只以一種語言刊登的職位暫時只有標題。')
    return result


def collect_table_bulletins(source: dict, client) -> Batch:
    """A table of posts whose rows link to the bulletin each was advertised
    in. One bulletin covers every post of its week, so each distinct file is
    read once and split into its numbered posts."""
    result = Batch()
    rows = list(listed_links({**source, 'rows': 'table'}, client, result).values())
    if not rows:
        raise CrawlError('來源沒有符合規則的職位列；未當作零職位處理。')
    result.listing_complete = True
    documents, needed, ids = {}, set(), set()
    for row in rows:
        if row['url']:
            name = (row['posted'], unquote(row['url']).rsplit('/', 1)[-1])
            documents.setdefault(name, row)
            if wanted(row['label'], source):
                needed.add(name)  # a bulletin none of whose listed posts is wanted is not opened
    documents = {name: row for name, row in documents.items() if name in needed}
    for row in list(documents.values())[:int(source.get('max_detail_fetches', 12))]:
        try:
            text = pdf_text(client.get_bytes(row['url']))
        except CrawlError as error:
            result.complete = False
            result.errors.append(str(error))
            if error.stop_source:
                break
            continue
        result.pages += 1
        posts = numbered_sections(text) or [{'title': row['label'], 'reference': '', 'body': text}]
        for number, post in enumerate(posts, 1):
            if not wanted(post['title'], source):
                continue
            job = record(source, post['title'], row['url'] if post['reference'] else f"{row['url']}#{number}", post['reference'], posted_date=row['posted'])
            job['url'] = row['url']
            if job['id'] not in ids:
                ids.add(job['id'])
                finish(job, post['body'])
                result.jobs.append(job)
    if len(documents) > int(source.get('max_detail_fetches', 12)):
        result.complete = False
        result.errors.append('公告數量超過每輪讀取上限，部分週次未讀取。')
    for row in rows:
        # Listed without a bulletin: the row is all there is.
        if not row['url'] and wanted(row['label'], source):
            job = record(source, row['label'], f"{source['url']}#{row['key'][4:]}", posted_date=row['posted'])
            job['url'] = source['url']
            result.jobs.append(job)
    if not result.jobs and result.complete:
        result.explicit_empty = True
    return result
