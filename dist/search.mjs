export function normalize(value) {
  return String(value ?? '').normalize('NFKC').toLowerCase()
    .replace(/[‐‑‒–—−]/g, '-').replace(/\bpart[\s-]*time\b/g, 'parttime')
    .replace(/\bfull[\s-]*time\b/g, 'fulltime').replace(/\b(lecturer|tutor|instructor|teacher|fellow)s\b/g, '$1')
    .replace(/\s+/g, ' ').trim();
}

export function includesTerm(text, term) {
  const value = normalize(term);
  if (!value) return false;
  let pattern = value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  if (/^[a-z0-9]/.test(value)) pattern = '(?<![a-z0-9])' + pattern;
  if (/[a-z0-9]$/.test(value)) pattern += '(?![a-z0-9])';
  return new RegExp(pattern, 'u').test(normalize(text));
}

export function parseQuery(query) {
  const positive = [], negative = [];
  let buffer = '', quoted = false;
  function flush() {
    const term = buffer.trim();
    if (term.startsWith('-') && term.length > 1) negative.push(term.slice(1));
    else if (term && term !== '-') positive.push(term);
    buffer = '';
  }
  for (const character of String(query).slice(0, 500)) {
    if (character === '"') quoted = !quoted;
    else if (!quoted && /[\s,，]/.test(character)) flush();
    else buffer += character;
  }
  flush();
  return { positive, negative, unclosedQuote: quoted };
}

export function dayKey(value) {
  if (!value) return '';
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return value;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  return new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Hong_Kong', year: 'numeric', month: '2-digit', day: '2-digit' }).format(date);
}

export function effectiveStatus(job, today = dayKey(new Date().toISOString())) {
  if (job.deadline_type === 'closing' && job.deadline && job.deadline < today) return 'closed';
  return job.status;
}

export function dateFor(job, basis) {
  if (basis === 'first_seen') return dayKey(job.first_seen);
  if (basis === 'deadline') return job.deadline_type === 'closing' ? job.deadline ?? '' : '';
  return job.posted_date || dayKey(job.first_seen);
}

export function validRecentDays(value) {
  return ['3', '7', '14', '30', 'all'].includes(String(value)) ? String(value) : '30';
}

export const scopes = ['fit', 'social-work', 'all'];
export function validScope(value) {
  return scopes.includes(value) ? value : 'all';
}

export function recentCutoff(today = dayKey(new Date().toISOString()), days = '7') {
  const range = validRecentDays(days);
  if (range === 'all') return '';
  const target = new Date(today + 'T00:00:00Z');
  // Include today: the last seven Hong Kong calendar dates start six days ago.
  target.setUTCDate(target.getUTCDate() - Number(range) + 1);
  return target.toISOString().slice(0, 10);
}

export function isRecent(job, today = dayKey(new Date().toISOString()), days = '7') {
  if (validRecentDays(days) === 'all') return true;
  const date = dateFor(job, 'effective');
  return !!date && date >= recentCutoff(today, days) && date <= today;
}

export function keywordTerms(value) {
  return String(value ?? '').slice(0, 5000).split(/[,，\n]/u)
    .map(term => term.trim().replace(/^"(.*)"$/, '$1').trim()).filter(Boolean);
}

export function defaultCriteria(dataset) {
  return {
    query:'', exclude:'', mode:'AND',
    presetEnabled:true,
    // Which posts the preset keeps: 'fit' is the monitor's own verdict (a
    // social-work post at the wanted level, within the wanted years, not a
    // senior grade), 'social-work' every social-work post, 'all' everything.
    // The keyword groups stay empty by default and only narrow further.
    scope:'fit',
    subjectKeywords:'',
    roleKeywords:'',
    presetExcludeKeywords:'',
    partTimeOnly:false, institutions:dataset.sources.map(source => source.id),
    status:'open', recentDays:'30', dateBasis:'effective', from:'', to:'', sort:'newest'
  };
}

export function restoreCriteria(value, dataset) {
  const defaults = defaultCriteria(dataset);
  const result = {...defaults, ...value};
  result.recentDays = validRecentDays(value.recentDays);
  // A search saved before scopes existed was a keyword search over every post.
  result.scope = Object.hasOwn(value, 'scope') ? validScope(value.scope) : 'all';
  // Keep explicit dates in old saved searches usable after the shorter default.
  if (!Object.hasOwn(value, 'recentDays') && (value.from || value.to)) result.recentDays = 'all';
  const oldRoles = 'lecturer, tutor, instructor, teacher, teaching fellow, 講師, 導師, 教師';
  if (normalize(value.roleKeywords) === normalize(oldRoles)) result.roleKeywords = defaults.roleKeywords;
  const hasGroups = Object.hasOwn(value, 'subjectKeywords') || Object.hasOwn(value, 'roleKeywords');
  // Existing separate fields, including deliberately empty ones, take priority.
  // Merged custom searches have lost their original groups. Keep their exact
  // input for review rather than silently discarding it or rewriting storage.
  if (!hasGroups && Object.hasOwn(value, 'presetKeywords')) {
    const terms = keywordTerms(value.presetKeywords);
    const roleTerms = new Set(keywordTerms(defaults.roleKeywords).map(normalize));
    const roles = terms.filter(term => roleTerms.has(normalize(term)));
    const subjects = terms.filter(term => !roleTerms.has(normalize(term)));
    result.subjectKeywords = terms.length ? subjects.join(', ') || defaults.subjectKeywords : '';
    result.roleKeywords = terms.length ? roles.join(', ') || defaults.roleKeywords : '';
    result.legacyMergedPreset = {keywords:String(value.presetKeywords ?? ''), mode:value.presetMode === 'AND' ? 'AND' : 'OR'};
  } else if (!hasGroups && !Object.hasOwn(value, 'presetEnabled') && value.relevantOnly === false) {
    result.presetEnabled = false;
  }
  delete result.presetKeywords;
  delete result.presetMode;
  delete result.relevantOnly;
  result.institutions = result.institutions.filter(id => dataset.sources.some(source => source.id === id));
  return result;
}

