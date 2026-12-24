import json
import unittest
from pathlib import Path
from unittest import mock

from monitor import welfare
from monitor.adapters import collect
from monitor.http import CrawlError
from monitor.rules import evaluate
from monitor.run import read_config

ROOT = Path(__file__).resolve().parents[1]
PREFS = {'profile': 'welfare', 'welfare': {'levels': ['degree'], 'max_required_years': 2, 'senior_titles': '中心主任|經理|隊長|senior|manager'},
         'notifications': {'exclude': []}}
PREFS['welfare']['service_areas'] = [{'id': 'elderly', 'label': '長者', 'weight': 50, 'terms': ['長者', 'elderly']}]


class Reply:
    def __init__(self, items, pages):
        self.items, self.headers = items, {'X-WP-TotalPages': str(pages)}

    def json(self):
        return self.items


class FakeClient:
    def __init__(self, pages=None, files=None, api=None):
        self.pages, self.files, self.api, self.requested = pages or {}, files or {}, api or {}, []

    def get(self, url):
        self.requested.append(url)
        if url not in self.pages:
            raise CrawlError(f'未預期的網址 {url}')
        return self.pages[url]

    def get_bytes(self, url):
        self.requested.append(url)
        return self.files[url]

    def response(self, url):
        self.requested.append(url)
        return self.api[url]


def source(**values):
    base = {'id': 'x', 'institution': '測試機構', 'group': 'x', 'url': 'https://example.org/jobs', 'allowed_hosts': ['example.org']}
    return {**base, **values}


def judged(title, body):
    return evaluate({'title': title, 'match_text': body, 'description': body}, PREFS)


class WelfareRules(unittest.TestCase):
    def test_degree_post_with_only_preferred_experience_matches(self):
        result = judged('社會工作員', '註冊社工，持認可社會工作學位或同等學歷，香港中學文憑考試中國語文科第 2 級或以上成績。具長者服務經驗者優先考慮。')
        self.assertEqual((result['level'], result['required_years'], result['matches']), ('degree', 0, True))
        self.assertIn('長者', [tag['label'] for tag in result['subjects']])

    def test_hkdse_is_not_read_as_a_social_work_diploma(self):
        self.assertEqual(judged('社工', '持認可社會工作學位及香港中學文憑考試五科第 2 級成績，註冊社工。')['level'], 'degree')

    def test_degree_or_diploma_with_years_asks_nothing_of_the_degree_holder(self):
        result = judged('社會工作員 (大埔)', '註冊社工，持社會工作學位，或持社會工作文憑/副學士並具至少 3 年相關工作經驗。')
        self.assertEqual((result['level'], result['required_years'], result['matches']), ('degree', 0, True))

    def test_required_years_of_the_degree_holder_are_respected(self):
        result = judged('社會工作員 (屯門)', '註冊社工，持社會工作學位並具至少 3 年相關工作經驗，或持社會工作文憑/副學士並具至少 5 年相關工作經驗。')
        self.assertEqual((result['level'], result['required_years'], result['matches']), ('degree', 3, False))
        self.assertEqual(judged('主任', '持有認可社會工作學位或同等學歷及必須為註冊社工並具五年助理社會工作主任或同等經驗。')['required_years'], 5)

    def test_diploma_or_above_is_not_a_degree_post(self):
        for title, body in [('社會工作員', '須為註冊社工，持認可社會工作文憑或同等學歷，如具康復服務經驗者優先考慮。'),
                            ('Social Work Assistant', 'Holder of Associate Degree/ Higher Diploma or above in Social Work.')]:
            result = judged(title, body)
            self.assertEqual((result['level'], result['matches']), ('diploma', False))

    def test_english_requirement_and_preferable_experience(self):
        self.assertEqual(judged('Social Worker', "Bachelor's degree in social work or above, plus Registered Social Worker. At least 2 years of experience, preferably in rehabilitation.")['required_years'], 2)
        self.assertEqual(judged('Social Worker I', "A University Degree in Social Work; 2 years' relevant post-qualification experience preferable.")['required_years'], 0)

    def test_senior_title_and_non_social_work_post_do_not_match(self):
        senior = judged('中心主任', '須為註冊社工，持認可社會工作文憑及具五年或以上相關工作經驗或持認可社會工作學位或同等學歷。')
        self.assertEqual((senior['level'], senior['matches']), ('degree', False))
        other = judged('程序幹事', '中五程度，協助推行活動。')
        self.assertEqual((other['role'], other['matches'], other['subjects']), ('other', False, []))

    def test_title_only_aswo_counts_as_degree_level(self):
        result = evaluate({'title': '助理社會工作主任 (ASWO)', 'match_text': '', 'description': ''}, PREFS)
        self.assertEqual((result['level'], result['required_years'], result['matches']), ('degree', None, True))


