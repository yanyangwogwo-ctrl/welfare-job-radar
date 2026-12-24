// The daily report: loading it, checking it, and the small facts the page
// prints about each post. Nothing here touches the document.

export function safeLink(value) {
  try {
    const url = new URL(String(value ?? ''));
    return url.protocol === 'https:' && !url.username && !url.password ? url.href : '';
  } catch { return ''; }
}

export function validReport(value) {
  if (value?.schema_version !== 1 || !/^20\d\d-\d\d-\d\d$/.test(value.date ?? '') || !Array.isArray(value.sections)) throw new Error('報告格式不符');
  const text = (input, limit = 400) => String(input ?? '').slice(0, limit);
  const day = input => (/^20\d\d-\d\d-\d\d$/.test(input ?? '') ? input : '');
  const item = entry => ({
    institution: text(entry.institution, 80), title: text(entry.title, 200), url: safeLink(entry.url), reference: text(entry.reference, 80),
    source: text(entry.source, 20), level: text(entry.level, 20), years: text(entry.years, 30),
    deadline: /^20\d\d-\d\d-\d\d$/.test(entry.deadline ?? '') ? entry.deadline : '',
    newToday: entry.new_today === true, closingSoon: entry.closing_soon === true,
    listed: day(entry.listed), listedBasis: ['posted', 'seen'].includes(entry.listed_basis) ? entry.listed_basis : '', reportedOn: day(entry.reported_on),
    tags: Array.isArray(entry.tags) ? entry.tags.slice(0, 8).map(tag => text(tag, 24)) : [], note: text(entry.note),
    group: entry.group === 'less' ? 'less' : 'notable',
  });
  const usable = items => (Array.isArray(items) ? items : []).map(item).filter(entry => entry.url && entry.title);
  return {
    date: value.date, generatedAt: text(value.generated_at, 40), headline: text(value.headline, 200), summary: text(value.summary, 600),
    // A post without a usable link is dropped: every post shown must lead to its advert.
    sections: value.sections.map(section => ({ id: text(section.id, 20), title: text(section.title, 60), items: (section.items ?? []).map(item).filter(entry => entry.url && entry.title) })),
    // The six days before this report, newest first: what each showed and is still open.
    earlier: (Array.isArray(value.earlier) ? value.earlier : []).filter(entry => day(entry?.date) && entry.date < value.date).slice(0, 6)
      .map(entry => ({ date: entry.date, items: usable(entry.items) })).filter(entry => entry.items.length),
    boardsChecked: (value.boards_checked ?? []).map(line => text(line, 200)),
    sources: (value.sources ?? []).map(row => ({ name: text(row.name, 60), url: safeLink(row.url), status: text(row.status, 20), note: text(row.note, 240) })),
    manual: (value.manual ?? []).map(row => ({ name: text(row.name, 60), url: linkOrPlain(row.url), why: text(row.why, 80) })).filter(row => row.url),
    remarks: (value.remarks ?? []).map(line => text(line, 300)),
  };
}

// Some organisations' own sites are http only; they are still their official pages.
function linkOrPlain(value) {
  try {
    const url = new URL(String(value ?? ''));
    return ['https:', 'http:'].includes(url.protocol) && !url.username && !url.password ? url.href : '';
  } catch { return ''; }
}

export async function loadReport(fetcher = fetch, timeoutMs = 12000) {
  const read = async (url, credentials) => {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await fetcher(url, { cache: 'no-cache', credentials, referrerPolicy: 'no-referrer', signal: controller.signal });
      if (!response.ok) throw new Error('報告未能載入');
      return await response.json();
    } finally { clearTimeout(timer); }
  };
  try {
    const feed = await read('./feed-config.json', 'same-origin');
    const url = new URL(feed.report);
    if (url.protocol !== 'https:' || url.hostname !== 'raw.githubusercontent.com' || url.username || url.password) throw new Error('報告來源未能確認');
    return validReport(await read(url.href, 'omit'));
  } catch {
    try { return validReport(await read('./data/report.json', 'same-origin')); } catch { return null; }
  }
}

const weekdays = '日一二三四五六';
export function dayLabel(dateKey) {
  const [year, month, day] = dateKey.split('-').map(Number);
  return `${month}月${day}日 星期${weekdays[new Date(Date.UTC(year, month - 1, day)).getUTCDay()]}`;
}

export function daysBetween(fromKey, toKey) {
  return Math.round((Date.parse(toKey + 'T00:00:00Z') - Date.parse(fromKey + 'T00:00:00Z')) / 86400000);
}

// What to print in the margin beside a post: its closing date, and whether it is near.
export function deadlineLabel(deadline, todayKey) {
  if (!deadline) return { text: '未列截止日', near: false, past: false };
  const left = daysBetween(todayKey, deadline);
  const [, month, day] = deadline.split('-').map(Number);
  const when = left === 0 ? '今日截止' : left === 1 ? '聽日截止' : `${month}月${day}日截止`;
  return { text: when, near: left >= 0 && left <= 3, past: left < 0 };
}

export function reportFreshness(report, todayKey) {
  if (!report) return { state: 'missing', text: '今日嘅報告未出。可以先睇「全部職位」。' };
  const age = daysBetween(report.date, todayKey);
  if (age <= 0) return { state: 'today', text: '' };
  return { state: 'old', text: `今日嘅報告未出，以下係 ${dayLabel(report.date)} 嗰份${age > 2 ? '，內容可能已經過時' : ''}。` };
}

// '12月22日刊登' when the advert gives its own date; '12月24日首次見到' when all that is known is the day the radar first found it.
export function listedLabel(item) {
  if (!item?.listed) return '';
  const [, month, date] = item.listed.split('-').map(Number);
  // An older report does not say which kind of date it holds; then no claim is made about it.
  return `${month}月${date}日${{ posted: '刊登', seen: '首次見到' }[item.listedBasis] ?? '出現'}`;
}

// A post an earlier report already showed: back because it closes soon, and marked so it is not taken for new.
export function reportedLabel(item) {
  if (!item?.reportedOn) return '';
  const [, month, date] = item.reportedOn.split('-').map(Number);
  return `${month}月${date}日報過`;
}
