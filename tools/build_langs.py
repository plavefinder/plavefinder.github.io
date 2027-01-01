"""다른 언어 페이지(jp/ en/ tw/) 만들기. update.py가 한국어판을 끝낸 뒤에 부른다.

- data/ja|en|tw/ : 그 언어의 자막(한국어 자막과 줄·시간·화자가 같다), 용어 위치, 번역한 장면
- jp|en|tw/index.html : index.html에 tools/lang/page-언어.json의 문구를 넣은 것. 직접 고치지 않는다
- sitemap.xml, robots.txt : 검색엔진에 네 언어 주소를 알려 주는 파일
- v/영상.html : 공유한 링크에 방송 썸네일이 보이게 하는 페이지
- 한 언어에 문제가 생겨도 한국어판과 나머지 언어는 그대로 만든다.

사람이 고치는 파일
- tools/lang/words.txt : 용어 사전. 네 언어를 한곳에
- tools/lang/tips.txt : 첫 화면 추천 키워드. 세 언어를 한곳에
- tools/translations/날짜.json : 장면 번역. 장면 하나에 ja·en·tw를 같이. 없는 장면은 자막으로만 찾는다
"""
import concurrent.futures, hashlib, json, os, re, shutil, subprocess, time, urllib.request
import update as u

LANGS = {'ja': ('jp', 'ja'), 'en': ('en', 'en'), 'tw': ('tw', 'zh-Hant')}      # 우리 이름: (주소, LiveCap 이름)
SRC = u.TOOLS / 'lang'
plain = lambda s: re.sub(r'\s+', '', s.lower())


