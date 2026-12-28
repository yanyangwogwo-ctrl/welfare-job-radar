import json
import re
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

    def response(self, url, headers=None):
        self.requested.append(url)
        if headers:
            return mock.Mock(text=self.pages[(url, headers['Accept-Language'])])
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


class FirstLiveRunRepairs(unittest.TestCase):
    """Cases the first run against the real sites got wrong."""

    def test_reference_is_not_read_out_of_ordinary_words(self):
        self.assertEqual(welfare.reference_in('Relevant experience is preferred. Apply now'), '')
        self.assertEqual(welfare.reference_in('(7) 社工 (職位編號:396)'), '396')
        self.assertEqual(welfare.reference_in('Ref. No.: AB/12-26'), 'AB/12-26')

    def test_numbered_posts_with_a_bracketed_numeric_reference(self):
        text = ('愛羣現正招聘以下職位' + '。' * 5 + '\n' + '機構簡介' * 60 + '\n'
                '(2) 社工 (職位編號:354)\n社會工作學士或以上，具5年或以上幼兒童服務經驗。\n'
                '(7) 社工 (職位編號:396)\n社會工作學士或同等學歷。具有駐校工作經驗者優先。\n'
                '(9) 活動幹事 (職位編號:401)\n中五程度。\n')
        posts = welfare.split_posts(text)
        self.assertEqual([(post['title'], post['reference']) for post in posts], [('社工', '354'), ('社工', '396'), ('活動幹事', '401')])
        self.assertIn('駐校', posts[1]['body'])

    def test_a_requirement_sentence_is_never_taken_as_a_job_title(self):
        text = '社會工作員\n社會工作學士或同等學歷。具有駐校工作或支援SEN兒童兩年經驗者。\n持社會工作學位\n'
        self.assertEqual([post['title'] for post in welfare.split_posts(text)], ['社會工作員'])

    def test_generic_link_text_gives_way_to_the_row_or_the_advert_heading(self):
        listing = ('<main><div class="job"><h3>社會工作員 (深宵外展)</h3><a href="/jobs/a/">Apply for job.</a></div>'
                   '<p><a href="/jobs/20261211-02/">Read More</a></p></main>')
        detail = '<main><h1>社會工作員 (綜合青少年服務)</h1><p>註冊社工，持認可社會工作學位。</p><p>負責個案輔導、小組及社區活動，並協助中心日常運作及服務推廣工作。</p></main>'
        client = FakeClient(pages={'https://example.org/jobs': listing, 'https://example.org/jobs/a/': detail, 'https://example.org/jobs/20261211-02/': detail})
        batch = collect(source(adapter='link_list', link_pattern=r'/jobs/.+'), client)
        self.assertEqual(sorted(job['title'] for job in batch.jobs), ['社會工作員 (深宵外展)', '社會工作員 (綜合青少年服務)'])
        self.assertFalse(any('title_pending' in job for job in batch.jobs))

    def test_title_from_detail_ignores_a_category_shown_in_the_link(self):
        listing = '<main><a href="/jobs/92493-cp-ss-服務主任社工-長者中心"><span>社會服務</span><span>服務主任</span></a></main>'
        detail = '<main><h1>服務主任(註冊社工)(長者中心)</h1><p>註冊社工，持認可社會工作學位，具三年經驗。</p><p>負責個案輔導、小組及社區活動，並協助中心日常運作及服務推廣工作。</p></main>'
        batch = collect(source(adapter='link_list', link_pattern=r'/jobs/\d+', title_from='detail'),
                        FakeClient(pages={'https://example.org/jobs': listing, 'https://example.org/jobs/92493-cp-ss-服務主任社工-長者中心': detail}))
        self.assertEqual([job['title'] for job in batch.jobs], ['服務主任(註冊社工)(長者中心)'])

    def test_an_error_page_after_the_last_page_ends_the_list_without_failing(self):
        class Paged(FakeClient):
            def get(self, url):
                if url.endswith('p=3'):
                    raise CrawlError('網站未提供可讀頁面（HTTP 500）。')
                return super().get(url)
        def page(*ids):
            return '<main>' + ''.join(f'<a href="/article/{n}">社會工作員 {n}</a>' for n in ids) + '</main>'
        detail = '<main><h1>社會工作員</h1><p>註冊社工，持認可社會工作學位或以上學歷。</p><p>負責個案輔導、小組及社區活動，並協助中心日常運作及服務推廣工作。</p></main>'
        pages = {'https://example.org/jobs': page(1, 2), 'https://example.org/jobs?p=2': page(3, 4)}
        pages.update({f'https://example.org/article/{n}': detail for n in range(1, 5)})
        client = Paged(pages=pages)
        batch = collect(source(adapter='link_list', link_pattern=r'/article/\d+', page_param='p', max_pages=9), client)
        self.assertEqual((len(batch.jobs), batch.complete, batch.listing_complete), (4, True, True))
        self.assertTrue(any('最後一頁' in note for note in batch.notes))
        short = Paged(pages={**pages, 'https://example.org/jobs?p=2': page(3)})
        collect(source(adapter='link_list', link_pattern=r'/article/\d+', page_param='p', max_pages=9), short)
        self.assertNotIn('https://example.org/jobs?p=3', short.requested)

    def test_bulletin_finds_an_embedded_or_percent_encoded_pdf_and_skips_other_files(self):
        text = '職位空缺\n' + '簡介' * 120 + '\n1. 助理社會工作主任【職位編號：ASWO - A】\n持認可社會工作學位。\n2. 司機【職位編號：D - B】\n持駕駛執照。\n3. 社會工作員【職位編號：SWA - C】\n持認可社會工作文憑。\n'
        wanted_pdf = 'https://example.org/upload/page/21/self/%E8%81%B7%E4%BD%8D%E7%A9%BA%E7%BC%BA_2026-12-18.pdf'
        page = ('<a href="/upload/page/21/self/application_form.pdf">申請表</a>'
                '<a href="/upload/page/21/self/%E8%81%B7%E4%BD%8D%E7%A9%BA%E7%BC%BA_2026-12-18.pdf">現有空缺</a>')
        with mock.patch.object(welfare, 'pdf_text', return_value=text):
            batch = collect(source(adapter='bulletin', pdf_pattern=r'/upload/page/21/self/[^/]*職位空缺[^/]*\.pdf'),
                            FakeClient(pages={'https://example.org/jobs': page}, files={wanted_pdf: b'%PDF'}))
            embedded = collect(source(adapter='bulletin', pdf_pattern=r'/hr_doc/Job_Adv/.+\.pdf'),
                               FakeClient(pages={'https://example.org/jobs': '<iframe src="/images/hr_doc/Job_Adv/20261218.pdf"></iframe>'},
                                          files={'https://example.org/images/hr_doc/Job_Adv/20261218.pdf': b'%PDF'}))
        self.assertEqual([job['url'] for job in batch.jobs], [wanted_pdf, wanted_pdf])
        self.assertEqual(len(embedded.jobs), 2)

    def test_an_empty_bulletin_says_what_it_read(self):
        with mock.patch.object(welfare, 'pdf_text', return_value='申請表格 ' * 80):
            batch = collect(source(adapter='bulletin', pdf_pattern=r'\.pdf$'),
                            FakeClient(pages={'https://example.org/jobs': '<a href="/form.pdf">表格</a>'}, files={'https://example.org/form.pdf': b'%PDF'}))
        self.assertTrue(batch.explicit_empty)
        self.assertIn('form.pdf', batch.notes[0])

    def test_intermediate_certificates_are_only_fetched_for_a_sources_own_hosts(self):
        from monitor.tls import configure_host_tls
        with self.assertRaises(ValueError):
            configure_host_tls(mock.Mock(), {'allowed_hosts': ['example.org'], 'fetch_intermediate_hosts': ['other.example']})


