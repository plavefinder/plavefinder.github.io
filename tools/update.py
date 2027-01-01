"""PLAVE Live Finder 자동 업데이트 (GitHub Actions에서 매일 실행)

- 교정본(final)이고 방송이 끝난 지 WAIT_DAYS일이 지난 새 방송을 추가한다. 장면 설명(tools/episodes)을 먼저 올린 방송은 교정본이면 바로 추가한다.
- 이미 넣은 방송도 LiveCap에서 자막이 바뀌면 다시 받는다.
- 페이지는 data/manifest.json만 먼저 받고, 자막은 검색할 때 받는다. 바뀌지 않은 파일은 다시 받지 않는다.
- 중간에 문제가 생기면 파일을 바꾸지 않고 멈춘다.
"""
import difflib
import collections, datetime, hashlib, json, math, os, re, subprocess, sys, time, urllib.parse, urllib.request
from pathlib import Path

WAIT_DAYS = 3               # 방송이 끝나고 며칠 뒤에 넣을지. 여기서만 바꾼다(update.yml의 WAIT_DAYS는 쓰지 않는다)
MAX_REFRESH = 30            # 한 번에 다시 받을 기존 방송 수
FILE_LIMIT = 1_200_000      # 자막 파일 하나의 크기. 작을수록 방문자가 다시 받는 양이 줄어든다
API = 'https://livecap-relay-prod.development-c6b.workers.dev'
ROOT = Path(__file__).resolve().parent.parent
DATA, TOOLS = ROOT / 'data', ROOT / 'tools'
KST = datetime.timezone(datetime.timedelta(hours=9))
sys.path.insert(0, str(TOOLS))
from topics import MEMES, T

read = lambda p: json.loads(p.read_text('utf-8'))
dump = lambda o: json.dumps(o, ensure_ascii=False, separators=(',', ':'))
lines = lambda rows: '[\n' + ',\n'.join(map(dump, rows)) + '\n]'


def get(path, **params):
    url = f'{API}{path}?{urllib.parse.urlencode(params)}'
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'plave-live-finder/1.0 (+https://plavefinder.github.io)'})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except Exception as e:
            error = e
            time.sleep(5 * (attempt + 1))
    raise error


def listing():
    items, cursor = [], None
    for _ in range(20):
        page = get('/vod/list', ip='plave', limit=500, **({'cursor': cursor} if cursor else {}))
        items += page['items']
        cursor = page.get('cursor') or page.get('next_cursor')
        if not cursor:
            return [i for i in items if i['visible'] and i['privacy'] == 'public']
    raise ValueError('방송 목록이 끝나지 않음')


