import { filterJobs, dayKey, defaultCriteria, validScope } from './search.mjs?v=20261224-sheet';
import { loadDataset, loadArchive, needsArchive, lastCrawlAt } from './data-source.mjs?v=20261224-sheet';
import { sourceStatus } from './source-health.mjs?v=20261224-sheet';
import { loadReport, safeLink, dayLabel, deadlineLabel, reportFreshness, listedLabel, reportedLabel } from './report.mjs?v=20261224-week';

const app = document.querySelector('#app');
const views = { report: '今日報告', jobs: '全部職位', sources: '來源' };
let dataset, dataURL, report, manual = [], criteria, view = 'report', notice = '';

const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[char]);
const today = () => dayKey(new Date().toISOString());
const shortDay = key => { const [, month, day] = String(key).split('-').map(Number); return month && day ? `${month}月${day}日` : ''; };
const clock = value => {
  const date = new Date(value);
  return Number.isNaN(+date) ? '' : new Intl.DateTimeFormat('zh-HK', { timeZone: 'Asia/Hong_Kong', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false }).format(date);
};
const outside = (url, text) => url ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(text)}</a>` : esc(text);

// One post, as a line on the sheet: closing date in the margin, the advert beside it.
function post({ title, url, institution, reference, via, facts, note, deadline, isNew, again, advertId }) {
  const due = deadlineLabel(deadline, today());
  return `<li class="post">
    <p class="due${due.near ? ' near' : ''}${deadline ? '' : ' none'}">${esc(due.text)}</p>
    <div class="advert">
      <h3>${outside(url, title)}${isNew ? ' <span class="mark">今日新增</span>' : ''}${again ? ` <span class="again">${esc(again)}</span>` : ''}</h3>
      <p class="org">${esc(institution)}${reference && !title.includes(reference) ? `<span class="ref">${esc(reference)}</span>` : ''}${via ? `<span class="via">經 ${esc(via)}</span>` : ''}</p>
      ${facts.length ? `<p class="facts">${facts.map(fact => `<span${fact.startsWith('非首選') ? ' class="less"' : ''}>${esc(fact)}</span>`).join('')}</p>` : ''}
      ${note ? `<p class="note">${esc(note)}</p>` : ''}
      ${advertId ? `<details data-advert="${esc(advertId)}"><summary>睇廣告內文</summary><p class="fulltext"></p></details>` : ''}
    </div>
  </li>`;
}

function reportView() {
  const fresh = reportFreshness(report, today());
  if (!report) return `<p class="notice">${esc(fresh.text)}</p>`;
  const full = section => section.items.map(item => post({
    title: item.title, url: item.url, institution: item.institution, reference: item.reference, via: item.source,
    facts: [item.level, item.years, listedLabel(item), ...item.tags].filter(Boolean), note: item.note, deadline: item.deadline,
    isNew: item.newToday, again: reportedLabel(item) })).join('');
  const brief = section => section.items.map(item => `<li>${outside(item.url, item.title)}<span class="org">${esc(item.institution)}</span>` +
    `<span class="facts">${esc([item.level, item.years, item.deadline ? shortDay(item.deadline) + '截止' : '', item.note].filter(Boolean).join('　'))}</span></li>`).join('');
  const sections = report.sections.filter(section => section.items.length).map(section => `
    <section class="group" aria-labelledby="g-${esc(section.id)}">
      <h2 id="g-${esc(section.id)}">${esc(section.title)}<span class="n">${section.items.length}</span></h2>
      <ul class="${section.id === 'other' ? 'lines' : 'posts'}">${section.id === 'other' ? brief(section) : full(section)}</ul>
    </section>`).join('');
  // The days before: one line a post, so a missed day can be caught up on without paging through old reports.
  const pastLine = item => {
    const due = deadlineLabel(item.deadline, today());
    const facts = [item.level, item.years, item.group === 'less' && !item.tags.some(tag => tag.startsWith('非首選')) ? '非首選' : '', ...item.tags,
      item.source ? `經 ${item.source}` : ''].filter(Boolean);
    return `<li>${item.deadline ? `<span class="when${due.near ? ' near' : ''}">${esc(due.text)}</span>` : ''}${outside(item.url, item.title)}` +
      `<span class="org">${esc(item.institution)}${item.reference && !item.title.includes(item.reference) ? `　${esc(item.reference)}` : ''}</span>` +
      // The facts line opens the note written on the day, so a post takes two lines until it is asked about.
      (item.note ? `<details><summary>${esc(facts.join('　') || '說明')}</summary><p>${esc(item.note)}</p></details>`
        : `<span class="facts">${esc(facts.join('　'))}</span>`) + '</li>';
  };
  const pastCount = report.earlier.reduce((sum, day) => sum + day.items.length, 0);
  const past = pastCount ? `<section class="past" aria-labelledby="past-title">
      <h2 id="past-title">之前六日報過、仲未截止<span class="n">${pastCount}</span></h2>
      ${report.earlier.map(day => `<h3>${esc(dayLabel(day.date))}<span class="n">${day.items.length}</span></h3>
      <ul class="lines">${day.items.map(pastLine).join('')}</ul>`).join('')}
    </section>` : '';
  const aside = [
    report.boardsChecked.length ? `<h2>求職網補查</h2><ul class="plain">${report.boardsChecked.map(line => `<li>${esc(line)}</li>`).join('')}</ul>` : '',
    report.sources.length ? `<h2>今日讀唔齊嘅來源</h2><ul class="plain">${report.sources.map(row => `<li>${outside(row.url, row.name)}　${esc(row.status)}${row.note ? '：' + esc(row.note) : ''}</li>`).join('')}</ul>` : '',
    report.manual.length ? `<h2>程式讀唔到、要自己睇嘅機構</h2><p class="links">${report.manual.map(row => outside(row.url, row.name)).join('')}</p>` : '',
    report.remarks.length ? `<h2>備註</h2><ul class="plain">${report.remarks.map(line => `<li>${esc(line)}</li>`).join('')}</ul>` : '',
  ].join('');
  return `${fresh.text ? `<p class="notice">${esc(fresh.text)}</p>` : ''}
    <header class="lead">
      <p class="date">${esc(dayLabel(report.date))}</p>
      <h1>${esc(report.headline).replace(/(\d) (?=[\u4e00-\u9fff])|([\u4e00-\u9fff]) (?=\d)/g, '$1$2\u00a0')}</h1>
      ${report.summary ? `<p class="summary">${esc(report.summary)}</p>` : ''}
    </header>
    ${sections || '<p class="notice">今日冇值得留意嘅新職位。</p>'}
    ${past}
    ${aside ? `<section class="group quiet">${aside}</section>` : ''}`;
}

function fitRule() {
  const rule = dataset.meta.fit_rule;
  if (!rule) return '按程式規則判斷。';
  const levels = { degree: '學位級', diploma: '文憑或以上' };
  return `${rule.levels.map(level => levels[level] || level).join('或')}、要求年資 ${rule.max_required_years} 年或以下、唔係主管職級。`;
}

function jobsView() {
  const scopes = { fit: '啱申請', 'social-work': '所有社工職位', all: '全部職位' };
  const counted = dataset.sources.filter(source => dataset.jobs.some(job => job.source_id === source.id));
  const picked = criteria.institutions.length === 1 ? criteria.institutions[0] : '';
  const option = (value, label, chosen) => `<option value="${esc(value)}"${chosen ? ' selected' : ''}>${esc(label)}</option>`;
  return `<div class="finder">
      <label class="search"><span class="sr">搵職位</span>
        <input type="search" id="query" value="${esc(criteria.query)}" placeholder="搵職位、服務或者地區，例如 長者、沙田" autocomplete="off" maxlength="200"></label>
      <div class="scope" role="group" aria-label="顯示邊啲職位">
        ${Object.entries(scopes).map(([value, label]) => `<button type="button" data-scope="${value}" aria-pressed="${validScope(criteria.scope) === value}">${label}</button>`).join('')}
      </div>
      <div class="selects">
        <label>機構<select id="org">${option('', '全部機構', !picked)}${counted.map(source => option(source.id, source.name?.includes('PDF') ? source.institution + '（每週 PDF）' : source.institution, picked === source.id)).join('')}</select></label>
        <label>出現時間<select id="range">${[['7', '最近 7 日'], ['30', '最近 30 日'], ['all', '全部']].map(([value, label]) => option(value, label, criteria.recentDays === value)).join('')}</select></label>
        <label>排序<select id="sort">${[['newest', '最新先'], ['deadline', '快截止先'], ['institution', '按機構']].map(([value, label]) => option(value, label, criteria.sort === value)).join('')}</select></label>
      </div>
    </div>
    <p class="count" id="count" role="status"></p>
    <ul class="posts" id="list"></ul>`;
}

function listJobs() {
  const jobs = filterJobs(dataset.jobs, criteria);
  const scope = validScope(criteria.scope);
  document.querySelector('#count').innerHTML = `<strong>${jobs.length}</strong> 個未截止嘅職位${scope === 'fit' ? `<span>啱申請即係：${esc(fitRule())}</span>` : ''}`;
  const shown = jobs.slice(0, 300);
  document.querySelector('#list').innerHTML = shown.map(job => post({
    title: job.title, url: safeLink(job.url), institution: job.institution, reference: job.reference, via: '',
    facts: [...(job.subjects ?? []).map(subject => subject.label), job.posted_date ? `${shortDay(job.posted_date)}刊登` : `${shortDay(dayKey(job.first_seen))}首次見到`],
    note: '',
    deadline: job.deadline_type === 'closing' ? job.deadline : '', isNew: false, advertId: job.description ? job.id : '' })).join('')
    || '<li class="empty">冇符合嘅職位。試下揀「所有社工職位」，或者將出現時間改做「全部」。</li>';
  if (jobs.length > shown.length) document.querySelector('#list').insertAdjacentHTML('beforeend', `<li class="empty">仲有 ${jobs.length - shown.length} 個，請用搜尋收窄。</li>`);
}

function sourcesView() {
  const stale = dataset.meta.stale_after_hours || 36;
  const words = source => ({ ok: `讀到 ${source.count} 個職位`, partial: `未讀齊，暫時 ${source.count} 個`, limited: `讀到 ${source.count} 個職位`, manual: '要自己睇', unreachable: '今日讀唔到', stale: '資料過時',
    error: '讀取出錯', pending: '未接通', unverified: '未讀過' })[sourceStatus(source, stale)] || '未知';
  const trouble = source => !['ok', 'limited'].includes(sourceStatus(source, stale));
  // Why a source has nothing today, in the reader's terms.
  const why = source => ({ manual: source.notes, unreachable: '機構網站今日連唔到，聽日會再試。請先開官方招聘頁睇。', partial: '職位多，分幾日先讀齊內文。',
    stale: '已經超過一日冇更新。', error: '程式讀呢個網站出錯，要修理。' })[sourceStatus(source, stale)] || '';
  const failed = source => ['unreachable', 'error', 'stale'].includes(sourceStatus(source, stale));
  const rows = [...dataset.sources].sort((a, b) => trouble(b) - trouble(a)).map(source => `<li class="${trouble(source) ? 'trouble' : ''}${failed(source) ? ' failed' : ''}">
      <span class="who">${outside(safeLink(source.url), source.institution)}</span><span class="state">${esc(words(source))}</span>
      ${trouble(source) && why(source) ? `<span class="why">${esc(why(source))}</span>` : ''}</li>`).join('');
  return `<section class="group">
      <h2>每日自動讀嘅來源<span class="n">${dataset.sources.length}</span></h2>
      <p class="hint">「社聯職位板」係匯總，帶入多間機構嘅職位；其餘係機構自己嘅招聘頁。</p>
      <ul class="sources">${rows}</ul>
    </section>
    ${manual.length ? `<section class="group">
      <h2>程式未讀到嘅機構<span class="n">${manual.length}</span></h2>
      <p class="hint">多數係網站唔准或者擋住程式讀取，少數係未做好。每日報告會喺求職網補查，但未必齊，最好隔幾日自己開嚟睇。</p>
      <ul class="sources">${manual.map(row => `<li><span class="who">${outside(row.url, row.name)}</span><span class="state">${esc(row.page || '')}</span><span class="why">${esc(row.why || '')}</span></li>`).join('')}</ul>
    </section>` : ''}`;
}

function show() {
  app.innerHTML = `<nav class="tabs" aria-label="分頁">${Object.entries(views).map(([key, label]) =>
    `<button type="button" data-view="${key}"${view === key ? ' aria-current="page"' : ''}>${label}</button>`).join('')}</nav>
    ${notice ? `<p class="notice">${esc(notice)}</p>` : ''}<div id="view" tabindex="-1">${{ report: reportView, jobs: jobsView, sources: sourcesView }[view]()}</div>`;
  if (view === 'jobs') listJobs();
}

async function wholeArchive() {
  if (!needsArchive(dataset, criteria)) return;
  try { dataset = await loadArchive(dataset, dataURL); } catch { notice = '較舊嘅職位暫時讀唔到，以下只係最近 30 日。'; }
}

app.addEventListener('click', event => {
  const tab = event.target.closest('[data-view]');
  if (tab) { view = tab.dataset.view; history.replaceState(null, '', view === 'report' ? location.pathname + location.search : '#' + view); show(); return; }
  const scope = event.target.closest('[data-scope]');
  if (scope) { criteria.scope = scope.dataset.scope; show(); }
});
app.addEventListener('input', async event => {
  if (event.target.id === 'query') { criteria.query = event.target.value; listJobs(); }
  if (event.target.id === 'sort') { criteria.sort = event.target.value; listJobs(); }
  if (event.target.id === 'org') { criteria.institutions = event.target.value ? [event.target.value] : dataset.sources.map(source => source.id); listJobs(); }
  if (event.target.id === 'range') { criteria.recentDays = event.target.value; await wholeArchive(); listJobs(); }
});
// The advert text is filled in only when someone opens it.
app.addEventListener('toggle', event => {
  const box = event.target;
  if (!box.matches?.('details[data-advert]') || !box.open) return;
  const text = box.querySelector('.fulltext');
  if (!text.textContent) text.textContent = (dataset.jobs.find(job => job.id === box.dataset.advert)?.description || '').slice(0, 2500);
}, true);

try {
  const [loaded, daily, list] = await Promise.all([
    loadDataset(), loadReport(),
    fetch('./manual-sources.json', { cache: 'no-cache' }).then(response => response.ok ? response.json() : []).catch(() => [])]);
  ({ dataset, dataURL } = loaded);
  notice = loaded.warning;
  report = daily;
  manual = (Array.isArray(list) ? list : []).map(row => ({ name: String(row.name ?? ''), url: /^https?:\/\//.test(row.url ?? '') ? row.url : '', page: String(row.page ?? ''), why: String(row.why ?? '') })).filter(row => row.url);
  criteria = defaultCriteria(dataset);
  view = location.hash === '#jobs' ? 'jobs' : location.hash === '#sources' ? 'sources' : report ? 'report' : 'jobs';
  document.querySelector('#updated').textContent = `資料更新 ${clock(lastCrawlAt(dataset))}`;
  show();
} catch {
  app.innerHTML = '<p class="notice">職位資料暫時讀唔到，請遲啲再試。</p>';
} finally {
  app.setAttribute('aria-busy', 'false');
}
