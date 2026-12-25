"""Deterministic matching: evidence, not a prediction of employability."""
from __future__ import annotations

import re
import unicodedata


def normalize(value: str) -> str:
    value = unicodedata.normalize('NFKC', str(value or '')).lower()
    value = re.sub(r'[‐‑‒–—−]', '-', value)
    value = re.sub(r'\bpart[\s-]*time\b', 'parttime', value)
    value = re.sub(r'\bfull[\s-]*time\b', 'fulltime', value)
    return re.sub(r'\s+', ' ', value).strip()


def contains(text: str, term: str) -> bool:
    haystack, needle = normalize(text), normalize(term)
    if not needle:
        return False
    # English tokens have boundaries; AI must not match "chair".
    pattern = re.escape(needle)
    if re.match(r'[a-z0-9]', needle):
        pattern = r'(?<![a-z0-9])' + pattern
    if re.search(r'[a-z0-9]$', needle):
        pattern += r'(?![a-z0-9])'
    return re.search(pattern, haystack) is not None


def role_of(title: str) -> str:
    value = normalize(title)
    # Adjunct Faculty is an explicit teaching appointment; do not treat every
    # adjunct research / advisory title as a lecturer.
    if re.search(r'\badjunct (?:teaching )?faculty\b', value):
        return 'lecturer'
    # Teaching appointments only; a Teaching Assistant / Practice Supervisor is
    # a different role. "Tutorship" is HKMU's part-time tutor title.
    for role, pattern in [('lecturer', r'\b(lecturers?|teachers?|teaching (?:fellows?|staff|associates?|consultants?)|professors? of teaching)\b|講師|教師'),
                          ('tutor', r'\b(tutors?|tutorships?)\b|導師'),
                          ('instructor', r'\binstructors?\b|導師|教導員')]:
        if re.search(pattern, value):
            return role
    return 'other'


def employment_of(title: str, explicit: str = '', body: str = '') -> str:
    employment_title = re.split(r'\bfor\b|\bto teach\b', title, maxsplit=1, flags=re.I)[0]
    primary = normalize(employment_title + ' ' + explicit)
    primary = re.sub(r'fulltime (?:(?:day[- ]?)?(?:degree|subdegree|sub-degree|diploma) )?(?:programmes?|programs?|courses?|students?)', '', primary)
    part = 'parttime' in primary or '兼職' in primary or '兼任' in primary
    full = 'fulltime' in primary or '全職' in primary
    if part:
        return 'mixed' if full else 'part-time'
    if re.search(r'hourly[ -]?(paid|rate)|時薪', primary):
        return 'hourly'
    if full:
        return 'full-time'
    # Only direct employment statements, not a part-time course description.
    body = normalize(body)
    if re.search(r'(recruiting|appoint(?:ment|ed)?|employ(?:ed|ment)?).{0,60}(parttime (lecturer|instructor|tutor|teacher)|on a parttime basis)', body):
        return 'part-time'
    if re.search(r'(salary|remuneration).{0,60}hourly rate', body):
        return 'hourly'
    return 'unknown'


def subject_text(job: dict) -> str:
    # Adapters remove navigation and faculty boilerplate. Qualifications are
    # searchable but must not turn a generic PhD / thinking skill into a subject.
    text = job.get('match_text', '') or job.get('description', '')
    lines = []
    for line in text.splitlines():
        if re.search(r'equal opportunit|committed to equality|code of conduct|ethical conduct|professional integrity', line, re.I):
            continue
        if re.search(r'(?:doctor|master) of philosophy|teaching philosophy|personal philosophy', line, re.I):
            line = re.sub(r'(?:doctor|master) of philosophy|teaching philosophy|personal philosophy', '', line, flags=re.I)
        if re.search(r'(applicants?|candidates?).{0,90}(?:possess|have|demonstrate)|具備.{0,30}能力', line, re.I) and not re.search(r'teach|course|curriculum|授課|教授', line, re.I):
            line = re.sub(r'critical thinking|批判思考|批判性思維', '', line, flags=re.I)
        lines.append(line)
    return job['title'] + '\n' + job.get('department', '') + '\n' + '\n'.join(lines)


