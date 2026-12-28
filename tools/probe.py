"""Read chosen sources once and save what was read, without changing stored data.

For finding out how a source's pages are really built when a collector
mis-reads them. It uses the daily run's own client, so robots.txt, allowed
hosts and pacing apply exactly as they do there.

    python -m tools.probe --out probe --details 4 bgca heephong
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

from bs4 import BeautifulSoup

from monitor.adapters import collect
from monitor.http import CrawlError, PublicClient
from monitor.rules import evaluate
from monitor.run import read_config

KEEP_BYTES = 600_000


def describe(url: str, reply, show: int):
    """Print what a fetched page is made of, for sites whose saved copy cannot be downloaded."""
    body = reply.content[:KEEP_BYTES].decode(getattr(reply, 'encoding', None) or 'utf-8', 'replace')
    print(f'   > {reply.status_code} {len(reply.content)} bytes {url[:140]}')
    if reply.content[:5] == b'%PDF-':
        return
    if reply.content.lstrip(b'\xef\xbb\xbf \r\n')[:1] in (b'[', b'{'):
        # Data rather than a page: say how it is laid out and which records mention social work.
        try:
            data = json.loads(reply.content.decode('utf-8-sig'))
        except ValueError as error:
            print(f'     not valid JSON ({error}): ' + body[:show].replace('\n', ' '))
            return

        def records(node, path='$'):
            if isinstance(node, list) and node and all(isinstance(item, dict) for item in node):
                if any(not isinstance(value, (list, dict)) or (isinstance(value, list) and value and not isinstance(value[0], dict)) for value in node[0].values()) and len(node[0]) >= 5:
                    yield path, node
                for item in node[:3]:
                    yield from records(item, path + '[]')
            elif isinstance(node, dict):
                for key, value in node.items():
                    yield from records(value, f'{path}.{key}')
        for path, rows in list(records(data))[:3]:
            print(f'     {path}: {len(rows)} records; fields: ' + ', '.join(f"{key}={str(value)[:26]!r}" for key, value in rows[0].items()))
            hits = [row for row in rows if re.search(r'社會工作|社工|social work', json.dumps(row, ensure_ascii=False), re.I)]
            print(f'     records mentioning social work: {len(hits)}')
            for row in hits[:12]:
                print('       ' + ' | '.join(str(value)[:34] for value in list(row.values()) if isinstance(value, str) and 2 < len(value) < 60)[:230])
        return
    embedded = sorted(set(re.findall(r'''["'(]([^"'()\s]*(?:hrd_jv|vacanc|recruit|career|jobsearch|jobs?[_/.-]|\.json|ajax|/api/)[^"'()\s]*)["')]''', body, re.I)))
    if embedded:
        print('     addresses inside the page: ' + ' , '.join(item[:110] for item in embedded[:14]))
    soup = BeautifulSoup(body, 'html.parser')
    frames = [tag.get('src') for tag in soup.select('iframe[src], frame[src]')]
    if frames:
        print('     frames: ' + ' , '.join(str(item)[:120] for item in frames[:6]))
    scripts = {name: len(tag.string or tag.get_text() or '') for tag in soup.find_all('script')
               for name in [tag.get('id') or tag.get('type') or ''] if name and (tag.string or tag.get_text())}
    wanted = re.compile(r'job|vacanc|career|recruit|detail|join|employ|\.pdf|職位|招聘|空缺|加入|人才|誠聘|聘請', re.I)

    def links(tree):
        found = [(' '.join(a.get_text(' ', strip=True).split())[:44], a['href']) for a in tree.select('a[href]')]
        named = re.compile(r'職位|招聘|空缺|誠聘|聘請|career|vacanc|recruit|\bjobs?\b', re.I)
        hits = [(text, href) for text, href in found if wanted.search(href) or wanted.search(text)]
        hits.sort(key=lambda hit: 0 if named.search(hit[0]) else 1)  # links that say 'vacancies' before links that merely look like it
        return found, list(dict.fromkeys(f'{text} -> {href}' if text else href for text, href in hits))
    everywhere, in_menus = links(soup)
    # The page without its menus, so what is printed is the content a collector would work on.
    for tag in soup.select('script, style, noscript, header, nav, footer, aside, .menu, .breadcrumb'):
        tag.decompose()
    anchors, jobs = links(soup)
    jobs = jobs or in_menus  # a home page keeps its link to the vacancies page in a menu
    print(f"     title: {(soup.title.get_text(strip=True) if soup.title else '')[:80]} | links {len(everywhere)}, in content {len(anchors)}, job-like {len(jobs)} | data scripts: {dict(list(scripts.items())[:4])}")
    for href in jobs[:14]:
        print('     href', href[:200])
    if show <= 100:
        return  # a first look at a home page: only where its vacancies page is
    sizes = {css: len(node.get_text(' ', strip=True)) for css in ('main', 'article', '[role=main]', '#content', '.content', '#main', '.main', '.container', 'body')
             for node in [soup.select_one(css)] if node}
    heads = [f"{tag.name}:{' '.join(tag.get_text(' ', strip=True).split())[:28]}" for tag in soup.select('h1, h2, h3, h4, h5, strong, b')][:26]
    print(f'     blocks: {sizes} | headings: {heads}')
    text = re.sub(r'\s*\n\s*', ' / ', soup.get_text('\n', strip=True))
    print('     text: ' + text[:show])
    at = re.search(r'社工|社會工作|social\s*worker', text[show:], re.I)
    if at:
        print('     first social-work mention further down: …' + text[show:][max(0, at.start() - 260):at.start() + 520])


def probe(source: dict, prefs: dict, folder: Path, show: int = 0) -> dict:
    folder.mkdir(parents=True, exist_ok=True)
    client = PublicClient(source)
    client.set_previous_jobs((), None)
    fetched = []
    original = client.response

    def response(url, **options):
        reply = original(url, **options)
        kind = 'pdf' if reply.content[:5] == b'%PDF-' else 'json' if reply.content[:1] in (b'[', b'{') else 'html'
        name = f'{len(fetched):03d}-{hashlib.sha1(url.encode()).hexdigest()[:8]}.{kind}'
        (folder / name).write_bytes(reply.content[:KEEP_BYTES])
        fetched.append({'file': name, 'url': url, 'bytes': len(reply.content), 'status': reply.status_code})
        if show:
            describe(url, reply, show)
        return reply
    client.response = response
    summary = {'id': source['id'], 'fetched': fetched}
    try:
        batch = collect(source, client)
    except CrawlError as error:
        summary['error'] = str(error)
        return summary
    summary.update(pages=batch.pages, complete=batch.complete, listing_complete=batch.listing_complete,
                   errors=batch.errors, notes=batch.notes, deferred=getattr(client, 'detail_deferred', 0), jobs=[])
    for job in batch.jobs:
        verdict = evaluate(job, prefs)
        summary['jobs'].append({'title': job['title'], 'reference': job.get('reference', ''), 'url': job['url'],
                                'deadline': job.get('deadline'), 'detail_complete': job.get('detail_complete'),
                                'level': verdict.get('level'), 'required_years': verdict.get('required_years'),
                                'matches': verdict.get('matches'), 'text': (job.get('description') or '')[:600]})
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--root', default='.')
    parser.add_argument('--out', default='probe')
    parser.add_argument('--details', type=int, default=4, help='adverts to open per source')
    parser.add_argument('--pages', type=int, default=0, help='list pages to read per source (0 = as configured)')
    parser.add_argument('--show', type=int, default=0, help='print this many characters of each page read (0 = none)')
    parser.add_argument('sources', nargs='+')
    args = parser.parse_args()
    sources, prefs = read_config(Path(args.root))
    known = {source['id']: source for source in sources}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for name in args.sources:
        if name not in known:
            raise SystemExit(f'Unknown source: {name}')
        source = {**known[name], 'max_detail_fetches': max(0, args.details)}
        if args.pages:
            source['max_pages'] = args.pages
        summary = probe(source, prefs, out / name, args.show)
        (out / f'{name}.json').write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding='utf-8')
        print(name, 'error: ' + summary['error'] if 'error' in summary else f"{len(summary['jobs'])} jobs, {len(summary['fetched'])} requests")
        # What the collector made of the pages, one line a post, so a mis-read shows in the run's own log.
        for line in summary.get('errors', [])[:5] + summary.get('notes', [])[:5]:
            print('   !', line[:160])
        for job in summary.get('jobs', []):
            print('   -', ' | '.join(str(part) for part in (
                job['title'][:70], job['reference'], job['deadline'], job['level'], job['required_years'],
                'fit' if job['matches'] else '', f"{len(job['text'])} chars", job['url'][:110])))


if __name__ == '__main__':
    main()