CATALOGUE = """<main><ul>
<li><a href="javascript:">
<div><span>截止申請日期</span> <span>2027-01-22</span></div>
<strong>軌跡發展主任 - 兒童之家</strong>
<p>申請職位編號 : 01-SGH-BGCA-TDC(FT/TSW)-261224</p>
<p><em>#兒童之家</em></p></a></li>
<li><a href="javascript:">
<div><span>截止申請日期</span> <span>2027-01-22</span></div>
<strong>School Social Worker - Stationing Secondary School</strong>
<p>Ref: 09_SSW-BGCA-SWK3A-261224</p>
<p><em>#Stationing Secondary School</em></p></a></li>
<li><a href="javascript:">
<div><span>截止申請日期</span> <span>2027-01-17</span></div>
<strong>社會工作員 (學位社工) – 童心計劃</strong>
<p>申請職位編號 : 16-PRO-BGCA-SWK3A-261218</p>
<p><em>#童心計劃</em></p></a></li>
<li><a href="javascript:">
<div><span>截止申請日期</span> <span>2026-12-26</span></div>
<strong>School Social Worker - Stationing Secondary School</strong>
<p>Ref: 09_SSW-BGCA-SWK3A-261127</p>
<p><em>#Stationing Secondary School</em></p></a></li>
</ul>
<div>
<strong>軌跡發展主任 - 兒童之家</strong>
<p>火炭/天水圍</p>
<strong>職責內容</strong>
<p>與兒童建立關係，制定個人發展計劃</p>
<strong>要求</strong>
<p>註冊社工，持社會工作學士學位或以上學歷</p>
<p>及編號 : 01-SGH-BGCA-TDC(FT/TSW)-261224 。</p></div>
<div>
<strong>School Social Worker - Stationing Secondary School</strong>
<p>-</p>
<strong>職責內容</strong>
<p>%s</p>
<strong>申請方法</strong>
<p>於 2027-01-22 或以前郵寄</p></div>
<div>
<strong>社會工作員 (學位社工) – 童心計劃</strong>
<p>元朗</p>
<strong>職責內容</strong>
<p>協助社工提供有關兒童及青少年的行為輔導及推行各項活動</p>
<strong>要求</strong>
<p>持認可社會工作學位或以上程度之註冊社工</p></div>
<div>
<strong>School Social Worker - Stationing Secondary School</strong>
<p>-</p>
<strong>職責內容</strong>
<p>%s</p>
<strong>申請方法</strong>
<p>於 2026-12-26 或以前郵寄</p></div>
</main>"""
ENGLISH_ADVERT = ('Provide school social work service. Degree in Social Work and Registered Social Worker.</p>\n'
                  '<p>Information of unsuccessful applicants will be destroyed within 1 month after the application deadline.</p>\n'
                  '<p>With effect from December 1, 2011 new appointees are required to pass a record check.')

WEEKLY = """http://www.example.org
本會現誠聘以下職位：
1.註冊護士 - Health
Programme for Adults
(編號：RN-JC(KFW)/04/12/26/M)
職責範圍：
–支援單位日常服務運作
申請資格：
–持護理學學士或以上學歷
2.社會工作員
(編號：SW(JCPC-3)/04/12/26/M) *
職責範圍：
–個案管理、家長工作
申請資格：
–認可社會工作文憑或以上學歷，必須為註冊社工
3.計劃主任 (編號：PO(HQ)/04/12/26/M) *
職責範圍：
–推行社區計劃
申請資格：
–持認可社會工作學位，必須為註冊社工
"""