def evaluate(job: dict, prefs: dict) -> dict:
    if prefs.get('profile') == 'welfare':
        return evaluate_welfare(job, prefs)
    searchable = subject_text(job)
    evidence, tags = [], []
    score = 0
    for subject in prefs['subjects']:
        hits = [term for term in subject['terms'] if contains(searchable, term)]
        if not hits:
            continue
        tags.append({'id': subject['id'], 'label': subject['label']})
        score = max(score, subject['weight'])
        lines = [line.strip() for line in searchable.splitlines() if any(contains(line, hit) for hit in hits)]
        evidence.append({'subject': subject['label'], 'terms': hits, 'snippet': (lines[0] if lines else hits[0])[:300]})
    rule = prefs['notifications']
    role = role_of(job['title'])
    employment = job.get('employment_type', 'unknown')
    is_pt = employment in ('part-time', 'hourly', 'mixed')
    if tags and is_pt and role in rule['roles']:
        score = min(100, score + 20)
    else:
        score = min(score, 50)
    searchable_all = ' '.join(str(job.get(k, '')) for k in ('title', 'department', 'description'))
    excluded = any(contains(searchable_all, term) for term in rule.get('exclude', []))
    institution_ok = not rule.get('institutions') or job['source_id'] in rule['institutions']
    matches = bool(tags and score >= rule['min_score'] and role in rule['roles'] and
                   (is_pt or not rule['require_part_time']) and not excluded and institution_ok)
    # 'title' when the site gives only a list row: the subject evidence came
    # from the advertised title / department, not from the advertisement text.
    basis = 'detail' if (job.get('match_text') or job.get('description')) else 'title'
    return {'role': role, 'subjects': tags, 'score': score, 'evidence': evidence, 'matches': matches,
            'match_basis': basis}


# ---- Social-welfare edition -------------------------------------------------
# Agencies name their grades differently (ASWO, SW I, SW3, 社會工作員), so the
# level is read from the stated qualification, never from the job title alone.
SOCIAL_WORK_TITLE = re.compile(r'社工|社會工作|social\s*work|\baswo\b|\bswa\b|\brsw\b', re.I)
DEGREE = re.compile(r'社會工作(?:學)?(?:學士)?學位|社會工作(?:學)?學士|社工(?:學)?(?:學士)?學位|社工(?:學)?學士|學位社工|(?:degree|bachelor)[^.\n;]{0,40}social work|'
                    r'social work[^.\n;]{0,25}degree|\baswo\b|助理社會工作主任', re.I)
DIPLOMA = re.compile(r'社會工作[^，。；\n]{0,8}文憑|社工[^，。；\n]{0,4}文憑|文憑社工|副學士|高級文憑|(?:diploma|associate degree)[^.\n;]{0,40}social work|'
                     r'social work[^.\n;]{0,25}(?:diploma|associate degree)|\bswa\b|社會工作助理', re.I)
# A number of years, then 'experience' in the same clause. The services the
# experience must be in can be a long list ('最少2年青少年服務、學校服務、輔導…經驗').
# A year in a date ('2027年8月31日') or the length of a contract is not a number of years.
YEARS_OF_EXPERIENCE = re.compile(r'(?<![\d零〇一二三四五六七八九十])([一二兩三四五六七八九十]|\d{1,2})\s*年(?!\s*[\d一二三四五六七八九十]{1,2}\s*月)(?!\s*(?:合約|制|期|級))'
                                 r'[^，。；\n]{0,40}?經驗|(\d{1,2})\s*\+?\s*years?[^.;\n]{0,40}?experience|'
                                 r'experience[^.;\n]{0,25}?(\d{1,2})\s*\+?\s*years?', re.I)
PREFERRED = re.compile(r'優先|為佳|更佳|preferred|preferably|preferable|advantage|an asset', re.I)
MANDATORY = re.compile(r'最少|至少|不少於|須具|必須具|at least|minimum|must have', re.I)
CHINESE_DIGITS = {'一': 1, '二': 2, '兩': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9, '十': 10}