class WelfareCollectors(unittest.TestCase):
    def test_wp_jobs_reads_every_page_and_takes_the_agency_from_the_advert(self):
        api = 'https://example.org/wp-json/wp/v2/job-listings'

        def item(n, title, company):
            return {'id': n, 'date': '2026-12-22T10:00:00', 'link': f'https://example.org/job/{n}/', 'title': {'rendered': title},
                    'meta': {'_company_name': company}, 'content': {'rendered': '<p>須為註冊社工，持認可社會工作學位。</p><p>截止日期：2027年1月20日</p>'}}
        client = FakeClient(api={f'{api}?per_page=2&page=1': Reply([item(1, '社會工作員', '甲機構'), item(2, '司機', '甲機構')], 2),
                                 f'{api}?per_page=2&page=2': Reply([item(3, 'Social Worker &amp; Counsellor', '乙機構')], 2)})
        batch = collect(source(adapter='wp_jobs', api=api, per_page=2), client)
        self.assertEqual([(job['institution'], job['title']) for job in batch.jobs], [('甲機構', '社會工作員'), ('乙機構', 'Social Worker & Counsellor')])
        self.assertEqual((batch.jobs[0]['posted_date'], batch.jobs[0]['deadline'], batch.pages), ('2026-12-22', '2027-01-20', 2))
        self.assertTrue(batch.complete and batch.listing_complete)

    def test_wp_jobs_never_treats_an_empty_api_as_zero_vacancies(self):
        api = 'https://example.org/api'
        with self.assertRaises(CrawlError):
            collect(source(adapter='wp_jobs', api=api), FakeClient(api={f'{api}?per_page=10&page=1': Reply([], 0)}))

    def test_link_list_skips_other_trades_pages_through_and_reads_details(self):
        listing = ('<nav><a href="/career">職位空缺</a></nav><main>'
                   '<a href="/career/2027-01-08/c-sw4-5">社會工作員<span>黃大仙區</span></a>'
                   '<a href="/career/2027-01-08/rn-1">註冊護士</a>'
                   '<div class="card"><h3>計劃主任</h3><a href="/career/2027-01-15/po-2">More Details</a></div></main>')
        page_two = '<main><a href="/career/2027-01-08/c-sw4-5">社會工作員</a></main>'
        detail = '<header>選單</header><main><h1>社會工作員</h1><p>職位編號：C-SW4/5</p><p>註冊社工，持認可社會工作學位或以上學歷。</p><p>截止日期：2027年1月8日</p></main>'
        client = FakeClient(pages={'https://example.org/career': listing, 'https://example.org/career?page=2': page_two,
                                   'https://example.org/career/2027-01-08/c-sw4-5': detail,
                                   'https://example.org/career/2027-01-15/po-2': detail.replace('社會工作員', '計劃主任')})
        batch = collect(source(adapter='link_list', url='https://example.org/career', link_pattern=r'/career/20\d\d-\d\d-\d\d/',
                               page_param='page', max_pages=5), client)
        self.assertEqual(sorted(job['title'] for job in batch.jobs), ['社會工作員', '計劃主任'])
        self.assertNotIn('https://example.org/career/2027-01-08/rn-1', client.requested)
        job = next(job for job in batch.jobs if job['title'] == '社會工作員')
        self.assertEqual((job['reference'], job['deadline'], job['detail_complete']), ('C-SW4/5', '2027-01-08', True))
        self.assertNotIn('選單', job['description'])
        self.assertEqual(batch.pages, 2)

    def test_link_list_without_matching_links_is_an_error(self):
        with self.assertRaises(CrawlError):
            collect(source(adapter='link_list', link_pattern=r'/detail/\d+'), FakeClient(pages={'https://example.org/jobs': '<main><a href="/about">關於</a></main>'}))

    def test_bulletin_splits_numbered_posts_and_keeps_ids_stable_across_weekly_files(self):
        page = '<a href="/upload/page/21/self/職位空缺_2026-12-18.pdf">現有空缺</a>'
        text = ('鄰舍輔導會 職位空缺\n' + '機構簡介' * 40 + '\n'
                '1. 註冊護士【職位編號：RN - SHCA】(於何文田區工作)\n負責為院友提供護理服務。\n'
                '2. 助理社會工作主任【職位編號：ASWO - HE07】(於天水圍區工作)\n負責個案及小組工作。應徵者須為註冊社工，持認可社會工作學位或同等學歷，具相關經驗者優先考慮。\n'
                '3. 社會工作員【職位編號：SWA - FNEC】(於屯門區工作)\n應徵者須為註冊社工，持認可社會工作文憑或同等學歷。\n')
        config = source(adapter='bulletin', pdf_pattern=r'/upload/page/21/self/.+\.pdf')
        first = 'https://example.org/upload/page/21/self/職位空缺_2026-12-18.pdf'
        with mock.patch.object(welfare, 'pdf_text', return_value=text):
            batch = collect(config, FakeClient(pages={'https://example.org/jobs': page}, files={first: b'%PDF'}))
            later = collect(config, FakeClient(pages={'https://example.org/jobs': page.replace('12-18', '12-25')},
                                               files={first.replace('12-18', '12-25'): b'%PDF'}))
        self.assertEqual([(job['reference'], job['url']) for job in batch.jobs], [('ASWO - HE07', first), ('SWA - FNEC', first)])
        self.assertIn('天水圍', batch.jobs[0]['title'])
        self.assertEqual([job['id'] for job in batch.jobs], [job['id'] for job in later.jobs])
        self.assertEqual(evaluate(batch.jobs[0], PREFS)['matches'], True)
        self.assertEqual(evaluate(batch.jobs[1], PREFS)['level'], 'diploma')

    def test_bulletin_follows_one_named_link_and_shares_a_description_between_posts(self):
        listing = '<a href="/career/ssd/">社會服務部職位</a>'
        post = '<a href="/wp-content/uploads/2026/12/25-Dec-2026.pdf">下載</a>'
        text = ('本軍社會服務部誠聘以下合約職位：\n' + '簡介' * 100 + '\n'
                '14. 社會工作員 (大埔)          職位編號：SC/TPISSC 1421\n'
                '15. 社會工作員 (荔景)          職位編號：RSE/LKCH 1424\n'
                '註冊社工，持社會工作學位，或持社會工作文憑/副學士並具至少 3 年相關工作經驗，薪金$37,585起。\n'
                '16. 護士 (EN) (大圍)          職位編號：SC/NTIRSSC 2487\n持香港登記護士証書。\n')
        pdf = 'https://example.org/wp-content/uploads/2026/12/25-Dec-2026.pdf'
        with mock.patch.object(welfare, 'pdf_text', return_value=text):
            batch = collect(source(adapter='bulletin', via_link_text='社會服務部職位', pdf_pattern=r'/wp-content/uploads/.+\.pdf$'),
                            FakeClient(pages={'https://example.org/jobs': listing, 'https://example.org/career/ssd/': post}, files={pdf: b'%PDF'}))
        self.assertEqual([job['reference'] for job in batch.jobs], ['SC/TPISSC 1421', 'RSE/LKCH 1424'])
        self.assertTrue(all('社會工作學位' in job['description'] for job in batch.jobs))
        self.assertTrue(all(evaluate(job, PREFS)['matches'] for job in batch.jobs))

    def test_page_posts_finds_social_work_titles_on_one_long_page(self):
        body = ('<main><p>' + '本會誠聘以下職位。' * 30 + '</p>'
                '<h3>社會工作員 (學位社工) – 童心計劃</h3><p>註冊社工，持認可社會工作學位或以上學歷。</p><p>截止日期：2027年1月17日</p>'
                '<h3>活動助理</h3><p>中五程度。</p>'
                '<h3>外展社會工作員(文憑社工)</h3><p>註冊社工，持認可社會工作文憑。</p></main>')
        batch = collect(source(adapter='page_posts'), FakeClient(pages={'https://example.org/jobs': body}))
        self.assertEqual([job['title'] for job in batch.jobs], ['社會工作員 (學位社工) – 童心計劃', '外展社會工作員(文憑社工)'])
        self.assertEqual({job['url'] for job in batch.jobs}, {'https://example.org/jobs'})
        self.assertEqual(len({job['id'] for job in batch.jobs}), 2)
        self.assertEqual(batch.jobs[0]['deadline'], '2027-01-17')
        self.assertNotIn('活動助理', batch.jobs[0]['description'])

    def test_page_without_social_work_posts_is_a_confirmed_empty_result(self):
        batch = collect(source(adapter='page_posts'), FakeClient(pages={'https://example.org/jobs': '<main>' + '<p>誠聘廚師及司機。</p>' * 30 + '</main>'}))
        self.assertEqual((batch.jobs, batch.explicit_empty), ([], True))


class WelfareConfig(unittest.TestCase):
    def test_every_source_is_https_on_its_own_host_with_what_its_collector_needs(self):
        sources, prefs = read_config(ROOT)
        self.assertEqual(prefs['profile'], 'welfare')
        needs = {'wp_jobs': ['api'], 'link_list': ['link_pattern'], 'bulletin': ['pdf_pattern'], 'page_posts': []}
        for item in sources:
            with self.subTest(item['id']):
                self.assertIn(item['adapter'], needs)
                for key in needs[item['adapter']] + ['institution', 'name', 'notes']:
                    self.assertTrue(item.get(key))
                for url in [item['url'], item.get('api', item['url'])]:
                    self.assertTrue(url.startswith('https://'))
                    self.assertIn(url.split('/')[2], item['allowed_hosts'])
        json.dumps(sources, ensure_ascii=False)


if __name__ == '__main__':
    unittest.main()