class SecondLiveRunRepairs(unittest.TestCase):
    """Cases found by reading the real pages after the second run."""

    def test_a_dated_catalogue_pairs_each_listed_post_with_its_own_advertisement(self):
        page = CATALOGUE % ('請參閱英文版本', '請參閱英文版本')
        english = CATALOGUE.replace('截止申請日期', 'Deadline') % (ENGLISH_ADVERT, ENGLISH_ADVERT)  # the English page labels the date differently
        client = FakeClient(pages={'https://example.org/jobs': page, ('https://example.org/jobs', 'en'): english})
        batch = collect(source(adapter='page_posts', alternate_language='en'), client)
        jobs = {job['reference']: job for job in batch.jobs}
        self.assertEqual(sorted(jobs), ['01-SGH-BGCA-TDC(FT/TSW)-261224', '09_SSW-BGCA-SWK3A-261127', '09_SSW-BGCA-SWK3A-261224', '16-PRO-BGCA-SWK3A-261218'])
        first = jobs['01-SGH-BGCA-TDC(FT/TSW)-261224']
        self.assertEqual((first['title'], first['deadline']), ('軌跡發展主任 - 兒童之家', '2027-01-22'))
        self.assertIn('社會工作學士學位', first['description'])
        self.assertNotIn('童心計劃', first['description'])
        # Two posts share a title: each keeps its own deadline, and the text only printed in English is filled in.
        self.assertEqual(jobs['09_SSW-BGCA-SWK3A-261127']['deadline'], '2026-12-26')
        self.assertIn('Degree in Social Work', jobs['09_SSW-BGCA-SWK3A-261224']['description'])
        # A date inside the English text must not replace the closing date listed beside the post.
        self.assertEqual((jobs['09_SSW-BGCA-SWK3A-261224']['deadline'], jobs['09_SSW-BGCA-SWK3A-261127']['deadline']), ('2027-01-22', '2026-12-26'))
        self.assertEqual(evaluate(jobs['16-PRO-BGCA-SWK3A-261218'], PREFS)['level'], 'degree')

    def test_a_page_without_that_shape_is_not_read_as_a_catalogue(self):
        self.assertEqual(welfare.catalogue_posts('截止日期 2027-01-22\n社會工作員\n持認可社會工作學位\n2027-01-23\n活動幹事\n中五程度\n'), [])

    def test_section_headings_inside_an_advert_are_not_posts(self):
        page = ('<main><h3>職位空缺</h3>'
                '<h4>Assistant Director (Service Operations)</h4><h4>Key Responsibilities:</h4><ul><li>Lead designated service clusters.</li></ul>'
                '<h4>Requirements:</h4><ul><li>A Master\'s degree in Social Work, and a Registered Social Worker in Hong Kong;</li></ul>'
                '<h4>助理社會工作主任 (ASWO)</h4><ul><li>註冊社工，持認可社會工作學士學位。</li></ul>'
                '<h4>登記護士</h4><ul><li>持登記護士證書。</li></ul>' + '<p>本會為市民提供精神健康服務。</p>' * 12 + '</main>')
        batch = collect(source(adapter='page_posts'), FakeClient(pages={'https://example.org/jobs': page}))
        self.assertEqual([job['title'] for job in batch.jobs], ['Assistant Director (Service Operations)', '助理社會工作主任 (ASWO)'])
        self.assertIn('Registered Social Worker', batch.jobs[0]['description'])

    def test_a_post_linked_twice_is_one_record_read_from_the_page_that_has_the_text(self):
        listing = ('<main><div><a href="/vacancy/detail/253650">高級社會工作員 〈旺角〉</a><p><a href="/vacancy/detail/253650"></a>'
                   '<a href="/eng/vacancy/detail/253650">詳情請參閱英文版本</a></p></div>'
                   '<a href="/vacancy/detail/253528">社會工作員〈火炭〉\n須為註冊社會工作者</a></main>')
        english = '<main><h1>Society</h1><p>Senior Social Worker II. Degree in Social Work, Registered Social Worker, with 5 years of experience.</p></main>'
        chinese = '<main><h1>協會</h1><p>社會工作員：須為註冊社會工作者及持有認可社會工作文憑，具幼兒及家長工作經驗者優先。</p></main>'
        client = FakeClient(pages={'https://example.org/jobs': listing, 'https://example.org/eng/vacancy/detail/253650': english,
                                   'https://example.org/vacancy/detail/253528': chinese})
        batch = collect(source(adapter='link_list', link_pattern=r'/vacancy/detail/\d+', same_post=r'/vacancy/detail/(\d+)'), client)
        self.assertEqual([(job['title'], job['url']) for job in batch.jobs],
                         [('高級社會工作員 〈旺角〉', 'https://example.org/eng/vacancy/detail/253650'), ('社會工作員〈火炭〉', 'https://example.org/vacancy/detail/253528')])
        self.assertEqual((batch.complete, batch.errors), (True, []))
        self.assertNotIn('https://example.org/vacancy/detail/253650', client.requested)

    def test_weekly_bulletins_are_read_once_each_and_split_by_number(self):
        def row(title, day, link):
            cell = f'<a href="{link}">詳情</a>' if link else '-'
            return f'<tr><td>{title}</td><td>{day}</td><td>{cell}</td></tr>'
        today = welfare.datetime.now(welfare.ZoneInfo('Asia/Hong_Kong')).date()
        recent = (today - welfare.timedelta(days=5)).strftime('%Y年%m月%d日')
        old = (today - welfare.timedelta(days=200)).strftime('%Y年%m月%d日')
        table = ('<table><tr><th>職位名稱</th><th>刊登日期</th><th>詳情</th></tr>'
                 + row('註冊護士', recent, '/uploads/cms/job/1/pdf_tc/Web Posting.pdf') + row('社會工作員', recent, '/uploads/cms/job/2/pdf_tc/Web Posting.pdf')
                 + row('計劃主任', recent, '/uploads/cms/job/3/pdf_tc/Web Posting.pdf') + row('社會工作員', recent, '') + row('社會工作員', old, '/uploads/cms/job/0/pdf_tc/Old.pdf')
                 + '</table>')
        first = 'https://example.org/uploads/cms/job/1/pdf_tc/Web Posting.pdf'
        client = FakeClient(pages={'https://example.org/jobs': table}, files={first: b'%PDF'})
        with mock.patch.object(welfare, 'pdf_text', return_value=WEEKLY):
            batch = collect(source(adapter='table_bulletins', link_pattern=r'/uploads/cms/job/\d+/.+\.pdf', page_param='page', max_pages=9, max_age_days=60), client)
        self.assertEqual(client.requested, ['https://example.org/jobs', first])  # one list page, one bulletin, nothing past the age limit
        self.assertEqual([(job['title'], job['reference']) for job in batch.jobs],
                         [('社會工作員', 'SW(JCPC-3)/04/12/26/M'), ('計劃主任', 'PO(HQ)/04/12/26/M'), ('社會工作員', '')])
        verdicts = [evaluate(job, PREFS) for job in batch.jobs]
        self.assertEqual([(v['level'], v['matches']) for v in verdicts], [('diploma', False), ('degree', True), ('unknown', False)])
        self.assertNotIn('護理學', batch.jobs[0]['description'])  # each post keeps only its own section
        self.assertEqual(batch.jobs[2]['url'], 'https://example.org/jobs')

    def test_references_come_from_labels_not_from_ordinary_words(self):
        cases = {'Reference No.:\n(職位編號) MAI/KCC/08-24 Region:': 'MAI/KCC/08-24', 'Please refer to Chinese version': '',
                 'with reference to the above': '', 'Ref code : 09_SSW-BGCA-TL-261218': '09_SSW-BGCA-TL-261218',
                 'Job Reference: 14_CAO-BGCA-ITD-ITSE-261127': '14_CAO-BGCA-ITD-ITSE-261127', 'Ref No. (please quote)': '',
                 '申請職位編號 : 01-SGH-BGCA-TDC(FT/TSW)-261224': '01-SGH-BGCA-TDC(FT/TSW)-261224'}
        for text, expected in cases.items():
            with self.subTest(text):
                self.assertEqual(welfare.reference_in(text), expected)

    def test_degree_wording_seen_on_the_real_sites(self):
        self.assertEqual(judged('社工', '社工學士學歷或以上；具精神復康工作經驗者優先。')['level'], 'degree')
        self.assertTrue(judged('社工', '社工學士學歷或以上。具三年或以上精神健康工作經驗者優先。')['matches'])
        self.assertEqual(judged('社會工作員', '註冊社工，持認可社會工作文憑/副學士學位或同等學歷。')['level'], 'diploma')

    def test_a_source_marked_for_manual_checking_sends_no_request(self):
        sources, _ = read_config(ROOT)
        manual = next(item for item in sources if item.get('capability') == 'manual')
        client = FakeClient()
        batch = collect(manual, client)
        self.assertEqual((client.requested, batch.capability, batch.listing_complete), ([], 'manual', False))

    def test_a_list_that_shrank_because_closing_dates_passed_is_not_a_suspicious_drop(self):
        # 27 Dec 2026: forty of one organisation's forty-five posts closed on 26 Dec and left its list overnight.
        # The guard read that as a broken page, and would have gone on doing so every day.
        from monitor.model import record
        from monitor.adapters import Batch
        from monitor.store import fresh_store, reconcile
        _, prefs = read_config(ROOT)
        place = source(notes='x', name='x', enabled=True)

        def batch(numbers, closing):
            jobs = []
            for n in numbers:
                job = record(place, f'社會工作員 {n}', f'https://example.org/jobs/{n}', description='持認可社會工作學位')
                if n >= 5:
                    job.update(deadline=closing, deadline_type='closing')
                jobs.append(job)
            return Batch(jobs=jobs)
        for closing, alarm in (('2026-12-26', False), ('2027-01-31', True)):
            with self.subTest(closing):
                state = fresh_store()
                reconcile(state, place, batch(range(45), closing), '2026-12-26T01:00:00+00:00', prefs)
                reconcile(state, place, batch(range(5), closing), '2026-12-26T17:00:00+00:00', prefs)  # already 27 Dec in Hong Kong
                health = state['sources']['x']
                self.assertEqual('職位數量大幅減少，暫不判定舊職位消失。' in health['errors'], alarm)
                self.assertEqual(health['last_listing_count'], 45 if alarm else 5)
                gone = [job['status'] for job in state['jobs'].values() if job.get('deadline')]
                self.assertEqual(set(gone), {'open'} if alarm else {'closed'})

    def test_a_deliberate_change_of_scope_starts_a_new_baseline(self):
        from monitor.model import record
        from monitor.adapters import Batch
        from monitor.store import fresh_store, reconcile
        _, prefs = read_config(ROOT)
        place, now = source(notes='x', name='x', enabled=True), '2026-12-24T10:00:00+00:00'
        def batch(count):
            return Batch(jobs=[record(place, f'社會工作員 {n}', f'https://example.org/jobs/{n}', description='持認可社會工作學位') for n in range(count)])
        state = fresh_store()
        reconcile(state, place, batch(40), now, prefs)
        reconcile(state, place, batch(6), now, prefs)
        self.assertIn('職位數量大幅減少，暫不判定舊職位消失。', state['sources']['x']['errors'])
        reconcile(state, {**place, 'scope': 2}, batch(6), now, prefs)
        self.assertEqual((state['sources']['x']['errors'], state['sources']['x']['last_listing_count']), ([], 6))
        reconcile(state, {**place, 'scope': 2}, batch(1), now, prefs)  # the guard is back for the new baseline
        self.assertIn('職位數量大幅減少，暫不判定舊職位消失。', state['sources']['x']['errors'])