def years_in(fragment: str) -> list[int]:
    found = []
    for match in YEARS_OF_EXPERIENCE.finditer(fragment):
        token = next(group for group in match.groups() if group)
        found.append(CHINESE_DIGITS.get(token) or int(token))
    return found


ALTERNATIVE = re.compile(r'或(?=[^，。；]{0,6}(?:持|擁有|具認可|社會工作|社工))|\bor\b(?=[^.;]{0,30}(?:diploma|degree|social work))', re.I)
NOT_A_SOCIAL_WORK_DIPLOMA = re.compile(r'中學文憑(?:考試)?|diploma of secondary education|hkdse', re.I)
# What makes a post a social-work post when its title does not say so: the
# applicant must be a registered social worker, or must hold a social-work
# qualification and no other subject would do.
REGISTERED = re.compile(r'註冊社工|註冊社會工作(?:者|員)|registered social workers?|\brsw\b', re.I)
SOMEONE_ELSE = re.compile(r'(?:交由|轉介(?:予|給|至)?|協助|配合|督導下|supervision of(?: a| the)?|refer(?:red)? to(?: a| the)?|assist(?:ing)?(?: a| the)?)\s*$', re.I)
SOCIAL_WORK_QUALIFICATION = re.compile(r'社會工作[^,。;\n]{0,8}(?:學位|文憑|學士)|社工[^,。;\n]{0,4}(?:學位|文憑|學士)|'
                                       r'(?:degree|diploma|bachelor)[^.\n;]{0,40}social work|social work[^.\n;]{0,25}(?:degree|diploma)', re.I)
ANY_RELATED_SUBJECT = re.compile(r'(?:related|relevant) (?:discipline|field|subject|area|stud)|相關(?:學科|科目|學系|範疇|專業|學位|學歷)|其他相關', re.I)
SUBJECT_LIST = re.compile(r'social work\s*(?:,|/|\bor\b)\s*(?!(?:Diploma|Higher|Associate|Degree|Bachelor|Master|Post|Registered|RSW)\b)[A-Z][a-z]+|'
                          r'[A-Z][a-z]+\s*(?:,|/|\bor\b)\s*social work|'
                          r'社會工作\s*[、/或及]\s*(?!文憑|學位|學士|副學士|高級文憑|同等)[\u4e00-\u9fff]{2}|[\u4e00-\u9fff]{2}\s*[、/]\s*社會工作')


def qualification_text(job: dict) -> str:
    text = unicodedata.normalize('NFKC', job['title'] + '\n' + (job.get('match_text') or job.get('description') or ''))
    text = NOT_A_SOCIAL_WORK_DIPLOMA.sub('', text)
    return re.sub(r'或以上|或同等學歷|或同等|or above|or equivalent', '', text, flags=re.I)


def only_preferred(clause: str) -> bool:
    return bool(PREFERRED.search(clause) and not MANDATORY.search(clause))


def clause_at(sentence: str, position: int) -> str:
    start = max(sentence.rfind(',', 0, position), sentence.rfind('、', 0, position)) + 1
    ends = [found for found in (sentence.find(',', position), sentence.find('、', position)) if found != -1]
    return sentence[start:min(ends) if ends else len(sentence)]


def requires_social_work(text: str) -> bool:
    """True when the advertisement asks the applicant for social-work
    registration, or for a social-work qualification specifically. A degree in
    'Social Science, Psychology, Social Work or related discipline', a
    qualification that is only preferred, and a mention of the registered
    social worker someone else is, do not make a social-work post."""
    for sentence in re.split(r'[。;\n]|\.\s', text):
        for hit in REGISTERED.finditer(sentence):
            if not SOMEONE_ELSE.search(sentence[:hit.start()]) and not only_preferred(clause_at(sentence, hit.start())):
                return True
        hit = SOCIAL_WORK_QUALIFICATION.search(sentence)
        if hit and not ANY_RELATED_SUBJECT.search(sentence) and not SUBJECT_LIST.search(sentence) \
                and not only_preferred(clause_at(sentence, hit.start())):
            return True
    return False


def stated_years(fragment: str) -> int:
    return max((n for clause in re.split(r'[，,]', fragment)
                if not (PREFERRED.search(clause) and not MANDATORY.search(clause)) for n in years_in(clause)), default=0)


