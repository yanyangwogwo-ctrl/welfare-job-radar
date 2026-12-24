import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from tools import welfare_report as report

NOW = datetime(2026, 12, 30, 1, 0, tzinfo=timezone.utc)  # 09:00 in Hong Kong


def post(number, **values):
    base = {'id': f'{number:010d}aaaaaaaaaaaaaa', 'source_id': 'x', 'institution': '測試機構', 'title': '社會工作員', 'reference': '',
            'url': f'https://example.org/jobs/{number}', 'role': 'social-worker', 'matches': True, 'level': 'degree', 'required_years': 0,
            'status': 'open', 'posted_date': None, 'first_seen': '2026-12-24T10:00:00+00:00', 'deadline': None, 'deadline_type': 'unknown',
            'description': '註冊社工，持認可社會工作學位。\n工作地點：沙田', 'subjects': [{'id': 'level-degree', 'label': '學位級'}, {'id': 'elderly', 'label': '長者'}]}
    return {**base, **values}


def feed(*jobs):
    return {'meta': {'generated_at': '2026-12-30T00:20:00+00:00'}, 'jobs': list(jobs),
            'sources': [{'id': 'x', 'institution': '測試機構', 'status': 'ok', 'url': 'https://example.org/jobs'},
                        {'id': 'm', 'institution': '手動機構', 'status': 'manual', 'url': 'https://manual.example/jobs', 'errors': ['要自己睇']}]}


class Shortlist(unittest.TestCase):
    def listing(self, *jobs):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'dist/data'
            target.mkdir(parents=True)
            (target / 'jobs.json').write_text(json.dumps(feed(*jobs), ensure_ascii=False), encoding='utf-8')
            return report.candidates(Path(folder), 7, 200, NOW)

    def test_groups_recent_fits_less_preferred_closing_and_other_posts(self):
        text = self.listing(
            post(1, title='新出職位', first_seen='2026-12-29T23:00:00+00:00'),
            post(2, title='院舍職位', subjects=[{'id': 'less-residential', 'label': '非首選：院舍'}]),
            post(3, title='舊但快截止', posted_date='2026-12-01', deadline='2026-12-31', deadline_type='closing'),
            post(4, title='舊而未截止', posted_date='2026-12-01'),
            post(5, title='服務經理', matches=False, required_years=5),
            post(6, title='已截止', deadline='2026-12-28', deadline_type='closing'),
            post(7, title='文員', role='other', matches=False))
        a, b, d, c = (text.split('== ' + name)[1].split('\n==')[0] for name in ('A', 'B', 'D', 'C'))
        self.assertIn('今日新增 測試機構｜新出職位', a)
        self.assertIn('院舍職位', b)
        self.assertNotIn('院舍職位', a)
        self.assertIn('舊但快截止', d)
        self.assertIn('服務經理', c)
        for hidden in ('舊而未截止', '已截止', '文員'):
            self.assertNotIn(hidden, text)
        self.assertIn('SOURCE m 手動機構 manual | https://manual.example/jobs', text)

    def test_posts_already_in_the_last_report_are_marked_so_they_are_not_reported_twice(self):
        old = post(1, title='社會工作員 (長者中心)', url='https://example.org/a')
        fresh = post(2, title='社會工作員 (青少年中心)', url='https://example.org/b')
        last = {'date': '2026-12-23', 'sections': [{'items': [
            {'title': old['title'], 'url': old['url'], 'institution': old['institution'], 'source': ''},
            {'title': '社工 II', 'url': 'https://jobs.example.com/1', 'institution': '某機構', 'source': 'CTgoodjobs'}]}]}
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'dist/data'
            target.mkdir(parents=True)
            (target / 'jobs.json').write_text(json.dumps(feed(old, fresh), ensure_ascii=False), encoding='utf-8')
            (target / 'report.json').write_text(json.dumps(last, ensure_ascii=False), encoding='utf-8')
            text = report.candidates(Path(folder), 7, 200, NOW)
        lines = {line.split(']')[0][1:]: line for line in text.splitlines() if line.startswith('[')}
        self.assertIn('上次已報', lines[report.short(old)])
        self.assertNotIn('上次已報', lines[report.short(fresh)])
        # Posts found by hand have no id; they are listed with their links so the writer can tell a repeat.
        self.assertIn('已報(12-23)｜社工 II｜https://jobs.example.com/1', text)

    def test_a_post_listed_over_a_month_ago_but_closing_soon_is_still_on_the_shortlist(self):
        # Found on 24 Dec 2026: once posting dates were read, a post listed on 20 Nov and closing on
        # 26 Dec dropped out of the page's 30-day feed, and the report tool could no longer see it.
        old = post(7, title='項目發展主任 (社工)', posted_date='2026-11-20', deadline='2026-12-31', deadline_type='closing')
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'dist/data'
            target.mkdir(parents=True)
            (target / 'jobs.json').write_text(json.dumps(feed(), ensure_ascii=False), encoding='utf-8')
            (target / 'jobs-archive.json').write_text(json.dumps(feed(old), ensure_ascii=False), encoding='utf-8')
            text = report.candidates(Path(folder), 7, 200, NOW)
        self.assertIn('項目發展主任 (社工)', text.split('== D')[1].split('== C')[0])

    def test_posts_from_the_day_records_began_are_not_called_new(self):
        text = self.listing(post(1, first_seen='2026-12-29T23:00:00+00:00'))
        self.assertNotIn('今日新增', text)  # the only post is the baseline itself