class ThirdLiveRunRepairs(unittest.TestCase):
    def test_the_title_filter_never_drops_a_title_that_names_social_work(self):
        self.assertTrue(welfare.wanted('社會工作員/福利工作員', {}))
        self.assertFalse(welfare.wanted('福利工作員', {}))
        self.assertFalse(welfare.wanted('社會服務部職位', {'skip_titles_extra': '社會服務部職位'}))

    def test_title_and_dates_come_from_the_advert_heading_not_from_a_form_label(self):
        listing = '<main><div><p>Your name</p><a href="/ads/20261211-02/">Read More</a></div><div><a href="/ads/個案經理-喜晴計劃/">Apply for job.</a></div></main>'
        first = ('<main><h1>社會工作員 (綜合青少年服務) (職位編號 : HNIT/RSW)<br>刊登日期：2026 年 12 月 11 日</h1>'
                 '<p>入職要求：註冊社工，持有認可之社會工作學位或以上學歷；具相關工作經驗優先。</p><p>截止日期：2026 年 12 月 25 日</p></main>')
        second = '<main><h1>Your name</h1><p>個案經理－喜晴計劃</p><p>屬助理社會工作主任職級，需為註冊社工，持社會工作學位或以上學歷</p></main>'
        client = FakeClient(pages={'https://example.org/jobs': listing, 'https://example.org/ads/20261211-02/': first,
                                   'https://example.org/ads/個案經理-喜晴計劃/': second})
        batch = collect(source(adapter='link_list', link_pattern=r'/ads/.+', title_from='detail'), client)
        jobs = {job['url'].rsplit('/', 2)[-2]: job for job in batch.jobs}
        one = jobs['20261211-02']
        self.assertEqual((one['title'], one['reference'], one['posted_date'], one['deadline']),
                         ('社會工作員 (綜合青少年服務) (職位編號 : HNIT/RSW)', 'HNIT/RSW', '2026-12-11', '2026-12-25'))
        self.assertEqual(jobs['個案經理-喜晴計劃']['title'], '個案經理－喜晴計劃')

    def test_numbered_bulletin_variants_seen_in_real_files(self):
        text = ('現誠聘以下職位：\n1.Services Manager 1 (Ref.: SM1(JTSE)/27/11/26/M)\nRequirements:\n–Degree in Social Work\n'
                '2.社會工作員\n2a. (編號︰ SW(JCPC-4)/06/11/26/M) *\n2b. (編號︰ SW(HCCH)/06/11/26/M) *\n職責範圍：\n–個案管理\n')
        self.assertEqual([(post['title'], post['reference']) for post in welfare.numbered_sections(text)],
                         [('Services Manager 1', 'SM1(JTSE)/27/11/26/M'), ('社會工作員', 'SW(JCPC-4)/06/11/26/M')])
        self.assertEqual(welfare.reference_in('社工 (編號：CRSI/ICRC/ASWO)'), 'CRSI/ICRC/ASWO')
        self.assertEqual(welfare.reference_in('慈善團體免稅檔案編號: 91/465'), '')

    def test_a_bulletin_whose_listed_posts_are_all_unwanted_is_not_opened(self):
        today = welfare.datetime.now(welfare.ZoneInfo('Asia/Hong_Kong')).date().strftime('%Y年%m月%d日')
        table = (f'<table><tr><td>訓練導師</td><td>{today}</td><td><a href="/uploads/cms/job/1/pdf_tc/TI.pdf">詳情</a></td></tr>'
                 f'<tr><td>社會工作員</td><td>{today}</td><td><a href="/uploads/cms/job/2/pdf_tc/Web Posting.pdf">詳情</a></td></tr></table>')
        wanted_file = 'https://example.org/uploads/cms/job/2/pdf_tc/Web Posting.pdf'
        client = FakeClient(pages={'https://example.org/jobs': table}, files={wanted_file: b'%PDF'})
        with mock.patch.object(welfare, 'pdf_text', return_value=WEEKLY):
            collect(source(adapter='table_bulletins', link_pattern=r'/uploads/cms/job/\d+/.+\.pdf'), client)
        self.assertEqual(client.requested, ['https://example.org/jobs', wanted_file])