function subjectText(job) {
  const lines = String(job.description ?? '').split('\n').flatMap(line => {
    if (/equal opportunit|committed to equality|code of conduct|ethical conduct|professional integrity/i.test(line)) return [];
    line = line.replace(/(?:doctor|master) of philosophy|teaching philosophy|personal philosophy/gi, '');
    if (/(applicants?|candidates?).{0,90}(?:possess|have|demonstrate)|具備.{0,30}能力/i.test(line) && !/teach|course|curriculum|授課|教授/i.test(line)) {
      line = line.replace(/critical thinking|批判思考|批判性思維/gi, '');
    }
    return [line];
  });
  return [job.title, job.department, ...lines].join('\n');
}

const employmentWords = { 'part-time': 'parttime 兼職', hourly: 'hourly 時薪 兼職 parttime', mixed: 'fulltime parttime 全職 兼職', 'full-time': 'fulltime 全職', unknown: '' };
export function searchText(job) {
  return [job.title, job.department, job.description, job.role, employmentWords[job.employment_type], ...(job.subjects ?? []).map(s => s.label + ' ' + s.id)].join('\n');
}

export function filterJobs(jobs, criteria, today = dayKey(new Date().toISOString())) {
  const query = parseQuery(criteria.query ?? '');
  const extra = parseQuery(criteria.exclude ?? '');
  const presetNegative = criteria.presetEnabled ? keywordTerms(criteria.presetExcludeKeywords) : [];
  const negative = [...query.negative, ...extra.positive, ...extra.negative, ...presetNegative];
  const selected = new Set(criteria.institutions ?? []);
  const subjects = keywordTerms(criteria.subjectKeywords);
  const roles = keywordTerms(criteria.roleKeywords);
  const result = jobs.filter(job => {
    if (!isRecent(job, today, criteria.recentDays)) return false;
    if (!selected.has(job.source_id)) return false;
    if (criteria.presetEnabled) {
      const scope = validScope(criteria.scope);
      if (scope === 'fit' && job.matches !== true) return false;
      if (scope === 'social-work' && job.role !== 'social-worker') return false;
      if (criteria.partTimeOnly && !['part-time', 'hourly', 'mixed'].includes(job.employment_type)) return false;
      if (roles.length && !roles.some(term => includesTerm(job.title, term))) return false;
      if (subjects.length) {
        const text = subjectText(job);
        if (!subjects.some(term => includesTerm(text, term))) return false;
      }
    }
    if (criteria.status !== 'all' && effectiveStatus(job, today) !== criteria.status) return false;
    const date = dateFor(job, criteria.dateBasis);
    if (criteria.from && (!date || date < criteria.from)) return false;
    if (criteria.to && (!date || date > criteria.to)) return false;
    const text = searchText(job);
    if (negative.some(term => includesTerm(text, term))) return false;
    return query.positive.length === 0 || (criteria.mode === 'OR'
      ? query.positive.some(term => includesTerm(text, term))
      : query.positive.every(term => includesTerm(text, term)));
  });
  return result.sort((a, b) => {
    if (criteria.sort === 'score' && a.score !== b.score) return b.score - a.score;
    if (criteria.sort === 'institution') {
      const name = a.institution.localeCompare(b.institution, 'zh-Hant');
      if (name) return name;
    }
    const basis = criteria.sort === 'deadline' ? 'deadline' : criteria.dateBasis;
    const av = dateFor(a, basis), bv = dateFor(b, basis);
    if (!av && bv) return 1;
    if (av && !bv) return -1;
    const ascending = criteria.sort === 'oldest' || criteria.sort === 'deadline';
    return (ascending ? av.localeCompare(bv) : bv.localeCompare(av)) || a.title.localeCompare(b.title);
  });
}

export function csvCell(value) {
  let text = String(value ?? '');
  if (/^[\s]*[=+@-]/.test(text) || /^[\t\r]/.test(text)) text = "'" + text;
  return '"' + text.replace(/"/g, '""') + '"';
}