def fetch(v, name):
    """한국어 자막과 같은 줄 수로 맞춘 번역 자막. 맞지 않으면 오류"""
    meta = u.get('/vod', stream=v['id'])
    def rows(lang):
        cap = u.get('/vod/captions', stream=v['id'], lang=lang, ver=meta['langs'][lang]['ver'])
        shift = (meta.get('vod_offset_ms') or 0) - cap['marker_ms']
        return sorted(((max(0, (r[4] + shift) // 1000), ' '.join(r[6].split()), r[4], r[5]) for r in cap['rows']), key=lambda r: r[0])
    tr, tt = rows(name), u.times(v)
    if len(tr) != len(tt):          # 줄 수가 다르면 한국어 자막의 줄마다 같은 시각의 번역을 찾아 넣고, 없으면 비워 둔다
        ko, at = rows('ko'), {}
        for j in tr:
            at.setdefault(j[2:], []).append(j[1])
        if abs(len(ko) - len(tr)) > len(ko) * .02:
            raise ValueError('줄 수가 다름')
        tr = [(k[0], (at.get(k[2:]) or ['']).pop(0)) for k in ko if k[1]]
        if sum(not j[1] for j in tr) > len(tr) * .02:
            raise ValueError('시각이 다름')
    if len(tr) != len(tt) or sum(abs(j[0] - t) > 1 for j, t in zip(tr, tt)) > len(tt) * .01:
        raise ValueError('한국어 자막과 시간이 다름')
    return '\n'.join(j[1] for j in tr)


def blocks(name):
    """'ko: …' 다음에 'ja: …' 'en: …' 'tw: …'가 이어지는 파일"""
    out = []
    for r in u.words_in('lang/' + name):
        k, _, w = r.partition(':')
        k, w = k.strip(), [x.strip() for x in w.split(',') if x.strip()]
        if k == 'ko':
            out.append({})
        if out and w:
            out[-1][k] = w
    return out


def episodes(V, lang):
    ko, out, n, lost = u.read(u.DATA / 'episodes.json'), {}, 0, []
    by_yt = {v['yt']: v['id'] for v in V}
    for f in sorted((u.TOOLS / 'translations').glob('*.json')):
        try:
            d = u.read(f)
            vid = by_yt.get(d['videoId'])
            if not vid:
                continue
            base, rows = {r[0]: r for r in ko.get(vid, [])}, []
            for e in d['episodes']:
                r, t = base.get(e['start']), e.get(lang)
                if not t:
                    continue
                if not r:
                    lost.append(f"{f.name} {e['start']}")
                    continue
                rows.append([r[0], r[1], r[2], t['summary'], '|'.join(t.get('keywords', []) + t.get('queries', [])), r[5], r[6]])
            if rows:
                out[vid] = sorted(rows)
                n += len(rows)
        except Exception as x:
            print(f'번역 파일 오류 {f.name}: {x!r}')
    if lost:
        print('한국어 장면이 없어 건너뛴 번역:', ', '.join(lost[:20]))
    return out, n


def page(lang, folder):
    """index.html → 언어별 index.html"""
    s, p = (u.ROOT / 'index.html').read_text('utf-8'), u.read(SRC / f'page-{lang}.json')
    if 'window.PAGE' not in s:
        raise ValueError('index.html이 여러 언어를 지원하는 버전이 아님')
    for a, b in p['text']:
        if a not in s:
            print(f'{lang} 문구 확인 필요:', a[:60])
        s = s.replace(a, b)
    s = s.replace('<script>\n{\n', '<script>window.PAGE = ' + u.dump(p['page']) + ';</script>\n<script>\n{\n', 1)
    path = u.ROOT / folder / 'index.html'
    path.parent.mkdir(exist_ok=True)
    if not path.exists() or path.read_text('utf-8') != s:
        path.write_text(s, 'utf-8')


def build(lang, folder, name, ko, state, files):
    home = u.DATA / lang
    home.mkdir(exist_ok=True)
    mine = home / 'state.json'
    done, old = (u.read(mine) if mine.exists() else {}), {}
    for f in home.glob('live-*.json'):
        old.update({v['id']: v['x'] for v in u.read(f)})
    V = [v for _, vs in files for v in vs]
    sig = {v['id']: f"{state.get(v['id'], 0)}-{hashlib.sha1(v['x'].encode()).hexdigest()[:8]}" for v in V}
    need, failed = [v for v in V if v['id'] not in old or done.get(v['id']) != sig[v['id']]], []

    def job(v):
        time.sleep(.3)
        try:
            return v['id'], fetch(v, name)
        except Exception as e:
            return v['id'], e
    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        for i, x in pool.map(job, need):
            if isinstance(x, Exception):
                failed.append(f'{i}: {x}')
            else:
                old[i], done[i] = x, sig[i]
    W = [(b[lang], [plain(w) for w in b['ko']]) for b in blocks('words.txt') if b.get(lang) and b.get('ko')]
    out, miss = {}, 0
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
    ep, count = episodes(V, lang)
    out['episodes.json'] = u.dump(ep)
    out.update(u.shared(V, ep))
    groups, order = [], [v['id'] for v in V]
    text = {i: {r[0]: r[3] for r in rows} for i, rows in ep.items()}
    names = {c['key']: c['name'] for c in u.read(u.TOOLS / 'cats.json')['cats']} if (u.TOOLS / 'cats.json').exists() else {}
    for k, _, _, first, _ in ko.get('cats', []):       # 한국어판과 같은 장면 모음. 번역한 장면만 넣는다
        rows = [(n, [*r[:4], text[order[r[0]]][r[1]]]) for n, r in enumerate(u.read(u.DATA / f'cat-{k}.json')) if r[1] in text.get(order[r[0]], {})]
        out[f'cat-{k}.json'] = u.dump([r for _, r in rows])
        groups.append([k, names[k][lang], len(rows), sum(n < first for n, _ in rows)])
    for k in [k for m in ko.get('more', {}) for k in (['start'] if m == 'start' else [f'any{n}' for n in range(u.ANY)])]:
        out[f'cat-{k}.json'] = u.dump([[*r[:4], text[order[r[0]]][r[1]]] for r in u.read(u.DATA / f'cat-{k}.json') if r[1] in text.get(order[r[0]], {})])
    mark = lambda n: hashlib.sha1(out[n].encode()).hexdigest()[:10]
    out['manifest.json'] = u.dump({
        'tips': list(dict.fromkeys(w for b in blocks('tips.txt') for w in b.get(lang, []))), 'terms': [w for w, _ in W],
        'cats': [[*g, mark(f'cat-{g[0]}.json')] for g in groups],
        'more': u.more(out, u.read(u.TOOLS / 'cats.json'), lang) if ko.get('more') else {},
        'files': [[f'{lang}/{n}', mark(n), len(vs)] for n, vs in files], 'episodes': mark('episodes.json'),
        'ko': {'files': ko['files'], 'episodes': ko['episodes']}, 'videos': ko['videos']})
    out['state.json'] = json.dumps({i: done[i] for i in sorted(done) if i in sig}, indent=0)
    for n, body in out.items():
        path = home / n
        if not path.exists() or path.read_text('utf-8') != body:
            path.write_text(body, 'utf-8')
    for path in home.glob('*.json'):
        if path.name not in out:
            path.unlink()
    page(lang, folder)
    if failed:
        print('자막을 다음에 다시 시도:', *failed[:20], sep='\n  ')
    print(f"{lang} 완료: 방송 {len(V) - miss}개, 새로 받은 자막 {len(need) - len(failed)}개, 번역한 장면 {count}개")


CARD = """<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">
<title>{title}</title>
<meta property="og:type" content="website"><meta property="og:site_name" content="PLAVE Live Finder"><meta property="og:url" content="{home}v/{yt}">
<meta property="og:title" content="PLAVE Live Finder"><meta property="og:description" content="{title}">
<meta property="og:image" content="{image}"><meta name="twitter:card" content="summary_large_image">
<script>
const m = location.search.match(/^\\?(?:(jp|en|tw)\\.)?(\\d{{1,6}})(?:\\.(\\d{{1,6}}))?(?:[=&]|$)/);
location.replace(m ? '/' + (m[1] ? m[1] + '/' : '') + '?s={yt}.' + m[2] + (m[3] ? '.' + m[3] : '') : '/');
</script></head><body><a href="/">PLAVE Live Finder</a></body></html>
"""


def cards(videos):
    """v/영상.html : 공유한 링크에 그 방송의 유튜브 썸네일이 보이게 하는 페이지. 사람이 누르면 사이트의 그 장면으로 간다"""
    home = u.ROOT / 'v'
    home.mkdir(exist_ok=True)

    def job(v):
        yt, date = v[3], re.sub(r'\D', '', str(v[2]))
        if not yt:
            return
        path, big = home / f'{yt}.html', f'https://i.ytimg.com/vi/{yt}/maxresdefault.jpg'
        old = path.read_text('utf-8') if path.exists() else ''
        image = big
        if big not in old:              # 큰 썸네일이 없는 영상은 작은 것을 쓴다
            try:
                with urllib.request.urlopen(urllib.request.Request(big, method='HEAD'), timeout=10):
                    pass
            except OSError:                 # 잠깐 안 된 것이면 다음 업데이트 때 다시 확인한다
                image = big.replace('maxres', 'hq')
        day = f'{date[:4]}.{date[4:6]}.{date[6:8]}'
        new = CARD.format(title=f'PLAVE YouTube Live · {day}', home='https://plavefinder.github.io/', yt=yt, image=image)
        if new != old:
            path.write_text(new, 'utf-8')
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        list(pool.map(job, videos))
    print(f"공유 페이지 {len(list(home.glob('*.html')))}개")


def guide():
    """검색엔진에 네 언어 첫 화면의 주소를 알려 주는 파일. 공유 페이지(v/)는 noindex를 읽어야 하므로 robots.txt에서 막지 않는다"""
    home = 'https://plavefinder.github.io/'
    urls = ''.join(f'  <url><loc>{home}{p}</loc></url>\n' for p in ('', *(f + '/' for f, _ in LANGS.values())))
    for name, text in (('sitemap.xml', f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{urls}</urlset>\n'),
                       ('robots.txt', f'User-agent: *\nAllow: /\n\nSitemap: {home}sitemap.xml\n')):
        path = u.ROOT / name
        if not path.exists() or path.read_text('utf-8') != text:
            path.write_text(text, 'utf-8')


def run():
    ko, state = u.read(u.DATA / 'manifest.json'), u.read(u.DATA / 'state.json')
    files = [(n, u.read(u.DATA / n)) for n, *_ in ko['files']]
    for lang, (folder, name) in LANGS.items():
        try:
            build(lang, folder, name, ko, state, files)
        except Exception as e:
            print(f'{lang} 페이지를 만들지 못함: {e!r}')
    try:
        cards(ko['videos'])
    except Exception as e:
        print(f'공유 페이지를 만들지 못함: {e!r}')
    guide()
    for old in (u.TOOLS / 'ja', u.TOOLS / 'build_ja.py'):       # 일본어만 있던 때의 파일
        if old.exists():
            shutil.rmtree(old) if old.is_dir() else old.unlink()
    if os.environ.get('GITHUB_ACTIONS'):        # update.yml은 data만 저장하므로 페이지도 같이 저장되게 한다
        subprocess.run(['git', 'add', '-A', '--', 'tools', ':!tools/__pycache__', *(f for f in ('v', 'sitemap.xml', 'robots.txt', *(f for f, _ in LANGS.values())) if (u.ROOT / f).exists())], cwd=u.ROOT, check=True)