def required_years(text: str, level: str) -> int:
    """Years a holder of `level` must have. Experience that is only preferred
    is not a requirement, and 'degree, or diploma with N years' asks nothing
    of the degree holder."""
    needed = 0
    for sentence in re.split(r'[。；;\n]', text):
        if not re.search(r'經驗|experience', sentence, re.I):
            continue
        parts = ALTERNATIVE.split(sentence)
        degree_parts = [part for part in parts if DEGREE.search(part)]
        diploma_parts = [part for part in parts if DIPLOMA.search(part) and not DEGREE.search(part)]
        if not degree_parts and not diploma_parts:
            options = [sentence]
        else:
            options = degree_parts if level == 'degree' else (diploma_parts or degree_parts)
            if not options:
                continue  # the sentence only concerns holders of the other qualification
        needed = max(needed, min(stated_years(option) for option in options))
    return needed


def evaluate_welfare(job: dict, prefs: dict) -> dict:
    body = job.get('match_text') or job.get('description') or ''
    text = qualification_text(job)
    rule = prefs.get('welfare', {})
    is_social_work = bool(SOCIAL_WORK_TITLE.search(job['title']) or requires_social_work(text))
    degree, diploma = DEGREE.search(text), DIPLOMA.search(text)
    if degree and diploma:
        # 'Diploma with N years, or degree' is a degree-level post; 'diploma or above' is not.
        level = 'degree' if required_years(text, 'diploma') > required_years(text, 'degree') else 'diploma'
    else:
        level = 'degree' if degree else ('diploma' if diploma else 'unknown')
    years = required_years(text, level) if body else None
    tags, evidence = [], []
    if is_social_work:
        label = {'degree': '學位級', 'diploma': '文憑或以上', 'unknown': '學歷要求未列'}[level]
        tags.append({'id': 'level-' + level, 'label': label})
        hit = degree if level == 'degree' else (diploma or degree)
        if hit:
            line = next((l.strip() for l in text.splitlines() if hit.group(0) in l), hit.group(0))
            evidence.append({'subject': label, 'terms': [hit.group(0)], 'snippet': line[:300]})
        if years is not None:
            tags.append({'id': 'years-%d' % min(years, 5), 'label': '冇年資要求' if not years else f'要 {years} 年經驗'})
        searchable = job['title'] + '\n' + job.get('department', '') + '\n' + body
        for subject in rule.get('service_areas', []):
            if any(contains(searchable, term) for term in subject['terms']):
                tags.append({'id': subject['id'], 'label': subject['label']})
    senior = bool(rule.get('senior_titles') and re.search(rule['senior_titles'], job['title'], re.I))
    if is_social_work and senior:
        tags.append({'id': 'senior', 'label': '管理／督導職級'})
    fits = (is_social_work and not senior and level in rule.get('levels', ['degree'])
            and (years or 0) <= int(rule.get('max_required_years', 2)))
    # Settings the applicant would rather avoid: still a fit, but marked and ranked lower.
    avoided = [item for item in rule.get('less_preferred', []) if is_social_work and (
        re.search(item['title'], job['title'], re.I) or (item.get('text') and re.search(item['text'], job['title'] + '\n' + body, re.I))
        # An organisation whose whole work is one such setting: its adverts seldom spell the setting out.
        or (item.get('institution') and re.search(item['institution'], job.get('institution') or '')))]
    for item in avoided:
        tags.append({'id': 'less-' + item['id'], 'label': '非首選：' + item['label']})
    excluded = any(contains(text, term) for term in prefs.get('notifications', {}).get('exclude', []))
    score = 0 if not is_social_work else ((70 if avoided else 90) if fits else {'degree': 60, 'diploma': 45, 'unknown': 30}[level])
    return {'role': 'social-worker' if is_social_work else 'other', 'subjects': tags, 'score': score, 'evidence': evidence,
            'matches': bool(fits and not excluded), 'match_basis': 'detail' if body else 'title',
            'level': level if is_social_work else None, 'required_years': years if is_social_work else None}