class MoreSources(unittest.TestCase):
    """Repairs made when adding organisations on 24 Dec 2026."""

    def test_a_link_that_carries_todays_timestamp_is_the_same_post_tomorrow(self):
        # Lok Sin Tong's list adds &t=<today> to every link; the post is the id, not the day it was listed.
        def read(stamp):
            link = f'https://example.org/jobs/job?id=256&t={stamp}'
            listing = f'<html><body><a href="{link}">社會工作員 (長者中心)</a></body></html>'
            detail = '<html><body><h1>社會工作員 (長者中心)</h1><p>註冊社工，持認可社會工作學位。負責個案及小組工作，須輪班工作。</p></body></html>'
            client = FakeClient(pages={'https://example.org/jobs': listing, 'https://example.org/jobs/job?id=256': detail})
            return collect(source(adapter='link_list', link_pattern=r'/jobs/job\?id=\d+', ignore_params=['t']), client).jobs
        today, tomorrow = read(1798214400), read(1798300800)
        self.assertEqual(len(today), 1)
        self.assertEqual(today[0]['id'], tomorrow[0]['id'])
        self.assertEqual(today[0]['url'], 'https://example.org/jobs/job?id=256')
        self.assertIn('註冊社工', today[0]['description'])


    DETAIL = '<html><body><h1>機構</h1><p>註冊社工，持認可社會工作學位。負責個案及小組工作，須輪班工作，歡迎應徵。</p></body></html>'

    def listed(self, listing, **options):
        links = re.findall(r'href="(https://example\.org/[^"#]+)"', listing)
        client = FakeClient(pages={'https://example.org/jobs': listing, **{link: self.DETAIL for link in links}})
        return collect(source(adapter='link_list', link_pattern=r'/post/\d+', **options), client).jobs

    def test_a_date_or_a_language_badge_above_the_title_is_not_the_title(self):
        # Seen in the probe: every Lok Sin Tong post was titled '2026年11月20日', and two ISS posts 'EN'.
        jobs = self.listed('<ul><li><a href="https://example.org/post/1"><span>2026年11月20日</span><br><b>社會工作員 (長者中心)</b></a></li>'
                           '<li><a href="https://example.org/post/2"><i>EN</i><br><b>Contract Social Worker, Tin Shui Wai</b></a></li></ul>')
        self.assertEqual([job['title'] for job in jobs], ['社會工作員 (長者中心)', 'Contract Social Worker, Tin Shui Wai'])
        self.assertEqual(jobs[0]['posted_date'], '2026-11-20')

    def test_a_link_that_only_says_more_details_takes_the_title_from_its_row(self):
        jobs = self.listed('<table><tr><td>助理社會工作主任</td><td><a href="https://example.org/post/3">更多詳情</a></td></tr></table>')
        self.assertEqual([job['title'] for job in jobs], ['助理社會工作主任'])

    def test_a_row_whose_link_is_only_a_badge_or_a_date_is_titled_from_the_rest_of_the_row(self):
        # Second probe: the first fix was not enough, because the title sits beside the link, not inside it.
        jobs = self.listed('<table><tr><td>2026年11月20日</td><td>中心主任 (長者日間護理中心)</td><td><a href="https://example.org/post/5">詳情</a></td></tr>'
                           '<tr><td><a href="https://example.org/post/6">EN</a></td><td>Contract Social Worker, Tin Shui Wai</td></tr></table>')
        self.assertEqual([job['title'] for job in jobs], ['Contract Social Worker, Tin Shui Wai', '中心主任 (長者日間護理中心)'])

    def test_a_title_read_from_the_advert_page_skips_a_language_badge_printed_first(self):
        listing = '<ul><li><a href="https://example.org/post/7"><img alt=""></a></li></ul>'
        detail = '<html><body><main><p>EN</p><p>繁 简</p><p>Contract Social Worker, Tin Shui Wai</p><p>Registered Social Worker with a degree in social work. Casework and group work.</p></main></body></html>'
        client = FakeClient(pages={'https://example.org/jobs': listing, 'https://example.org/post/7': detail})
        jobs = collect(source(adapter='link_list', link_pattern=r'/post/\d+'), client).jobs
        self.assertEqual([job['title'] for job in jobs], ['Contract Social Worker, Tin Shui Wai'])

    def test_menus_and_footer_printed_with_the_advert_do_not_count_as_the_advert(self):
        # Christian Service: every post was marked 'school social work' because the footer lists that service.
        listing = '<ul><li><a href="https://example.org/post/8">社會工作員</a></li></ul>'
        detail = ('<html><body><div>首頁 加入我們</div><div>主内容開始</div><div>社會工作員<br>服務單位：家居照顧及支援服務隊<br>刊登日期：<br>17/12/2026<br>截止日期：<br>31/12/2026<br>'
                  '須為註冊社會工作員，持認可社工學士學位。無須工作經驗。</div><div>返回</div>'
                  '<div>網頁地圖<br>兒童住宿照顧服務<br>學校社會工作服務</div></body></html>')
        client = FakeClient(pages={'https://example.org/jobs': listing, 'https://example.org/post/8': detail})
        job = collect(source(adapter='link_list', link_pattern=r'/post/\d+', body_between=['主内容開始', '網頁地圖'], day_first=True), client).jobs[0]
        self.assertIn('家居照顧', job['description'])
        self.assertNotIn('學校社會工作服務', job['description'])
        self.assertEqual((job['deadline'], job['deadline_type']), ('2026-12-31', 'closing'))  # written 31/12/2026, under its label
        self.assertEqual(job['posted_date'], '2026-12-17')  # the advert's own posting date, printed in its text
        _, prefs = read_config(ROOT)
        self.assertFalse([tag for tag in evaluate(job, prefs)['subjects'] if tag['id'].startswith('less-')])

    def test_day_first_dates_are_rewritten_only_where_they_can_be_dates(self):
        from monitor.welfare import day_first_dates
        self.assertEqual(day_first_dates('刊登日期：17/12/2026 截止日期：5/1/2027'), '刊登日期：2026-12-17 截止日期：2027-01-05')
        self.assertEqual(day_first_dates('編號 12/15/2026 同 2026/12/31 不變'), '編號 12/15/2026 同 2026/12/31 不變')

    def test_only_the_vacancy_table_is_read_where_news_is_linked_the_same_way(self):
        # Richmond Fellowship links a table-tennis tournament with the same kind of address as its posts.
        page = ('<div class="news"><a href="https://example.org/post/9">慈善盃乒乓球公開賽</a></div>'
                '<table class="vacancies"><tr><td><a href="https://example.org/post/4">註冊社工 柴灣區</a></td></tr></table>')
        self.assertEqual([job['title'] for job in self.listed(page, list_within='table.vacancies')], ['註冊社工 柴灣區'])
        self.assertEqual(len(self.listed(page)), 2)

    def test_the_board_leaves_out_organisations_read_from_their_own_pages(self):
        api = 'https://example.org/wp-json/wp/v2/job-listings'

        def item(n, company):
            return {'id': n, 'date': '2026-12-22T10:00:00', 'link': f'https://example.org/job/{n}/', 'title': {'rendered': '社會工作員'},
                    'meta': {'_company_name': company}, 'content': {'rendered': '<p>須為註冊社工，持認可社會工作學位。</p>'}}
        client = FakeClient(api={f'{api}?per_page=10&page=1': Reply([item(1, '保良局'), item(2, '香港復康會')], 1)})
        batch = collect(source(adapter='wp_jobs', api=api, skip_institutions='^(?:保良局|利民會)$'), client)
        self.assertEqual([job['institution'] for job in batch.jobs], ['香港復康會'])

    def test_a_reference_line_is_not_a_title_and_can_show_that_a_post_is_social_work(self):
        # St Christopher's Home: one post came out titled '職位編號： NSCCP/SWA'.
        body = ('<main><p>' + '本院誠聘以下職位，歡迎有志服務兒童及家庭嘅人士申請。' * 8 + '</p><p>活動幹事*</p><p>職位編號： NSCCP/SWA</p><p>持認可社會工作文憑，須為註冊社工，負責推行兒童及家長活動。</p>'
                '<p>家庭支援社工*</p><p>職位編號： CCARE/FSSW</p><p>持認可社會工作學位，須為註冊社工，負責家庭個案工作。</p>'
                '<p>文員</p><p>職位編號： HO/CLK</p><p>中五程度，負責一般文書工作。</p></main>')
        batch = collect(source(adapter='page_posts'), FakeClient(pages={'https://example.org/jobs': body}))
        self.assertEqual([(job['title'], job['reference']) for job in batch.jobs], [('活動幹事*', 'NSCCP/SWA'), ('家庭支援社工*', 'CCARE/FSSW')])
        self.assertIn('社會工作文憑', batch.jobs[0]['description'])
        self.assertNotIn('家庭個案', batch.jobs[0]['description'])


