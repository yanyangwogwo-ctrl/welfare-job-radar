"""Collectors for the social-welfare edition.

Welfare agencies publish vacancies in four shapes, and each gets one
config-driven collector here:

* ``wp_jobs``     a WordPress job-listing REST API (HKCSS job board)
* ``link_list``   a page of links, one advertisement per link (HTML or PDF)
* ``bulletin``    one PDF that holds every current vacancy
* ``page_posts``  one HTML page that holds every current vacancy

Nothing here guesses at an API or works round a block: every request goes
through PublicClient, which honours robots.txt, allowed hosts and pacing.
"""
from __future__ import annotations

import hashlib
import html
import io
import re
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from .adapters import Batch, apply_deadline, body_text, soup_of
from .http import CrawlError, detail_jobs, mark_detail_failure, mark_detail_success
from .model import canonical_url, clean_text, parse_date, record

# Posts that never need a social-work qualification are dropped at the list,
# so no request is spent on their advertisement.
SKIP_TITLES = (r'護士|護理員|護理助理|治療師|治療助理|司機|廚|文員|文書|秘書|照顧員|保健員|工友|職工|清潔|會計|教師|藥劑|中醫|配藥|庶務|維修|技工|保安|'
               r'船主|舍監|心理學家|導師|訓練員|服務員|事務員|助理員|活動助理|程序助理|家務|宿舍家長|幼兒工作員|福利工作員|復康工作員|'
               r'nurse|therapist|driver|cook|clerk|account|pharmac|technician|janitor|psychologist|instructor|\bIT\b')
GENERIC_LABEL = re.compile(r'^(?:(?:read|learn|view) more|more(?: details)?|view(?: details)?|details?|詳情|更多|查看|查看更多|查看詳情|了解更多|按此|'
                           r'apply(?: now| for job)?\.?|申請|立即申請|下載|download|pdf)?$', re.I)
SOCIAL_WORK_LINE = re.compile(r'社工|社會工作|social\s*worker|\bASWO\b|\bSWA\b', re.I)
REQUIREMENT_LINE = re.compile(r'[。；]|持|須|必須|負責|具備|具有|經驗|或以上|學歷|required|holder|registered under|responsib|experience', re.I)
QUALIFIED = re.compile(r'註冊社工|註冊社會工作者|registered social worker|社會工作[^，。；\n]{0,8}(?:學位|文憑)', re.I)
JOB_TITLE_LINE = re.compile(r'^[^，。；：,;:]{2,30}$')
JOB_TITLE_WORD = re.compile(r'員|主任|助理|幹事|師|經理|導師|officer|assistant|worker|manager|nurse|driver|coordinator', re.I)
REFERENCE = re.compile(r'(?:職位編號|參考編號|(?<![A-Za-z])Ref(?:erence)?\.?(?:\s*(?:No|Code))?\.?)\s*[:：]?\s*'
                       r'([A-Za-z0-9][A-Za-z0-9/()&_.\-]*(?:[ \t]?[-–][ \t]?[A-Za-z0-9/()&_.]+|[ \t]\d{2,5})?)', re.I)
NUMBERED_POST = re.compile(
    r'(?m)^[ \t]*[(（]?(\d{1,3})[)）.、][ \t]*\n?[ \t]*(?P<title>[^\n【]{2,60}?)[ \t]*'
    r'(?:【\s*職位編號\s*[:：]\s*(?P<a>[^】\n]+)】|[(（]\s*(?:職位編號|Ref\.?(?:\s*No\.?)?)\s*[:：]?\s*(?P<c>[^)）\n]+)[)）]'
    r'|職位編號\s*[:：]\s*(?P<b>[A-Za-z0-9][A-Za-z0-9/&()\-]*(?:[ \t]\d{2,5})?))(?P<rest>[^\n]*)')
PLACEHOLDER_TITLE = '（標題待讀取）'
MARK = '\u2063'  # invisible: flags a line that the page marked up as a heading


def wanted(title: str, source: dict) -> bool:
    pattern = SKIP_TITLES + ('|' + source['skip_titles_extra'] if source.get('skip_titles_extra') else '')
    return not re.search(pattern, title, re.I)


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
    return found.rstrip(')') if found.count(')') > found.count('(') else found


def with_page(url: str, param: str, page: int) -> str:
    bits = urlsplit(url)
    query = [(key, value) for key, value in parse_qsl(bits.query, keep_blank_values=True) if key != param] + [(param, str(page))]
    return urlunsplit((bits.scheme, bits.netloc, bits.path, urlencode(query), ''))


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
            lines = [line for line in clean_text(node.get_text('\n', strip=True)).splitlines() if not GENERIC_LABEL.match(line.strip())]
            if lines and 2 <= len(lines[0]) <= 120 and len(lines) <= 12:
                return lines[0]
    return ''


