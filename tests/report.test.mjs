import { test } from 'node:test';
import assert from 'node:assert/strict';
import { validReport, loadReport, safeLink, dayLabel, deadlineLabel, reportFreshness, listedLabel, reportedLabel } from '../dist/report.mjs';

const item = values => ({ institution: '保良局', title: '社會工作員', url: 'https://www.poleungkuk.org.hk/career/x', level: '學位級', years: '冇年資要求', tags: ['長者'], note: '', ...values });
const raw = { schema_version: 1, date: '2026-12-24', headline: '今日有 2 個值得留意嘅社工職位', sections: [
  { id: 'notable', title: '值得留意', items: [item({ new_today: true, deadline: '2026-12-26' }), item({ title: '冇連結', url: 'javascript:alert(1)' }), item({ title: '', url: 'https://example.org/' })] }],
  sources: [{ name: '香港心理衞生會', url: 'https://www.mhahk.org.hk/zh/recruitment/', status: '今日讀唔到' }],
  manual: [{ name: '新生精神康復會', url: 'http://www.nlpra.org.hk/', why: '網站連唔到' }, { name: '壞連結', url: 'ftp://x' }] };

test('a report keeps only posts that lead to an advert', () => {
  const report = validReport(raw);
  assert.deepEqual(report.sections[0].items.map(entry => entry.title), ['社會工作員']);
  assert.equal(report.sections[0].items[0].newToday, true);
  assert.equal(report.sections[0].items[0].deadline, '2026-12-26');
  assert.deepEqual(report.manual.map(row => row.name), ['新生精神康復會']);
  assert.throws(() => validReport({ ...raw, schema_version: 2 }));
  assert.throws(() => validReport({ ...raw, date: '24/12' }));
});

test('links must be https and carry no credentials', () => {
  assert.equal(safeLink('https://example.org/a'), 'https://example.org/a');
  for (const bad of ['http://example.org/', 'javascript:alert(1)', 'https://user:pw@example.org/', '', null]) assert.equal(safeLink(bad), '');
});

test('the margin says when a post closes and flags the near ones', () => {
  assert.deepEqual(deadlineLabel('2026-12-24', '2026-12-24'), { text: '今日截止', near: true, past: false });
  assert.deepEqual(deadlineLabel('2026-12-25', '2026-12-24'), { text: '聽日截止', near: true, past: false });
  assert.deepEqual(deadlineLabel('2026-12-27', '2026-12-24'), { text: '12月27日截止', near: true, past: false });
  assert.deepEqual(deadlineLabel('2027-01-08', '2026-12-24'), { text: '1月8日截止', near: false, past: false });
  assert.equal(deadlineLabel('', '2026-12-24').text, '未列截止日');
  assert.equal(deadlineLabel('2026-12-20', '2026-12-24').past, true);
});

test('an old or missing report says so instead of passing as today\'s', () => {
  const report = validReport(raw);
  assert.equal(reportFreshness(report, '2026-12-24').state, 'today');
  assert.match(reportFreshness(report, '2026-12-25').text, /今日嘅報告未出.*12月24日 星期四/);
  assert.match(reportFreshness(report, '2026-12-29').text, /可能已經過時/);
  assert.equal(reportFreshness(null, '2026-12-24').state, 'missing');
  assert.equal(dayLabel('2026-12-25'), '12月25日 星期五');
});

test('the report comes from the public feed, then the site copy, then nothing', async () => {
  const feed = { report: 'https://raw.githubusercontent.com/example/repo/main/dist/data/report.json' };
  const reply = data => ({ ok: true, json: async () => data });
  const seen = [];
  const cloud = async (url, options) => { seen.push([url, options.credentials]); return url === './feed-config.json' ? reply(feed) : reply(raw); };
  assert.equal((await loadReport(cloud)).date, '2026-12-24');
  assert.deepEqual(seen, [['./feed-config.json', 'same-origin'], [feed.report, 'omit']]);
  const offline = async url => { if (url === './data/report.json') return reply({ ...raw, date: '2026-12-23' }); if (url === './feed-config.json') return reply(feed); throw new Error('offline'); };
  assert.equal((await loadReport(offline)).date, '2026-12-23');
  const elsewhere = async url => url === './feed-config.json' ? reply({ report: 'https://evil.example/report.json' }) : { ok: false };
  assert.equal(await loadReport(elsewhere), null);
});

test('a post shows when it was listed, and says so when only the first sighting is known', () => {
  const base = { institution: '機構', title: '社會工作員', url: 'https://example.org/a' };
  const report = validReport({ schema_version: 1, date: '2026-12-26', sections: [{ id: 'notable', title: '值得留意', items: [
    { ...base, listed: '2026-12-22', listed_basis: 'posted', reported_on: '2026-12-24' },
    { ...base, listed: '2026-12-24', listed_basis: 'seen' },
    { ...base, listed: '22/12', reported_on: 'yesterday' },
    { ...base, listed: '2026-12-20' }] }] });
  const [posted, seen, unknown, undated] = report.sections[0].items;
  assert.equal(listedLabel(undated), '12月20日出現');
  assert.equal(listedLabel(posted), '12月22日刊登');
  assert.equal(listedLabel(seen), '12月24日首次見到');
  assert.equal(listedLabel(unknown), '');
  assert.equal(reportedLabel(posted), '12月24日報過');
  assert.equal(reportedLabel(seen), '');
  assert.equal(reportedLabel(unknown), '');
});

test('the days before the report are kept, newest first, without posts that have no link', () => {
  const post = (title, more = {}) => ({ institution: '機構', title, url: 'https://example.org/' + title, ...more });
  const report = validReport({ schema_version: 1, date: '2026-12-28', sections: [], earlier: [
    { date: '2026-12-27', items: [post('甲', { group: 'less', note: '小學駐校' }), { ...post('乙'), url: 'javascript:alert(1)' }] },
    { date: '2026-12-26', items: [] },
    { date: '2026-12-28', items: [post('同日')] },
    { date: 'yesterday', items: [post('壞日期')] }] });
  assert.deepEqual(report.earlier.map(day => [day.date, day.items.map(item => item.title)]), [['2026-12-27', ['甲']]]);
  assert.equal(report.earlier[0].items[0].group, 'less');
  assert.deepEqual(validReport({ schema_version: 1, date: '2026-12-28', sections: [] }).earlier, []);
});