class Publishing(unittest.TestCase):
    def setUp(self):
        self.feed = feed(post(1, title='社會工作員 (長者中心)', reference='SW/1', deadline='2026-12-31', deadline_type='closing'),
                         post(2, title='新出職位', first_seen='2026-12-29T23:00:00+00:00'),
                         post(3, title='已截止', deadline='2026-12-01', deadline_type='closing'))
        self.manual = [{'name': '東華三院', 'url': 'https://tungwah.example/jobs', 'page': '招聘頁', 'why': '職位登喺求職網'}]

    def build(self, **decisions):
        return report.build(self.feed, decisions, self.manual, NOW)

    def test_titles_links_and_dates_come_from_the_radar_data_not_from_the_writer(self):
        result = self.build(notable=[{'id': '0000000001', 'note': '長者地區中心個案工作', 'title': '作者亂寫', 'url': 'https://evil.example'}],
                            less=[{'id': '0000000002'}])
        first = result['sections'][0]['items'][0]
        self.assertEqual((first['title'], first['url'], first['reference'], first['deadline'], first['closing_soon']),
                         ('社會工作員 (長者中心)', 'https://example.org/jobs/1', 'SW/1', '2026-12-31', True))
        self.assertTrue(result['sections'][1]['items'][0]['new_today'])
        self.assertEqual(result['counts'], {'notable': 1, 'less': 1, 'other': 0, 'new_today': 1, 'closing_soon': 1})
        self.assertEqual((result['date'], result['sources'][0]['status']), ('2026-12-30', '要自己睇'))

    def test_a_post_found_by_hand_needs_a_source_and_an_https_link(self):
        extra = {'section': 'notable', 'institution': '東華三院', 'title': '社工II (沙田)', 'url': 'https://jobs.ctgoodjobs.hk/job/1', 'source': 'CTgoodjobs', 'note': '求職網列表所見'}
        item = self.build(extra=[extra])['sections'][0]['items'][0]
        self.assertEqual((item['source'], item['url']), ('CTgoodjobs', 'https://jobs.ctgoodjobs.hk/job/1'))
        for broken in ({**extra, 'url': 'http://jobs.ctgoodjobs.hk/job/1'}, {**extra, 'source': '聽返嚟'}, {**extra, 'url': ''},
                       {**extra, 'section': 'elsewhere'}, {**extra, 'deadline': '下星期'}):
            with self.subTest(broken), self.assertRaises(ValueError):
                self.build(extra=[broken])

    def test_a_post_found_by_hand_can_be_placed_among_the_radar_posts(self):
        def found(title):
            return {'section': 'notable', 'institution': '某機構', 'title': title, 'url': 'https://jobs.example.com/' + title, 'source': 'CTgoodjobs'}
        built = self.build(notable=[{'extra': 1}, {'id': '0000000001', 'note': ''}], extra=[found('甲'), found('乙')])
        self.assertEqual([item['title'] for item in built['sections'][0]['items']], ['乙', '社會工作員 (長者中心)', '甲'])
        for wrong in ([{'extra': 5}], [{'extra': 0}, {'extra': 0}]):
            with self.subTest(wrong), self.assertRaises(ValueError):
                self.build(notable=wrong, extra=[found('甲')])

    def test_each_post_says_when_it_was_listed_and_on_what_that_date_rests(self):
        self.feed = feed(post(1, title='有刊登日', posted_date='2026-12-22'), post(2, title='冇刊登日', first_seen='2026-12-24T03:00:00+00:00'))
        built = self.build(notable=[{'id': '0000000001'}, {'id': '0000000002'}],
                           extra=[{'institution': '某機構', 'title': '求職網職位', 'url': 'https://jobs.example.com/9', 'source': 'JobsDB', 'listed': '2026-12-23'}])
        items = built['sections'][0]['items']
        self.assertEqual([(item['listed'], item['listed_basis']) for item in items],
                         [('2026-12-22', 'posted'), ('2026-12-24', 'seen'), ('2026-12-23', 'posted')])
        text = report.render(built, 'https://example.org/')
        self.assertIn('12月22日刊登', text)
        self.assertIn('12月24日首次見到', text)

    def test_a_post_stays_known_as_reported_after_the_report_that_showed_it_is_replaced(self):
        # The design fault found on 24 Dec 2026: only the last report was looked at, so a post
        # shown on day 1 and rightly left out on day 2 would have been reported as new on day 3.
        day1 = report.build(self.feed, {'notable': [{'id': '0000000001'}]}, [], now=datetime.fromisoformat('2026-12-28T01:00:00+00:00'))
        self.assertEqual((day1['sections'][0]['items'][0]['reported_on'], day1['reported']), (None, []))
        day2 = report.build(self.feed, {'notable': []}, [], now=datetime.fromisoformat('2026-12-29T01:00:00+00:00'), previous=day1)
        self.assertEqual([(row['title'], row['date']) for row in day2['reported']], [('社會工作員 (長者中心)', '2026-12-28')])
        day3 = report.build(self.feed, {'notable': [{'id': '0000000001'}]}, [], now=datetime.fromisoformat('2026-12-30T01:00:00+00:00'), previous=day2)
        again = day3['sections'][0]['items'][0]
        self.assertEqual((again['reported_on'], again['new_today']), ('2026-12-28', False))
        self.assertIn('【之前報過】', report.render(day3, 'https://example.org/'))

    def test_the_six_days_before_stay_on_the_page_less_what_closed_or_is_shown_again(self):
        def at(day):
            return datetime.fromisoformat(f'{day}T01:00:00+00:00')

        def found(title, **more):
            return {'section': 'notable', 'institution': '某機構', 'title': title, 'url': 'https://jobs.example.com/' + title, 'source': 'CTgoodjobs', **more}
        jobs = [post(1, title='甲', deadline='2026-12-31', deadline_type='closing'), post(2, title='乙'), post(4, title='丁'), post(5, title='戊')]
        day1 = report.build(feed(*jobs), {'notable': [{'id': '0000000001'}, {'id': '0000000002', 'note': '沙田'}], 'less': [{'id': '0000000005'}],
                                          'extra': [found('求職網一', deadline='2026-12-27'), found('求職網二')]}, [], now=at('2026-12-26'))
        self.assertEqual(day1['earlier'], [])
        day2 = report.build(feed(*jobs), {'notable': [{'id': '0000000004'}]}, [], now=at('2026-12-27'), previous=day1)
        self.assertEqual([(day['date'], [item['title'] for item in day['items']]) for day in day2['earlier']],
                         [('2026-12-26', ['甲', '乙', '求職網一', '求職網二', '戊'])])
        self.assertEqual({item['title']: item['group'] for item in day2['earlier'][0]['items']}['戊'], 'less')
        # Day 3: 戊 has been taken down, 求職網一 is past its closing date, and 甲 is shown again because it closes soon.
        day3 = report.build(feed(*jobs[:3]), {'notable': [{'id': '0000000001'}]}, [], now=at('2026-12-28'), previous=day2)
        self.assertEqual([(day['date'], [item['title'] for item in day['items']]) for day in day3['earlier']],
                         [('2026-12-27', ['丁']), ('2026-12-26', ['乙', '求職網二'])])
        self.assertEqual(day3['earlier'][1]['items'][0]['note'], '沙田')  # the note written on the day stays with the post
        # A week on, 26 December has dropped off the page; what is still open from the 27th has not.
        later = report.build(feed(*jobs[:3]), {'notable': []}, [], now=at('2027-01-02'), previous=day3)
        self.assertEqual([day['date'] for day in later['earlier']], ['2026-12-27'])
        # Publishing again on the same day changes nothing about the days before.
        again = report.build(feed(*jobs[:3]), {'notable': [{'id': '0000000001'}]}, [], now=at('2026-12-28'), previous=day3)
        self.assertEqual(again['earlier'], day3['earlier'])

    def test_two_posts_sharing_a_page_and_a_title_are_told_apart_by_reference(self):
        # One organisation lists every post as '社工' on a single page; reporting one must not mark the others as reported.
        first = post(1, title='社工', reference='386', url='https://example.org/recruitment')
        second = post(2, title='社工', reference='406', url='https://example.org/recruitment')
        day1 = report.build(feed(first, second), {'notable': [{'id': '0000000001'}]}, [], now=datetime.fromisoformat('2026-12-28T01:00:00+00:00'))
        day2 = report.build(feed(first, second), {'notable': [{'id': '0000000001'}, {'id': '0000000002'}]}, [],
                            now=datetime.fromisoformat('2026-12-29T01:00:00+00:00'), previous=day1)
        self.assertEqual([item['reported_on'] for item in day2['sections'][0]['items']], ['2026-12-28', None])

    def test_publishing_twice_on_one_day_does_not_make_todays_posts_old(self):
        first = report.build(self.feed, {'notable': [{'id': '0000000001'}]}, [], now=NOW)
        second = report.build(self.feed, {'notable': [{'id': '0000000001'}]}, [], now=NOW, previous=first)
        self.assertIsNone(second['sections'][0]['items'][0]['reported_on'])
        self.assertEqual(second['reported'], [])

    def test_unknown_closed_and_repeated_posts_are_refused(self):
        for decisions in ({'notable': [{'id': '9999999999'}]}, {'notable': [{'id': '0000000003'}]},
                          {'notable': [{'id': '0000000001'}], 'less': [{'id': '0000000001'}]}):
            with self.subTest(decisions), self.assertRaises(ValueError):
                self.build(**decisions)

    def test_the_public_report_never_mentions_a_person(self):
        for decisions in ({'summary': '你朋友啱申請呢幾個'}, {'notable': [{'id': '0000000001', 'note': '你個情況啱申請'}]}, {'remarks': ['佢得一年經驗']}):
            with self.subTest(decisions), self.assertRaises(ValueError):
                self.build(**decisions)

    def test_every_post_in_the_text_version_carries_its_link(self):
        result = self.build(notable=[{'id': '0000000001', 'note': '長者中心'}], other=[{'id': '0000000002'}],
                            extra=[{'section': 'less', 'institution': '東華三院', 'title': '社工III', 'url': 'https://jobs.ctgoodjobs.hk/job/9', 'source': 'CTgoodjobs'}],
                            boards_checked=['JobsDB 最近 3 日：72 個，3 個係資料庫冇嘅社工職位'])
        text = report.render(result, 'https://site.example/')
        for link in ('https://example.org/jobs/1', 'https://example.org/jobs/2', 'https://jobs.ctgoodjobs.hk/job/9', 'https://tungwah.example/jobs', 'https://site.example/'):
            self.assertIn(link, text)
        self.assertIn('12月30日（星期三）', text)
        self.assertIn('【快截止】', text)


if __name__ == '__main__':
    unittest.main()