def fetch_video(item):
    """LiveCap 자막 → 페이지 형식"""
    sid = item['stream']
    meta = get('/vod', stream=sid)
    ko = meta['langs']['ko']
    cap = get('/vod/captions', stream=sid, lang='ko', ver=ko['ver'])
    if cap['stream'] != sid or cap['lang'] != 'ko' or len(cap['rows']) != ko['rows']:
        raise ValueError('자막 줄 수가 맞지 않음')
    shift = (meta.get('vod_offset_ms') or 0) - cap['marker_ms']
    rows = sorted(((max(0, (r[4] + shift) // 1000), r[3], ' '.join(r[6].split())) for r in cap['rows']), key=lambda r: r[0])
    rows = [r for r in rows if r[2]]
    if len(rows) < 50:
        raise ValueError('자막이 너무 짧음')
    prev, steps = 0, []
    for t, _, _ in rows:
        steps.append(t - prev)
        prev = t
    return {'id': sid, 'title': item['title'], 'date': str(datetime.datetime.fromtimestamp(item['started_at_ms'] / 1000, KST).date()),
            'yt': item['yt_video_id'], 'd': steps, 's': ''.join(str(r[1]) if 0 <= r[1] <= 9 else '0' for r in rows), 'x': '\n'.join(r[2] for r in rows)}


def times(v):
    t, out = 0, []
    for d in v['d']:
        t += d
        out.append(t)
    return out


# ---- 장면 키워드 ----
class Keywords:
    def __init__(self):
        from kiwipiepy import Kiwi
        w = read(TOOLS / 'words.json')
        self.stop, self.en, self.model = set(w['stop']), set(w['en']), read(TOOLS / 'model.json')
        self.df = collections.Counter(self.model['df'])
        self.kiwi = Kiwi(num_workers=1)
        for u in w['user']:
            self.kiwi.add_user_word(u, 'NNP', 3)

    def ok(self, w):
        return (w not in self.stop and w not in self.en and 2 <= len(w) <= 12 and 4 <= self.df[w] <= self.model['blocks'] * .016
                and not re.fullmatch(r'[0-9.]+|[a-z]{1,2}|(.)\1+', w) and not re.search(r'(예준|노아|밤비|은호|하민)(이|형|씨|님|이형)?$', w))

    def nouns(self, text):
        out, prev = [], None
        for x in self.kiwi.tokenize(text):
            if x.tag in ('NNG', 'NNP', 'SL', 'XPN', 'XSN', 'XR'):
                if prev and prev[1] == x.start and x.tag != 'SL':
                    prev = out[-1] = [prev[0] + x.form, x.end]
                else:
                    prev = [x.form, x.end]
                    out.append(prev)
            else:
                prev = None
        return [a[0].lower() for a in out if len(a[0]) > 1]

    def run(self, v, new):
        t, l, s, blocks = times(v), v['x'].split('\n'), 0, []
        for i in range(1, len(t) + 1):
            if i == len(t) or t[i] - t[s] >= 14 or t[i] - t[i - 1] > 6:
                blocks.append((s, i, self.nouns(' . '.join(l[s:i]))))
                s = i
        if new:
            self.model['blocks'] += len(blocks)
            for b in blocks:
                self.df.update(set(b[2]))
        N = self.model['blocks']
        bl = [(a, b, [w for w in ws if self.ok(w)]) for a, b, ws in blocks]
        idf = {w: math.log(N / self.df[w]) for b in bl for w in b[2]}

        def vec(xs):
            return {w: (1 + math.log(k)) * idf[w] for w, k in collections.Counter(w for x in xs for w in x[2]).items()}

        def cos(p, q):
            if not p or not q:
                return 0
            return sum(x * q[w] for w, x in p.items() if w in q) / math.sqrt(sum(x * x for x in p.values()) * sum(x * x for x in q.values()))

        n = len(bl)
        sim = [0] + [cos(vec(bl[max(0, i - 4):i]), vec(bl[i:i + 4])) for i in range(1, n)]
        a, out = 0, []
        while a < n:
            b = n if n - a <= 6 else min(range(a + 3, min(a + 11, n - 1)), key=lambda j: sim[j] + abs(j - a - 6) * .012 - min(.3, max(0, t[bl[j][0]] - t[bl[j - 1][1] - 1] - 5) / 40))
            c = collections.Counter(w for x in bl[a:b] for w in x[2])
            seen = collections.Counter(w for x in bl[a:b] for w in set(x[2]))
            kw = []
            for score, w in sorted((((1 + math.log(k)) * idf[w] * (1 if seen[w] > 1 else .72 if k > 1 else .5), w) for w, k in c.items()), reverse=True):
                if score < 7 or len(kw) >= 5:
                    break
                if not any(w in z or z in w for z in kw):
                    kw.append(w)
            if kw:
                out.append([bl[a][0], bl[b - 1][1] - 1, ' '.join(kw)])
            a = b
        v['k'] = out

    def save(self):
        self.model['df'] = {w: n for w, n in sorted(self.df.items()) if n > 1}
        return json.dumps(self.model, ensure_ascii=False, indent=0)


# ---- 주제 ----
NARRATIVE = re.compile(r'(었는데|았는데|했는데|더라|었거든|았거든|했거든|그때|예전에|옛날에|었어요|았어요|했어요|었습니다|했었|적이있|썰)')
ORDER = ['멤버 이야기', '플리와 함께', '활동 비하인드', '일상', '음식', '여행·나들이', '놀이']


MEMBERS = {'예준': r'yejun|예준', '노아': r'noah|noha|노아', '밤비': r'bamb[iy]|밤비|봉구', '은호': r'eunho|은호', '하민': r'hamin|하민'}
CREDIT = re.compile(r'cover|커버|\bwith\b|ver\b', re.I)
SUNG = r'(가|이|의|님)?(직접)?(부른|불렀|불러|커버|노래(?!방|자랑)|보컬곡)'


def song_topics(V):
    """자막에 '(EUNHO COVER)'처럼 부른 사람이 적힌 노래를 멤버별로 모은다"""
    found = {m: [] for m in MEMBERS}
    every = []
    for vi, v in enumerate(V):
        lines, seen = v['x'].split('\n'), set()
        for i, line in enumerate(lines):
            if '♪' not in line or line.count('♪') == len(line.strip()):
                continue
            # 가수 이름 자리에 멤버 혼자 있거나, 부른 사람 표시가 있는 줄만
            solo = re.match(r'\s*♪\s*(yejun|noah|bamby|eunho|hamin|예준|노아|밤비|은호|하민)\s*-', line, re.I)
            tail = solo[1] if solo else line if CREDIT.search(line) else ''
            who = [m for m, rx in MEMBERS.items() if re.search(rx, tail, re.I)]
            group = bool(re.search(r'plave cover', line, re.I))
            if not who and not group:
                continue
            title = re.sub(r'\s*\(?\s*(\(|♪\s*)?((cover|with)[. ]*)?((yejun|noah|noha|bamb[iy]|eunho|hamin|plave|예준|노아|밤비|은호|하민)[ ,&]*)+(cover|커버|ver\.?)?\s*\)?\s*l?\s*♪?.*$', '', line.strip().lstrip('♪ '), flags=re.I) if not solo else line.strip().strip('♪ ')
            title = title.strip(' ♪(') or line.strip('♪ ')
            key = re.sub(r'\W', '', title.lower())
            if key in seen:
                continue
            seen.add(key)
            label = title + (' · ' + ', '.join(who) if len(who) > 1 else '')
            for m in who:
                found[m].append([vi, i, i, 9, label])
            every.append([vi, i, i, 9, title + ' · ' + (', '.join(who) or '플레이브')])
        # 곡 이름이 자막에 없던 때의 노래 방송
        if v['date'] < '2024-12' and re.search(r'커버|노래방|노래자랑|명창|생일 기념 콘서트|노래까지', v['title']):
            who = [m for m, rx in MEMBERS.items() if re.search(rx, v['title'], re.I)]
            row = [vi, 0, 0, 1, '노래한 방송 (곡 이름은 자막에 없음)']
            for m in who:
                found[m].append(row)
            every.append(row)
    names = {'예준': '(남)?예준', '노아': '(한)?노아', '밤비': '(밤비|(채)?봉구)', '은호': '(도)?은호', '하민': '(유)?하민'}
    out = [{'name': f"{m}{'가' if m in ('노아', '밤비', '은호') else '이가'} 부른 노래", 'group': '놀이', 'rx': f'^{names[m]}(이)?{SUNG}', 'hand': True, 'song': True, 'items': rows} for m, rows in found.items()]
    out.append({'name': '멤버들이 부른 커버곡', 'group': '놀이', 'rx': '^(플레이브|멤버들?|플브)?(가|이|의)?(부른)?(커버곡|커버(노래|모음)?|노래커버)(모음|썰)?$|^(플레이브|멤버들?)(가|이)부른노래', 'hand': True, 'song': True, 'items': every})
    return out


def headed(rx, packed, raw):
    """낱말 첫머리에서 시작하는 것만 센다. '전화해서'가 '화해'로 잡히지 않게"""
    heads = None
    for m in rx.finditer(packed):
        if heads is None:
            heads, n = {0}, 0
            for w in re.split(r'\s+', raw.strip()):
                heads |= {n + k.start() for k in re.finditer(r'(?<![^\W_])[^\W_]', w)}
                n += len(w)
        if m.start() in heads:
            return True
    return False


def build_topics(V):
    TT = [times(v) for v in V]
    RAW = [v['x'].split('\n') for v in V]
    Z = [[re.sub(r'\s+', '', l).lower() if '♪' not in l else '' for l in raw] for raw in RAW]
    day = {}
    for i, v in enumerate(V):
        day.setdefault(re.search(r'\d{6}', v['id'])[0], i)

    def span(vi, i, sec):
        t, j = TT[vi], i
        while j + 1 < len(t) and j - i < 4 and t[j + 1] <= t[i] + sec:
            j += 1
        return j

    def picked(rows):
        out = []
        for d, sec, label in rows:
            vi = day.get(d)
            i = next((k for k, x in enumerate(TT[vi]) if x >= int(sec)), None) if vi is not None else None
            if i is not None:
                out.append([vi, i, span(vi, i, 10), 9, label])
        return out

    picks, topics = read(TOOLS / 'picks.json'), []
    for name, p in picks.items():
        if p.get('only'):
            topics.append({'name': name, 'group': p['group'], 'rx': p['rx'], 'hand': True, 'items': picked(p['scenes'])})
    for name, (group, strong, context) in T.items():
        if name in ('일본', '플리 선물·편지'):
            continue
        rs, rc, found = re.compile(strong), re.compile(context), []
        for vi, z in enumerate(Z):
            t, clusters = TT[vi], []
            for i, x in enumerate(z):
                if x and rs.search(x) and headed(rs, x, RAW[vi][i]):
                    if clusters and t[i] - t[clusters[-1][-1]] <= 45:
                        clusters[-1].append(i)
                    else:
                        clusters.append([i])
            for c in clusters:
                a, b = c[0], c[-1]
                while a > 0 and t[c[0]] - t[a - 1] <= 8:
                    a -= 1
                while b + 1 < len(t) and t[b + 1] - t[c[-1]] <= 25:
                    b += 1
                win = z[a:b + 1]
                ctx = len({m.group() for x in win for m in rc.finditer(x)})
                past = sum(bool(NARRATIVE.search(x)) for x in win)
                found.append((round(min(6, len(c)) * .9 + min(4, ctx) * .7 + min(5, past) * .55, 2), vi, c[0]))
        found.sort(key=lambda x: -x[0])
        items = picked(picks[name]['scenes']) if name in picks else []
        keep = max(sum(s[0] >= 3 for s in found), min(25, sum(s[0] >= 2 for s in found)))
        for score, vi, i in found[:min(keep, 150)]:
            if not any(q[0] == vi and abs(TT[vi][q[1]] - TT[vi][i]) < 90 for q in items):
                items.append([vi, i, span(vi, i, 12), min(8, round(score))])
        topics.append({'name': name, 'group': group, 'rx': strong, 'hand': False, 'items': items})
    topics += song_topics(V)
    for name, rx in MEMES.items():
        line, items = re.compile(rx), []
        for vi, z in enumerate(Z):
            last = -99
            for i, x in enumerate(z):
                if x and line.search(x) and headed(line, x, RAW[vi][i]):
                    if TT[vi][i] - last > 12:
                        items.append([vi, i, span(vi, i, 9), 9])
                    last = TT[vi][i]
        topics.append({'name': name, 'group': '놀이', 'rx': rx, 'hand': True, 'items': items})
    topics.sort(key=lambda o: ORDER.index(o['group']))
    return topics


# ---- 저장 ----
def load_files():
    """[(파일 이름, 방송 목록)], 최신 방송이 앞"""
    if (DATA / 'manifest.json').exists():
        return [(f[0], read(DATA / f[0])) for f in read(DATA / 'manifest.json')['files']], False
    videos = [v for f in read(DATA / 'index.json')['files'] for v in read(DATA / f)]      # 예전 형식
    groups, size = [[]], 0
    for v in videos:
        n = len(dump(v).encode())
        if groups[-1] and size + n > FILE_LIMIT:
            groups.append([])
            size = 0
        groups[-1].append(v)
        size += n
    return [(f'live-{len(groups) - i:03}.json', g) for i, g in enumerate(groups)], True


def episodes(V):
    """AI가 읽고 정리한 에피소드(tools/episodes/*.json)를 자막 줄에 이어 붙인다. 대사가 자막에 없으면 버린다"""
    plain, out = lambda s: re.sub(r'[^가-힣a-z0-9]', '', s.lower()), {}
    by_yt = {v['yt']: v for v in V}
    for f in sorted((TOOLS / 'episodes').glob('*.json')):
        try:
            d = read(f)
            v = by_yt.get(d['videoId'])
            if not v:
                continue
            tt, ll, rows = times(v), [plain(l) for l in v['x'].split('\n')], []
            for e in d['episodes']:
                q = plain(e['quote'])
                near = [i for i in range(len(tt)) if abs(tt[i] - e['cue']) <= 20 and ll[i] and q in ''.join(ll[i:i + 3])]
                if q and not near:      # LiveCap이 대사를 나중에 다듬은 경우: 같은 시각의 가장 비슷한 대사를 쓴다
                    close = [i for i in range(len(tt)) if abs(tt[i] - e['cue']) <= 3 and ll[i]]
                    if close:
                        near = [max(close, key=lambda i: (difflib.SequenceMatcher(None, q, ll[i]).ratio(), -abs(tt[i] - e['cue'])))]
                        print(f"대사가 바뀐 장면 {f.name} {e['start']}: 같은 시각의 대사로 이음")
                if not q or not near:
                    print(f"에피소드 건너뜀 {f.name} {e['start']}: 대사가 자막에 없음")
                    continue
                i = min(near, key=lambda i: abs(tt[i] - e['cue']))
                rows.append([e['start'], e['end'], i, e['summary'], '|'.join(e['keywords'] + e.get('queries', [])), e.get('main', []), e.get('related', [])])
            out[v['id']] = rows
        except Exception as x:
            print(f'에피소드 파일 오류 {f.name}: {x!r}')
    return out


ANY = 48      # 아무 장면이나 보기를 나눠 담는 파일 수


def more(out, book, lang):
    """입덕 추천과 아무 장면 버튼: {이름, 파일 표시}"""
    sha = lambda ns: hashlib.sha1(''.join(out[n] for n in ns).encode()).hexdigest()[:10]
    m = {}
    if out.get('cat-start.json', '[]') != '[]':
        m['start'] = [book['start']['name'][lang], sha(['cat-start.json']), len(json.loads(out['cat-start.json'])), book['start']['first']]
    if 'cat-any0.json' in out:
        m['any'] = [book['any']['name'][lang], sha([f'cat-any{n}.json' for n in range(ANY)]), ANY]
    return m


PARTS = 47    # 공유 링크로 연 장면의 설명을 나눠 담는 파일 수(index.html의 PARTS와 같아야 한다)


def shared(V, ep):
    """공유 링크용 장면 설명 {방송: [[시작, 끝, 설명]]}. 방송 날짜로 나눈다"""
    out = {n: {} for n in range(PARTS)}
    for v in V:
        out[int(v['date'].replace('-', '')) % PARTS][v['id']] = [[e[0], e[1], e[3]] for e in ep.get(v['id'], [])]
    return {f'cat-s{n}.json': dump(x) for n, x in out.items()}


def cats(V, ep):
    """첫 화면의 장면 모음(tools/cats.json). 에피소드 키워드로 자동으로 나눈다. 앞에 picks, 나머지는 방송 순서"""
    p, out = TOOLS / 'cats.json', {}
    if not p.exists():
        return [], out
    who, rows = ['예준', '노아', '밤비', '은호', '하민'], []
    for vi, v in enumerate(V):
        ks = [(e, e[4].split('|')) for e in ep.get(v['id'], [])]
        n = {}
        for _, ws in ks:
            for w in set(ws):
                n[w] = n.get(w, 0) + 1
        for e, ws in ks:
            # 띄어쓴 말은 추천 검색어라서 뺀다. 한 방송 전체에 붙은 말(생일 등)은 설명에도 나올 때만 본다
            flat = re.sub(r'\W', '', e[3])
            rows.append((vi, e, [(w, n[w] < 8 or w in flat) for w in ws if ' ' not in w]))
    out['list'], used, book = [], set(), read(p)
    for c in book['cats']:
        rx, no = re.compile(c['rx']), re.compile(c['not'] or '(?!)')
        first = {(d, t): k for k, (d, t) in enumerate(map(tuple, c['picks']))}
        mine = [[vi, e[0], times(V[vi])[e[2]], sum(1 << who.index(m) for m in e[5] if m in who), e[3]]
                for vi, e, ws in rows if (V[vi]['date'][2:].replace('-', ''), e[0]) in first or any((ok or c['key'] == 'game') and rx.search(w) and not no.search(w) for w, ok in ws)]
        rank = lambda r: first.get((V[r[0]]['date'][2:].replace('-', ''), r[1]), 999)
        mine.sort(key=rank)
        out[f"cat-{c['key']}.json"] = dump(mine)
        out['list'].append([c['key'], c['name'], len(mine), sum(rank(r) < 999 for r in mine)])
        used |= {(r[0], r[1]) for r in mine}
    row = lambda vi, e: [vi, e[0], times(V[vi])[e[2]], sum(1 << who.index(m) for m in e[5] if m in who), e[3]]
    if 'start' in book:      # 입덕 추천: 적어 둔 순서대로
        have = {(V[vi]['date'][2:].replace('-', ''), e[0]): (vi, e) for vi, e, _ in rows}
        only = book['start'].get('only', {})      # 이 모음에서만 멤버 표시를 바꿀 장면
        rows1 = [(row(*have[d, t]), only.get(f'{d}:{t}')) for d, t in book['start']['picks'] if (d, t) in have]
        out['cat-start.json'] = dump([r if w is None else [*r[:3], sum(1 << who.index(m) for m in w), r[4]] for r, w in rows1])
    if 'any' in book:        # 아무 장면: 어느 모음에도 없는 장면. 방송 번호로 고르게 나눈 파일 하나만 받는다
        part = [[] for _ in range(ANY)]
        for vi, e, _ in rows:
            if (vi, e[0]) not in used:
                part[int(hashlib.sha1(f"{V[vi]['id']}:{e[0]}".encode()).hexdigest(), 16) % ANY].append(row(vi, e))
        for n, x in enumerate(part):
            out[f'cat-any{n}.json'] = dump(x)
    return out.pop('list'), out


def words_in(name):
    """tools 폴더의 목록 파일. 빈 줄과 #으로 시작하는 설명은 건너뛴다"""
    p = TOOLS / name
    rows = p.read_text('utf-8-sig').splitlines() if p.exists() else []
    return [r.strip() for r in rows if r.strip() and not r.strip().startswith('#')]


# 'OO님'이어도 닉네임이 아니라 호칭이거나 방송에서 이야기한 사람이라 해시태그로 두는 말
TITLES = re.compile(r'.*(선생|선배|후배|대표|사장|매니저|부장|교수|박사|회장|실장|선수|기사|감독|팀장|과장|작가|배우|셰프|주임|원장|간호사|안무가|사범|관장|기자|피디|pd|mc|dj)'
                    r'|(부모|어머|아버|할머|할머니|스승|수장|고객|회원|이사|후보|이장|대장|주인|도사|성우|파티쉐|엠씨|광고주|여자친구|누나|와이프|사위|공주|왕자|손|스|주|하나|따|도련|장|별|행|명예소방관'
                    r'|플리|봉구|최봉구|칼리고|적재|폴킴|고영배|영배|아이키|김장훈|정승환|전지현|유리|최유리|윌리엄|임영웅|에스파|박재범|조지|제로|아이언맨|덤벨|부엉이|물만디|아바타|발음|바다|뚱이|세이세이|worry)')


def tidy(V):
    """해시태그에서 팬 닉네임을 뺀다. LiveCap 자막은 고치지 않는다"""
    names = {w.lower() for w in words_in('names.txt')}
    for v in V:
        raw, keep = v['x'].lower().split('\n'), []
        for a, b, kw in v['k']:
            said, left = re.sub(r'\s+', '', ' '.join(raw[a:b + 1])), []
            for w in kw.split():
                base = w[:-1] if w.endswith('님') else w
                called = base != w or said.count(w + '님') * 2 >= max(1, said.count(w))
                if base not in names and not (called and not TITLES.fullmatch(base)):
                    left.append(w)
            if left:
                keep.append([a, b, ' '.join(left)])
        v['k'] = keep


def publish(files, state, model=None):
    files = [(n, vs) for n, vs in files if vs]
    V = [v for _, vs in files for v in vs]
    tidy(V)
    if len({v['id'] for v in V}) != len(V) or any(len(v['d']) != len(v['s']) or len(v['d']) != v['x'].count('\n') + 1 for v in V):
        raise ValueError('자막 데이터가 어긋남')
    topics, text, keys = build_topics(V), {}, {}
    for t in topics:                    # 주제 화면은 자막 전체 없이도 열리게 필요한 대사만 따로 담는다
        for vi, i, j, *_ in t['items']:
            text.setdefault(vi, set()).update(range(i, j + 1))
            keys.setdefault(vi, set()).update(n for n, k in enumerate(V[vi]['k']) if k[0] <= i <= k[1])
    for vi, rows in text.items():
        tt, ll, ss = times(V[vi]), V[vi]['x'].split('\n'), V[vi]['s']
        text[vi] = [[k, tt[k], ss[k], ll[k]] for k in sorted(rows)]
        keys[vi] = [V[vi]['k'][n] for n in sorted(keys[vi])]
    out = {n: lines(vs) for n, vs in files}
    out['scenes.json'] = dump({'items': {t['name']: t['items'] for t in topics}, 'text': text, 'keys': keys})
    names = {w.lower() for w in words_in('names.txt')}
    nick = lambda w: re.sub('님$', '', w) in names or w.endswith('님') and not TITLES.fullmatch(w[:-1])
    near = {k: [w for w in ws if not nick(w)] for k, ws in read(DATA / 'related.json').items() if not nick(k)}
    out['related.json'] = dump({k: ws for k, ws in near.items() if ws})
    ep = episodes(V)
    out['episodes.json'] = dump(ep)
    groups, extra = cats(V, ep)
    out.update(extra)
    out.update(shared(V, ep))
    mark = lambda n: hashlib.sha1(out[n].encode()).hexdigest()[:10]
    tips = TOOLS / 'tips.txt'            # 첫 화면 추천어. 한 줄에 하나씩
    tips = [w.strip() for w in tips.read_text('utf-8-sig').splitlines() if w.strip()] if tips.exists() else []
    out['manifest.json'] = json.dumps({
        'tips': tips, 'cats': [[k, name['ko'], n, first, mark(f'cat-{k}.json')] for k, name, n, first in groups],
        'more': more(out, read(TOOLS / 'cats.json'), 'ko') if (TOOLS / 'cats.json').exists() else {},
        'rows': sum(len(v['d']) for v in V),
        'files': [[n, mark(n), len(vs)] for n, vs in files],
        'scenes': mark('scenes.json'), 'related': mark('related.json'), 'episodes': mark('episodes.json'),
        'topics': [{'name': t['name'], 'group': t['group'], 'rx': t['rx'], 'hand': t['hand'], **({'song': True} if t.get('song') else {}), 'n': len(t['items'])} for t in topics],
        'videos': [[v['id'], v['title'], v['date'], v['yt']] for v in V]}, ensure_ascii=False, separators=(',', ':'))
    out['state.json'] = json.dumps(state, indent=0)
    for n, body in out.items():
        path = DATA / n
        if not path.exists() or path.read_text('utf-8') != body:
            path.write_text(body, 'utf-8')
    if model:
        (TOOLS / 'model.json').write_text(model, 'utf-8')
    if 'manifest.json' in (ROOT / 'index.html').read_text('utf-8'):     # 새 페이지로 바뀐 뒤에만 예전 파일을 지운다
        for path in DATA.glob('*.json'):
            if path.name not in out:
                path.unlink()
    print(f'완료: 방송 {len(V)}개, 자막 파일 {len(files)}개')


def main():
    order, migrated = load_files()
    state = read(DATA / 'state.json')
    if '--rebuild' in sys.argv:
        return publish(order, state)
    files, names = dict(order), [n for n, _ in order]
    where = {v['id']: f for f, vs in files.items() for v in vs}
    have = len(where)
    items = listing()
    if len(items) < have * .9:
        raise ValueError(f'방송 목록이 갑자기 줄어듦 ({have} → {len(items)})')
    now, live, changed = time.time() * 1000, {i['stream']: i for i in items}, set()
    by_yt = {v['yt']: v['id'] for vs in files.values() for v in vs}

    told = {read(f).get('videoId') for f in (TOOLS / 'episodes').glob('*.json')}      # 장면 설명을 미리 올린 방송은 기다리지 않는다
    fresh, refresh = [], []
    for i in items:
        old = i['stream'] if i['stream'] in where else by_yt.get(i['yt_video_id'])
        done = i['stage'] == 'final' and i.get('ended_at_ms') and (now - i['ended_at_ms'] >= WAIT_DAYS * 864e5 or i['yt_video_id'] in told)
        if old is None:
            if done:
                fresh.append(i)
            else:
                print(f"대기: {i['stream']} ({i['stage']})")
        elif old != i['stream'] and old in live:
            continue            # 같은 영상이 목록에 두 번 있는 경우
        elif i['stage'] == 'final' and (old != i['stream'] or state.get(old) != i['updated_at_ms']):
            refresh.append((old, i))
    gone = [s for s in where if s not in live and not any(o == s for o, _ in refresh) and not any(by_yt.get(i['yt_video_id']) == s for i in items)]
    if not fresh and not refresh and not gone:
        print(f'변경 없음 (방송 {have}개)')
        publish(order, state)      # 주제 규칙(topics.py·picks.json)을 고쳤으면 그것만 다시 만든다. 그대로면 파일도 그대로다
        return

    kw, failed = Keywords(), []
    for old, i in refresh[:MAX_REFRESH]:
        try:
            v = fetch_video(i)
        except Exception as e:
            failed.append(f"{i['stream']}: {e}")
            continue
        kw.run(v, False)
        f = where[old]
        files[f][[x['id'] for x in files[f]].index(old)] = v
        state.pop(old, None)
        state[i['stream']] = i['updated_at_ms']
        changed.add(f)
        print('자막 갱신:', i['stream'])
        time.sleep(1)
    for s in gone:              # 비공개가 되었거나 내려간 방송
        f = where[s]
        files[f] = [v for v in files[f] if v['id'] != s]
        state.pop(s, None)
        changed.add(f)
        print('목록에서 내려가 제거:', s)
    for i in sorted(fresh, key=lambda i: i['started_at_ms']):
        try:
            v = fetch_video(i)
        except Exception as e:
            failed.append(f"{i['stream']}: {e}")
            continue
        kw.run(v, True)
        f = names[0]
        if len(lines(files[f]).encode()) + len(dump(v).encode()) > FILE_LIMIT:
            f = f"live-{max(int(re.search('[0-9]+', x)[0]) for x in names) + 1:03}.json"
            files[f] = []
            names.insert(0, f)
        files[f].insert(0, v)
        files[f].sort(key=lambda x: x['date'], reverse=True)
        state[i['stream']] = i['updated_at_ms']
        changed.add(f)
        print('새 방송:', i['stream'], i['title'][:40])
        time.sleep(1)
    if failed:
        print('다음에 다시 시도:', *failed, sep='\n  ')
    if not changed:
        sys.exit(1 if failed else 0)

    publish([(n, files[n]) for n in names], state, kw.save())


def unpack():
    """plavefinder.pack(압축 파일)을 맨 바깥이나 tools에 올리면 풀어서 제자리에 넣고 지운다. 풀어서 올릴 필요가 없다"""
    import zipfile
    root = Path(__file__).resolve().parent.parent
    for pack in sorted([*root.glob('*.pack'), *(root / 'tools').glob('*.pack')]):
        put = []
        with zipfile.ZipFile(pack) as z:
            if z.testzip():
                raise ValueError(f'{pack.name}이 깨져 있음')
            for n in z.namelist():
                if not re.fullmatch(r'(index|404)\.html|tools/((episodes|translations|lang)/)?[\w.-]+\.(json|txt|py|md|png)', n) or '..' in n:
                    continue
                to = root / n
                to.parent.mkdir(parents=True, exist_ok=True)
                to.write_bytes(z.read(n))
                put.append(n)
        left = [n for n in ('update.py', 'build_langs.py', 'check.py', 'GUIDE.md') if (root / n).exists()]      # 낱개로 올려 맨 바깥에 남은 것
        subprocess.run(['git', 'add', '--', *put], cwd=root, check=True)
        subprocess.run(['git', 'rm', '-q', '-f', '--', str(pack.relative_to(root)), *left], cwd=root, check=True)
        print(f'{pack.name}: 파일 {len(put)}개를 제자리에 넣음')


def tuck():
    """폴더가 아니라 낱개로 올려 맨 바깥에 놓인 설명·번역 파일을 제자리로 옮기고, 남은 복사본은 지운다."""
    root = Path(__file__).resolve().parent.parent
    gone, put = [], []
    for f in sorted(root.iterdir()):
        m = re.fullmatch(r'(\d{6}(?:-\d+)?)(?: ?\(\d+\))?\.json', f.name)
        if m:
            try:
                new = json.loads(f.read_text(encoding='utf-8'))['episodes']
                to = root / 'tools' / ('translations' if new and 'ja' in new[0] else 'episodes') / f'{m[1]}.json'
                old = json.loads(to.read_text(encoding='utf-8'))['episodes'] if to.exists() else []
                if new and ('ja' in new[0] or 'summary' in new[0]) and len(new) >= len(old):      # 장면이 줄어든 옛 파일은 쓰지 않는다
                    to.write_text(f.read_text(encoding='utf-8'), encoding='utf-8')
                    put.append(str(to.relative_to(root)))
            except (ValueError, KeyError, OSError):
                continue
        elif f.name in ('check.py', 'GUIDE.md'):
            to = root / 'tools' / f.name
            if not to.exists():
                to.write_text(f.read_text(encoding='utf-8'), encoding='utf-8')
                put.append(str(to.relative_to(root)))
        elif not (re.fullmatch(r'page-\w+\.json|og-\w+\.png|(words|tips|guide)\.txt', f.name) and (root / 'tools' / 'lang' / f.name).exists()):
            continue
        gone.append(f.name)
    if gone:
        if put:
            subprocess.run(['git', 'add', '--', *put], cwd=root, check=True)
        subprocess.run(['git', 'rm', '-q', '-f', '--', *gone], cwd=root, check=True)
        print(f'맨 바깥에 있던 파일 {len(gone)}개 정리, {len(put)}개 옮김')


if __name__ == '__main__':
    code = 0
    try:
        if os.environ.get('GITHUB_ACTIONS'):
            unpack()
            tuck()
    except Exception as e:
        print(f'파일 정리를 못 함: {e!r}')
    try:
        main()
    except SystemExit as e:
        code = e.code
    try:                        # 다른 언어 페이지는 따로. 문제가 생겨도 한국어판은 그대로 올라간다
        import build_langs
        build_langs.run()
    except Exception as e:
        print(f'다른 언어 페이지를 만들지 못함: {e!r}')
    sys.exit(code)