class FourthBatchOfSources(unittest.TestCase):
    """25 Dec 2026: pages that print unit names like titles, titles in pieces, and dates to apply by."""

    def test_only_lines_carrying_a_reference_start_a_post_where_the_source_says_so(self):
        from monitor.welfare import split_posts
        text = ('職位空缺\n經理 (Manager) 【職位編號：SDECC-M-12/2026-CT】\n南區長者地區中心\n職責：\n負責督導長者地區中心服務\n要求：\n必須為註冊社工\n'
                '社會工作員 I (Social Worker I) 【職位編號：SDECC-SWI-12/2026-CT】\n南區長者地區中心\n職責：\n負責個案及小組工作\n要求及待遇：\n持認可社會工作學位，須為註冊社工\n'
                '兼職文員 (Part Time Clerk)【職位編號：CHPC-PTCLK-12/2026-CT】\n珍維社區健康促進中心\n'
                '學前單位社工服務\n三級社會工作員(編號 ：SP/SWKIII )\n持認可社會工作學位之註冊社工\n對社會工作抱有熱誠和使命感\n')
        posts = split_posts(text, '編號')
        self.assertEqual([post['title'] for post in posts], ['社會工作員 I (Social Worker I) 【職位編號：SDECC-SWI-12/2026-CT】', '三級社會工作員(編號 ：SP/SWKIII )'])
        self.assertIn('持認可社會工作學位，須為註冊社工', posts[0]['body'])
        self.assertNotIn('兼職文員', posts[0]['body'])
        # Without it, the unit name that mentions social work would have been taken as a post.
        self.assertIn('學前單位社工服務', [post['title'] for post in split_posts(text)])

    def test_a_title_printed_in_pieces_inside_its_link_is_put_together(self):
        page = '<a href="https://example.org/files/ADV_1.pdf"><span>項目主任</span><br><span>I</span><br><span>(</span><span>合約</span><span>)</span></a>'
        from monitor.adapters import Batch
        from monitor.welfare import listed_links
        batch = Batch()
        found = listed_links(source(link_pattern=r'/files/.+\.pdf$', label_whole=True), FakeClient(pages={'https://example.org/jobs': page}), batch)
        self.assertEqual([item['label'] for item in found.values()], ['項目主任 I (合約)'])

    def test_a_date_after_the_title_in_a_list_can_be_the_posting_date(self):
        # The Single Parents Association prints the day a post went up, and a view count, inside each link.
        page = '<ul><li><a href="https://example.org/post/7"><span>服務幹事（家庭服務）社工</span><br><span>2026-12-16</span><br><span>239 人瀏覽</span></a></li></ul>'
        detail = '<main><h1>服務幹事（家庭服務）社工</h1><p>持認可社會工作學位，須為註冊社工，負責家庭服務個案及小組工作，需要輪班。</p></main>'

        def read(**options):
            client = FakeClient(pages={'https://example.org/jobs': page, 'https://example.org/post/7': detail})
            return collect(source(adapter='link_list', link_pattern=r'/post/\d+', **options), client).jobs[0]
        job = read(list_date='posted')
        self.assertEqual((job['posted_date'], job.get('deadline')), ('2026-12-16', None))
        # Without the setting, a date after the title is taken as the closing date, as other lists print it.
        self.assertEqual(read().get('deadline'), '2026-12-16')

    def test_posts_printed_under_top_level_headings_are_split_where_the_source_says_so(self):
        # The Women Development Association prints every post under an <h1>.
        page = ('<main><h1>招聘</h1><h1>行政文員</h1><p>負責一般文書工作，須具三年經驗，並熟悉電腦操作及中英文輸入法，能獨立處理日常辦公室事務；協助中心接待、物資管理、會議安排同資料整理，並支援各項活動嘅報名同收費工作。</p>'
                '<h1>註冊社工</h1><p>主要職責</p><p>為兒童、青少年及其家庭提供個案管理、家訪、轉介及跟進服務</p><p>入職要求</p><p>持認可社會工作學位之註冊社工</p>'
                '<h1>助理社會服務主任 (軌跡發展主任)</h1><p>入職要求</p><p>持認可社會工作文憑或以上學歷之註冊社工；具家庭支援服務經驗者優先考慮，須輪班工作。</p></main>')
        def read(**options):
            return collect(source(adapter='page_posts', **options), FakeClient(pages={'https://example.org/jobs': page})).jobs
        jobs = read(heading_tags='h1')
        self.assertEqual([job['title'] for job in jobs], ['註冊社工', '助理社會服務主任 (軌跡發展主任)'])
        self.assertIn('持認可社會工作學位之註冊社工', jobs[0]['description'])
        self.assertNotIn('助理社會服務主任', jobs[0]['description'])

    def test_an_assistant_social_service_officer_is_not_a_supervisory_post(self):
        _, prefs = read_config(ROOT)
        body = '持認可社會工作文憑或以上學歷之註冊社工；具家庭支援服務經驗者優先考慮。'
        self.assertTrue(evaluate({'title': '助理社會服務主任 (軌跡發展主任)', 'match_text': body, 'description': body}, prefs)['matches'])
        self.assertFalse(evaluate({'title': '服務主任（註冊社工）', 'match_text': body, 'description': body}, prefs)['matches'])

    def test_a_date_to_apply_by_is_a_closing_date_but_a_date_to_be_qualified_by_is_not(self):
        from monitor.model import deadline_from
        from monitor.welfare import tight_dates
        broken = '有意者請函履歷，\n並註明申請編號\n，於\n2027\n年1\n月1\n日或之前\n郵寄新界天水圍'
        self.assertEqual(deadline_from(tight_dates(broken))[:2], ('2027-01-01', 'closing'))
        self.assertEqual(deadline_from('Please send your application on or before 15 January 2027 to HR.')[:2], ('2027-01-15', 'closing'))
        self.assertEqual(deadline_from('申請人須於2026年9月1日或之前取得註冊社工資格，並遞交申請表')[1], 'unknown')
        # A printed closing date still comes first.
        self.assertEqual(deadline_from('截止日期：2027年1月8日\n請於2027年2月1日或之前寄履歷')[0], '2027-01-08')


