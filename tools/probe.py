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
from pathlib import Path

from monitor.adapters import collect
from monitor.http import CrawlError, PublicClient
from monitor.rules import evaluate
from monitor.run import read_config

KEEP_BYTES = 600_000


def probe(source: dict, prefs: dict, folder: Path) -> dict:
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
        summary = probe(source, prefs, out / name)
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
