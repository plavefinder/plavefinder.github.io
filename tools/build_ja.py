"""일본어판(jp/) 만들기. update.py가 한국어판을 끝낸 뒤에 부른다.

- data/ja/ : 일본어 자막(한국어 자막과 줄·시간·화자가 같다), 사전에 있는 말의 위치, 번역한 장면
- jp/index.html : index.html에 tools/ja/page.json의 일본어 문구를 넣은 것. 직접 고치지 않는다
- 여기서 문제가 생겨도 한국어판에는 영향이 없다.

사람이 고치는 파일
- tools/ja/words.txt : 용어 사전. 일본어 표기들 = 한국어 자막에 나오는 말들
- tools/ja/tips.txt : 첫 화면 추천 키워드
- tools/ja/episodes/날짜.json : 장면 번역. 없는 장면은 자막으로만 찾는다
"""
import concurrent.futures, hashlib, json, os, re, subprocess, time
import update as u

JA, SRC = u.DATA / 'ja', u.TOOLS / 'ja'
plain = lambda s: re.sub(r'\s+', '', s.lower())


def fetch(v):
    """한국어 자막과 같은 줄 수로 맞춘 일본어 자막. 맞지 않으면 오류"""
    meta = u.get('/vod', stream=v['id'])
    def rows(lang):
        cap = u.get('/vod/captions', stream=v['id'], lang=lang, ver=meta['langs'][lang]['ver'])
        shift = (meta.get('vod_offset_ms') or 0) - cap['marker_ms']
        return sorted(((max(0, (r[4] + shift) // 1000), ' '.join(r[6].split())) for r in cap['rows']), key=lambda r: r[0])
    ja, tt = rows('ja'), u.times(v)
    if len(ja) != len(tt):          # 한국어 자막의 빈 줄을 뺀 자리만 남긴다
        ko = rows('ko')
        if len(ko) != len(ja):
            raise ValueError('줄 수가 다름')
        ja = [j for j, k in zip(ja, ko) if k[1]]
    if len(ja) != len(tt) or sum(abs(j[0] - t) > 1 for j, t in zip(ja, tt)) > len(tt) * .01:
        raise ValueError('한국어 자막과 시간이 다름')
    return '\n'.join(j[1] for j in ja)


def words():
    out = []
    for r in u.words_in('ja/words.txt'):
        if '=' in r:
            ja, ko = r.split('=', 1)
            out.append(([w.strip() for w in ja.split(',') if w.strip()], [plain(w) for w in ko.split(',') if w.strip()]))
    return out


def episodes(V):
    ko, out, n, lost = u.read(u.DATA / 'episodes.json'), {}, 0, []
    by_yt = {v['yt']: v['id'] for v in V}
    for f in sorted((SRC / 'episodes').glob('*.json')):
        try:
            d = u.read(f)
            vid = by_yt.get(d['videoId'])
            if not vid:
                continue
            base, rows = {r[0]: r for r in ko.get(vid, [])}, []
            for e in d['episodes']:
                r = base.get(e['start'])
                if not r:
                    lost.append(f"{f.name} {e['start']}")
                    continue
                rows.append([r[0], r[1], r[2], e['summary'], '|'.join(e.get('keywords', []) + e.get('queries', [])), r[5], r[6]])
            if rows:
                out[vid] = sorted(rows)
                n += len(rows)
        except Exception as x:
            print(f'일본어 번역 파일 오류 {f.name}: {x!r}')
    if lost:
        print('한국어 장면이 없어 건너뛴 번역:', ', '.join(lost[:20]))
    print(f'번역한 장면: {n} / {sum(map(len, ko.values()))}')
    return out


def page():
    """index.html → jp/index.html"""
    s, p = (u.ROOT / 'index.html').read_text('utf-8'), u.read(SRC / 'page.json')
    if 'window.PAGE' not in s:
        raise ValueError('index.html이 일본어판을 지원하는 버전이 아님')
    for a, b in p['text']:
        if a not in s:
            print('일본어 문구 확인 필요:', a[:60])
        s = s.replace(a, b)
    s = s.replace('<script>\n{\n', '<script>window.PAGE = ' + u.dump(p['page']) + ';</script>\n<script>\n{\n', 1)
    path = u.ROOT / 'jp' / 'index.html'
    path.parent.mkdir(exist_ok=True)
    if not path.exists() or path.read_text('utf-8') != s:
        path.write_text(s, 'utf-8')


def run():
    ko, state = u.read(u.DATA / 'manifest.json'), u.read(u.DATA / 'state.json')
    JA.mkdir(exist_ok=True)
    mine = JA / 'state.json'
    done, old = (u.read(mine) if mine.exists() else {}), {}
    for f in JA.glob('live-*.json'):
        old.update({v['id']: v['x'] for v in u.read(f)})
    files = [(n, u.read(u.DATA / n)) for n, *_ in ko['files']]
    V = [v for _, vs in files for v in vs]
    sig = {v['id']: f"{state.get(v['id'], 0)}-{hashlib.sha1(v['x'].encode()).hexdigest()[:8]}" for v in V}
    need, failed = [v for v in V if v['id'] not in old or done.get(v['id']) != sig[v['id']]], []

    def job(v):
        time.sleep(.3)
        try:
            return v['id'], fetch(v)
        except Exception as e:
            return v['id'], e
    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        for i, x in pool.map(job, need):
            if isinstance(x, Exception):
                failed.append(f'{i}: {x}')
            else:
                old[i], done[i] = x, sig[i]
    W, out, all_, miss = words(), {}, [], 0
    for n, vs in files:
        rows = []
        for v in vs:
            size, x = len(v['d']), old.get(v['id'], '')
            if x.count('\n') + 1 != size:       # 아직 못 받은 방송은 빈 줄로 두고 다음에 다시 받는다
                x, miss = '\n' * (size - 1), miss + 1
                done.pop(v['id'], None)
            kl, m = [plain(l) for l in v['x'].split('\n')], {}
            for k, (_, ws) in enumerate(W):
                at = [i for i, l in enumerate(kl) if any(w in l for w in ws)]
                if at:
                    m[k] = at
            rows.append({'id': v['id'], 'd': v['d'], 's': v['s'], 'x': x, **({'m': m} if m else {})})
        out[n] = u.lines(rows)
    out['episodes.json'] = u.dump(episodes(V))
    mark = lambda n: hashlib.sha1(out[n].encode()).hexdigest()[:10]
    out['manifest.json'] = u.dump({
        'tips': u.words_in('ja/tips.txt'), 'terms': [w for w, _ in W],
        'files': [['ja/' + n, mark(n), len(vs)] for n, vs in files], 'episodes': mark('episodes.json'),
        'ko': {'files': ko['files'], 'episodes': ko['episodes']}, 'videos': ko['videos']})
    out['state.json'] = json.dumps({i: done[i] for i in sorted(done) if i in sig}, indent=0)
    for n, body in out.items():
        path = JA / n
        if not path.exists() or path.read_text('utf-8') != body:
            path.write_text(body, 'utf-8')
    for path in JA.glob('*.json'):
        if path.name not in out:
            path.unlink()
    page()
    if os.environ.get('GITHUB_ACTIONS'):        # update.yml은 data만 저장하므로 jp도 같이 저장되게 한다
        subprocess.run(['git', 'add', 'jp'], cwd=u.ROOT, check=True)
    if failed:
        print('일본어 자막을 다음에 다시 시도:', *failed[:20], sep='\n  ')
    print(f"일본어판 완료: 방송 {len(V) - miss}개, 새로 받은 자막 {len(need) - len(failed)}개")