class GovernmentVacancies(unittest.TestCase):
    """28 Dec 2026: the Social Welfare Department's posts come from the Government's open data on its vacancies."""
    API = 'https://example.org/gov-job-vacancies-tc.json'

    def row(self, number, department, name, requirements, closing='2099-12-31 23:59:00'):
        return {'jobid': str(number), 'deptnamejve': department, 'jobname': name, 'division': '', 'duties': '在綜合家庭服務中心、醫務社會服務單位等提供社會福利服務。',
                'entreq': requirements, 'entrypay': '總薪級表第16點(每月港幣35,775元)', 'appterm': 'None', 'appmethod': '申請人必須透過G.F. 340網上申請系統作網上申請。',
                'enddate': closing, 'pubdate': '2026-12-22', 'iscs': 'Y'}

    def read(self, rows, **options):
        import json
        reply = mock.Mock(content=('\ufeff' + json.dumps({'common': [{'vacancies': rows}]}, ensure_ascii=False)).encode('utf-8'))
        place = source(adapter='gov_vacancies', api=self.API, url='https://example.org/enquiry', departments='^社會福利署$', **options)
        return collect(place, FakeClient(api={self.API: reply}))

    def test_social_work_posts_are_kept_and_carry_their_department(self):
        degree = '申請人必須(a)已註冊為註冊社會工作者；以及(b)持有本港大學社會科學學位，並以社會工作為主修科目，或具備同等學歷。'
        batch = self.read([self.row(1, '社會福利署', '助理社會工作主任', degree, closing='2027-01-15 23:59:00'),
                           self.row(2, '衞生署', '高級臨床醫生(矯齒科)', '已根據《牙醫註冊條例》註冊'),
                           self.row(3, '社會福利署', '福利工作員', '持認可社會工作文憑，並為註冊社工。'),
                           self.row(4, '教育局', '助理督學(學位)', '持有香港頒授的心理學或社會工作學士學位，並具四年經驗。'),
                           self.row(5, '社會福利署', '二級工人', '具小學六年級程度。')])
        self.assertEqual([(job['institution'], job['title'], job['reference']) for job in batch.jobs],
                         [('社會福利署', '助理社會工作主任', '1'), ('社會福利署', '福利工作員', '3')])
        first = batch.jobs[0]
        self.assertEqual((first['deadline'], first['posted_date'], first['url']), ('2027-01-15', '2026-12-22', 'https://example.org/enquiry'))
        self.assertEqual(batch.jobs[1]['deadline'], None)  # 2099 means no closing date
        self.assertTrue(batch.complete and batch.listing_complete and not batch.explicit_empty)
        _, prefs = read_config(ROOT)
        self.assertTrue(evaluate(first, prefs)['matches'])

    def test_a_file_with_no_social_work_post_is_a_true_zero_but_an_empty_or_changed_file_is_not(self):
        batch = self.read([self.row(2, '衞生署', '高級臨床醫生(矯齒科)', '已根據《牙醫註冊條例》註冊')])
        self.assertEqual((batch.jobs, batch.explicit_empty, batch.listing_complete), ([], True, True))
        self.assertIn('未見社工職位', batch.notes[0])
        for broken in ([], [{'title': 'renamed field'}]):
            with self.subTest(str(broken)), self.assertRaises(CrawlError):
                self.read(broken)


class WhatCountsAsASocialWorkPost(unittest.TestCase):
    """A post is a social-work post when its title says so, when the applicant
    must be a registered social worker, or when only a social-work
    qualification will do. Being one acceptable subject among several is not enough."""

    def is_social_work(self, title, body):
        return judged(title, body)['role'] == 'social-worker'

    def test_social_work_as_one_subject_in_a_list_is_not_a_social_work_post(self):
        research = judged('Research Assistant (Ref: NH/RA)', 'Bachelor’s degree in Social Science, Psychology, Social Work, Health Science or related discipline')
        self.assertEqual((research['role'], research['matches'], research['level']), ('other', False, None))
        self.assertFalse(self.is_social_work('Assistant Manager (Patient Concern Service)', 'University Degree holder in Social Work or related discipline'))
        self.assertFalse(self.is_social_work('項目主任', '持社會工作、心理學或輔導學位。'))
        self.assertFalse(self.is_social_work('項目主任', '持社會工作或相關學科學位。'))

    def test_a_preferred_qualification_or_someone_elses_registration_is_not_a_requirement(self):
        self.assertFalse(self.is_social_work('Manager, Advocacy and Community Outreach',
                                             'Bachelor’s degree in Social Work, Public Policy, Education or a related discipline\nRegistered Social Worker (RSW) qualification is highly preferred'))
        self.assertFalse(self.is_social_work('數碼及社群連結主任', '按機構指引處理及記錄資料，高風險情況按程序交由註冊社工跟進'))
        self.assertFalse(self.is_social_work('活動幹事', '中五程度，持社會工作文憑者優先。'))

    def test_registration_or_a_social_work_qualification_alone_makes_a_social_work_post(self):
        self.assertTrue(self.is_social_work('兒童發展經理 (兒童之家)(半職)', '持社會工作學士學位 ；具三年經驗'))
        self.assertTrue(self.is_social_work('兒童及家庭發展服務主任', '社會工作學士，具5年幼兒童服務經驗。'))
        self.assertTrue(self.is_social_work('計劃經理', '大學學位學歷。註冊社工或輔導員，具至少3年工作經驗。'))
        self.assertTrue(self.is_social_work('Chief Officer', 'Registered Social Workers with Degree in Social Work, Master Degree is preferable'))
        self.assertTrue(self.is_social_work('Services Manager 1', 'Degree holder of Social Work or Diploma of Social Work with at least 5 years of experience'))
        self.assertTrue(self.is_social_work('服務主任', '註冊社工，持認可社會工作文憑，具相關經驗者優先。'))

    def test_a_title_that_names_social_work_always_counts(self):
        self.assertTrue(self.is_social_work('社會工作員', ''))
        self.assertTrue(self.is_social_work('Social Worker', 'Bachelor’s degree in Social Work, Counselling or related discipline'))