def finish(job: dict, text: str):
    job.update(description=text, match_text=job['title'] + '\n' + text, detail_complete=True)
    if not job.get('reference'):
        job['reference'] = reference_in(job['title']) or reference_in(text[:1500])
    if re.search(r'半職|兼職|part[\s-]*time|half[\s-]*time', job['title'], re.I):
        job['employment_type'] = 'part-time'
    apply_deadline(job, text)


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
            text = body_text(soup_of((item.get('content') or {}).get('rendered', '')))
            job = record(source, title, link, institution=clean_text(str(meta.get('_company_name') or '')) or source['institution'],
                         posted_date=parse_date(str(item.get('date') or '')[:10]))
            finish(job, text)
            result.jobs.append(job)
        result.pages += 1
        page += 1
    result.listing_complete = True
    return result


def listed_links(source: dict, client, result: Batch) -> dict:
    pattern = re.compile(source['link_pattern'])
    param, max_pages = source.get('page_param'), int(source.get('max_pages', 1))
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
        fresh = 0
        for anchor in soup.select('a[href]'):
            href = urljoin(url, anchor['href'])
            if not pattern.search(href):
                continue
            lines = clean_text(anchor.get_text('\n', strip=True)).splitlines()
            label = lines[0] if lines else ''
            if GENERIC_LABEL.match(label):
                label = row_label(anchor)
            key = canonical_url(href)
            if key not in found:
                found[key], fresh = {'url': href, 'label': label, 'extra': ' '.join(lines[1:])}, fresh + 1
            elif len(label) > len(found[key]['label']):
                found[key]['label'] = label
        result.pages += 1
        first_page_count = first_page_count or fresh
        # A short page is the last page, so the one after it is never requested.
        if not param or not fresh or fresh < first_page_count:
            break
    return found


def collect_link_list(source: dict, client) -> Batch:
    result = Batch()
    found = listed_links(source, client, result)
    if not found:
        raise CrawlError('來源沒有符合規則的職位連結；未當作零職位處理。')
    from_detail = source.get('title_from') == 'detail'
    for item in found.values():
        title = slug_title(item['url']) if from_detail else (item['label'] or slug_title(item['url']))
        if title and not wanted(title, source):
            continue
        job = record(source, title or PLACEHOLDER_TITLE, item['url'], department='', detail_complete=False)
        job['title_pending'] = from_detail or not title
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
                node = soup.select_one('h1')
                heading = clean_text(node.get_text(' ', strip=True)) if node else ''
                if attachment:
                    # The page only carries the advertisement as a PDF attachment.
                    pdf = next((link for link in (urljoin(job['url'], a['href']) for a in soup.select('a[href]')) if attachment.search(link)), None)
                    if pdf:
                        text = clean_text(text + '\n' + pdf_text(client.get_bytes(pdf)))
            if len(text) < 40:
                raise CrawlError('詳情頁沒有可讀職位內文。')
            if job.get('title_pending') and (heading or job['title'] == PLACEHOLDER_TITLE):
                job['title'] = heading or text.splitlines()[0][:120]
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
    return result


def split_posts(text: str) -> list[dict]:
    """One dict per advertised post: numbered posts with a reference where the
    document has them, otherwise the text under each social-work title."""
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
        return bool(line) and len(line) <= 70 and bool(SOCIAL_WORK_LINE.search(line)) and not REQUIREMENT_LINE.search(line)

    def next_post(line: str) -> bool:
        if marked:
            return line.startswith(MARK)
        return (heading(line) or bool(re.match(r'[(（]?\d{1,3}[)）.、]\s*\S', line))
                or bool(JOB_TITLE_LINE.match(line) and JOB_TITLE_WORD.search(line)))
    while index < len(lines):
        raw = lines[index].strip()
        line = raw.lstrip(MARK).strip()
        if marked and not raw.startswith(MARK) or not marked and not heading(line):
            index += 1
            continue
        body, cursor = [], index + 1
        while cursor < len(lines) and len(body) < 40:
            following = lines[cursor].strip()
            if (body or marked) and next_post(following):
                break
            body.append(following)
            cursor += 1
        text_body = clean_text('\n'.join(body))
        if heading(line) or (marked and len(line) <= 90 and QUALIFIED.search(text_body)):
            posts.append({'title': line, 'reference': reference_in(line), 'body': text_body})
        index = cursor
    return posts


def posts_batch(source: dict, text: str, document_url: str) -> Batch:
    if len(text) < 200:
        raise CrawlError('文件內文過短，未能確認職位內容。')
    result, ids = Batch(pages=1), set()
    for post in split_posts(text):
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


def collect_page_posts(source: dict, client) -> Batch:
    soup = soup_of(client.get(source['url']))
    headings = soup.select('h2, h3, h4, h5')
    if len(headings) >= 3:
        # The page marks each post up as a heading; use that instead of guessing from the text.
        for node in headings:
            node.insert(0, MARK)
    return posts_batch(source, main_text(soup, source.get('detail_body')), source['url'])