class WhatTheApplicantWants(unittest.TestCase):
    """Settings from config/preferences.yaml: which levels count, and which settings rank lower."""

    def setUp(self):
        _, self.prefs = read_config(ROOT)

    def judge(self, title, body):
        return evaluate({'title': title, 'match_text': body, 'description': body}, self.prefs)

    def test_a_diploma_level_post_is_a_fit_because_a_degree_holder_can_apply(self):
        result = self.judge('社會工作員', '註冊社工，持認可社會工作文憑或以上學歷。具相關經驗者優先。')
        self.assertEqual((result['level'], result['matches'], result['score']), ('diploma', True, 90))

    def test_less_preferred_settings_stay_fits_but_are_marked_and_ranked_lower(self):
        cases = {'院舍': ('社會工作員 (護理安老院)', '註冊社工，持認可社會工作學位。'),
                 '學校社工': ('小學駐校社工(學位)', '註冊社工，持認可社會工作學位。'),
                 '偏遠地區': ('社會工作員', '註冊社工，持認可社會工作學位。\n工作地點：長洲')}
        for label, (title, body) in cases.items():
            with self.subTest(label):
                result = self.judge(title, body)
                self.assertEqual((result['matches'], result['score']), (True, 70))
                self.assertIn('非首選：' + label, [tag['label'] for tag in result['subjects']])
        plain = self.judge('社會工作員 (長者地區中心)', '註冊社工，持認可社會工作學位。')
        self.assertEqual(plain['score'], 90)
        self.assertFalse([tag for tag in plain['subjects'] if tag['id'].startswith('less-')])

    def test_school_social_work_named_only_in_the_advert_text_is_marked(self):
        # Seen on 24 Dec 2026: these read as ordinary posts because the title says nothing about schools.
        adverts = [('助理主任幹事 (社工 ASWO)', '本會學校社會工作部現誠聘以下合約職位：\n負責中學學校社工工作，包括學生及家長小組工作\n須持有本港認可社會工作學士學位之註冊社工'),
                   ('社會工作員', '學校社會工作服務 – 學校支援服務\n－駐校社會工作：負責提供小學全方位學生輔導服務\n－必須為註冊社會工作員。\n－持認可之社工學士學位。')]
        for title, body in adverts:
            with self.subTest(body[:12]):
                self.assertIn('非首選：學校社工', [tag['label'] for tag in self.judge(title, body)['subjects']])

    def test_school_experience_or_school_programmes_do_not_make_a_school_social_work_post(self):
        for body in ('持認可社會工作學士學位，需為註冊社工\n具小學駐校服務經驗優先', '註冊社工，持認可社會工作文憑。\n推動及支援學校服務計劃'):
            with self.subTest(body[-10:]):
                self.assertFalse([tag for tag in self.judge('社會工作員', body)['subjects'] if tag['id'].startswith('less-')])

    def test_a_relief_houseparent_post_is_residential(self):
        result = self.judge('社會工作員 (替家長)', '註冊社會工作者，持認可社會工作文憑或以上學歷。')
        self.assertIn('非首選：院舍', [tag['label'] for tag in result['subjects']])

    def test_years_are_read_when_a_long_list_of_services_sits_between_the_number_and_the_word_experience(self):
        cases = {'持認可社會工作學士學位，需為註冊社工\n需具最少兩年以上學前復康服務或小學駐校服務經驗': 2,
                 '註冊社工，持認可社會工作文憑。\n具最少2年青少年服務、學校服務、輔導、小組工作或社區發展工作經驗': 2,
                 # A date or a contract length is not a number of years of experience.
                 '註冊社工，持認可社會工作文憑。\n合約期至2027年8月31日具相關工作經驗': 0,
                 '註冊社工，持認可社會工作文憑。\n一年合約職位具青少年工作經驗': 0}
        for body, years in cases.items():
            with self.subTest(body[-14:]):
                self.assertEqual(self.judge('社會工作員', body)['required_years'], years)

    def test_rehabilitation_posts_are_marked_not_preferred(self):
        # 25 Dec 2026: services for people with disabilities, however the advert names them.
        adverts = [('社會工作員', '康復服務科\n持認可社會工作學位，須為註冊社工。', None),
                   ('社會工作員 – 到校學前康復服務', '持認可社會工作學士學位，需為註冊社工。', None),
                   ('社會工作員', '深水埗區殘疾人士地區支援中心\n持認可社會工作學位，須為註冊社工，負責個案管理。', None),
                   ('社會工作助理 (成人服務)', '持認可社會工作文憑，須為註冊社工。', '香港耀能協會'),
                   ('Social Worker (DAC)', 'Registered Social Worker with a degree in social work.', '香港盲人輔導會')]
        for title, body, institution in adverts:
            with self.subTest(title + (institution or '')):
                job = {'title': title, 'match_text': body, 'description': body, **({'institution': institution} if institution else {})}
                _, prefs = read_config(ROOT)
                self.assertIn('非首選：復康', [tag['label'] for tag in evaluate(job, prefs)['subjects']])

    def test_mental_health_services_count_as_rehabilitation(self):
        # 25 Dec 2026, later the same day: mental-health services are not preferred either.
        adverts = [('社會工作員', '精神健康綜合社區中心\n持認可社會工作學位，須為註冊社工，負責精神健康推廣及個案工作。', None),
                   ('社工', '統籌及推行「精神健康推廣大使培訓先導計劃」；培訓和動員精神健康推廣大使\n社工學士學歷或以上；具精神復康工作經驗者優先', None),
                   ('社工', '為地區受精神及情緒困擾的成人及其家屬提供個案支援及外展探訪\n社工學士學歷或以上。', None),
                   ('社會工作員 (精神健康服務)', '持認可社會工作學位，須為註冊社工。', None),
                   ('計劃主任', '持社會工作學位或以上之註冊社工\n負責策劃及推行長者計劃', '利民會'),
                   ('助理社會工作主任', '註冊社工，持認可社會工作學士學位。', '新生精神康復會'),
                   ('助理社會工作主任', '註冊社工，持認可社會工作學士學位。', '香港心理衞生會')]
        for title, body, institution in adverts:
            with self.subTest(title + body[:6] + (institution or '')):
                job = {'title': title, 'match_text': body, 'description': body, **({'institution': institution} if institution else {})}
                _, prefs = read_config(ROOT)
                self.assertIn('非首選：復康', [tag['label'] for tag in evaluate(job, prefs)['subjects']])

    def test_wanting_such_experience_or_promoting_wellness_among_other_work_does_not_make_a_rehabilitation_post(self):
        # An interest in, or experience of, such work is not the post's own setting; nor is a centre for
        # young people, children or older people that also promotes mental wellness.
        for body in ('長者地區中心\n持認可社會工作學位，須為註冊社工。具復康服務經驗者優先。',
                     '家居照顧及支援服務隊\n持認可社工學士學位，須為註冊社工。具精神健康或健康服務經驗優先。',
                     '長者鄰舍中心\n持認可社會工作學位，須為註冊社工。具精神健康服務相關經驗者優先。',
                     '青少年綜合服務中心\n持認可社會工作文憑之註冊社工\n推動社區各服務焦點，當中包括推廣精神健康、生涯發展及義工發展',
                     '幼兒服務科\n註冊社會工作者，持認可社會工作文憑或以上學歷\n協助推行社區情緒健康支援計劃',
                     '青年外展隊\n持認可社會工作學位，須為註冊社工。具青少年服務、精神健康、運動相關經驗優先。'):
            with self.subTest(body[:8]):
                self.assertNotIn('非首選：復康', [tag['label'] for tag in self.judge('社會工作員', body)['subjects']])

    def test_overnight_duty_in_the_text_marks_a_residential_post(self):
        result = self.judge('社會工作員', '註冊社工，持認可社會工作文憑。需輪班工作，包括通宵更。')
        self.assertIn('非首選：院舍', [tag['label'] for tag in result['subjects']])


class WelfareConfig(unittest.TestCase):
    def test_the_public_page_asks_search_engines_not_to_list_it(self):
        # The page is for whoever is given its link, not for search results.
        page = (ROOT / 'dist/index.html').read_text(encoding='utf-8')
        self.assertRegex(page, r'<meta name="robots" content="[^"]*noindex[^"]*nofollow')

    def test_every_source_is_https_on_its_own_host_with_what_its_collector_needs(self):
        sources, prefs = read_config(ROOT)
        self.assertEqual(prefs['profile'], 'welfare')
        needs = {'wp_jobs': ['api'], 'link_list': ['link_pattern'], 'bulletin': ['pdf_pattern'], 'page_posts': [],
                 'table_bulletins': ['link_pattern'], 'availability_check': ['manual_reason'],
                 'gov_vacancies': ['api', 'departments']}
        for item in sources:
            with self.subTest(item['id']):
                self.assertIn(item['adapter'], needs)
                # A source the program may not read is marked for checking by hand, never left half-working.
                self.assertEqual(item['adapter'] == 'availability_check', item.get('capability') == 'manual')
                for key in needs[item['adapter']] + ['institution', 'name', 'notes']:
                    self.assertTrue(item.get(key))
                for url in [item['url'], item.get('api', item['url'])]:
                    self.assertTrue(url.startswith('https://'))
                    self.assertIn(url.split('/')[2], item['allowed_hosts'])
        json.dumps(sources, ensure_ascii=False)


if __name__ == '__main__':
    unittest.main()
