#!/usr/bin/env python3
"""장면 설명 자동 점검. 아무것도 고치지 않고 의심스러운 곳만 알려 준다.

쓰는 법: python3 tools/check.py            전체 점검
         python3 tools/check.py 261230     그 방송만 (새 방송을 넣기 전에)
         python3 tools/check.py --json 파일  결과를 파일로
'오류'는 올리기 전에 꼭 고칠 것, '확인'은 사람이 한 번 볼 것.
번역 언어를 늘릴 때는 LANGS에 한 줄만 더하면 된다.
"""
import collections, json, re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS, DATA = ROOT / 'tools', ROOT / 'data'
WHO = ['예준', '노아', '밤비', '은호', '하민']
# 언어: [멤버 다섯 명을 부르는 말(정규식), 설명 길이 한도]
LANGS = {
    'ja': (['イェジュン|ナムリーダー', 'ノア', 'バンビ|ボング|ポング', '(?<!コ)ウノ|ウンホ', 'ハミン|カムゴ'], 110),
    'en': (['Yejun', 'Noah', 'Bamby|Bambi|Bonggu', 'Eunho', 'Hamin|Kkamgo'], 230),
    'tw': (['藝俊', '諾亞', '斑比|Bonggu|豐玖|奉九', '銀虎', '河玟|Kkamgo'], 95),
}
KO = ['예준|남리더', '노아', '밤비|봉구', '은호', '하민|깜고']
# 이름처럼 보이지만 멤버 한 명을 부르는 말이 아닌 것
NOT_NAME = re.compile('노아라인|한노아라인|은호개론|DJ NOAH|예준이네')
plain = lambda s: re.sub(r'[^가-힣a-z0-9]', '', s.lower())
read = lambda p: json.loads(Path(p).read_text('utf-8'))


def captions():
    out = {}
    for f in DATA.glob('live-*.json'):
        for v in read(f):
            t, n = [], 0
            for d in v['d']:
                n += d
                t.append(n)
            out[v['yt']] = (t, v['x'].split('\n'), v['s'])
    return out


def check(only=()):
    found, caps = [], captions()
    cats = read(TOOLS / 'cats.json')['cats']
    for f in sorted((TOOLS / 'episodes').glob('*.json')):
        if only and f.stem not in only:
            continue
        add = lambda level, kind, start, text: found.append([level, kind, f.stem, start, text])
        d = read(f)
        es, tf = d['episodes'], TOOLS / 'translations' / f.name
        tr = {e['start']: e for e in read(tf)['episodes']} if tf.exists() else {}
        cap, have = caps.get(d.get('videoId')), {e['start'] for e in es}
        for s in tr:
            if s not in have:
                add('오류', '연결이 끊긴 번역', s, tr[s]['ko'])
        seen = collections.Counter(e['start'] for e in es)
        for s, n in seen.items():
            if n > 1:
                add('오류', '시작 시간이 같은 장면', s, f'{n}개')
        last = None
        for e in sorted(es, key=lambda e: e['start']):
            s, ko, ks = e['start'], e['summary'], e['keywords'] + e.get('queries', [])
            if not s < e['end'] or not s - 3 <= e['cue'] <= e['end'] + 3:
                add('오류', '시간이 안 맞음', s, f"{s}~{e['end']}, 대사 {e['cue']}")
            if ko.rstrip().endswith('.') or re.search(r'  |[一-龠ぁ-んァ-ヶ]', ko):
                add('확인', '글자·마침표', s, ko)
            if len(ko) > 100:
                add('확인', '설명이 너무 김', s, f'{len(ko)}자: {ko}')
            if not ks:
                add('오류', '키워드 없음', s, ko)
            who = {m for m in e.get('main', []) + e.get('related', [])}
            for m, rx in zip(WHO, KO):
                if 'PLAVE' not in who and m not in who and re.search(rx, NOT_NAME.sub('', ko)):
                    add('확인', '설명에 나온 멤버가 멤버 칸에 없음', s, f'{m}: {ko}')
            if last and (plain(last['summary']) == plain(ko) or min(last['end'], e['end']) - s > .8 * max(last['end'] - last['start'], e['end'] - s)):
                add('확인', '겹치는 장면', s, f"{last['summary']} / {ko}")
            last = e
            if cap:
                t, lines, _ = cap
                near = [i for i in range(len(t)) if abs(t[i] - e['cue']) <= 20]
                q = plain(e['quote'])
                if not q or not any(q in ''.join(plain(l) for l in lines[i:i + 3]) for i in near):
                    add('확인', '기준 대사가 자막과 다름', s, e['quote'])
                said = plain(''.join(lines[i] for i in range(len(t)) if s - 30 <= t[i] <= e['end'] + 30))
                for n in re.findall(r'\d{2,}', ko):
                    if n not in said:
                        add('확인', '설명의 숫자가 자막에 없음', s, f'{n}: {ko}')
            for c in cats:      # '가사단장'이 노래로 가는 것처럼, 낱말 속에 우연히 든 말
                for k in e['keywords']:
                    m = re.search(c['rx'], k)
                    if m and not (c['not'] and re.search(c['not'], k)) and m.start() and m.end() < len(k) and len(m.group()) < 3 and len(k) - len(m.group()) > 2:
                        add('확인', '카테고리 낱말이 우연히 듦', s, f"{c['name']['ko']} ← {k}")
            x = tr.get(s)
            if not x:
                add('오류', '번역이 없음', s, ko)
                continue
            if x['ko'] != ko:
                add('오류', '번역이 예전 설명 기준임', s, f"지금: {ko} / 번역할 때: {x['ko']}")
            for l, (names, limit) in LANGS.items():
                y = x.get(l)
                if not y or not y.get('summary') or not y.get('keywords'):
                    add('오류', f'{l} 번역이 비었음', s, ko)
                    continue
                if any(re.search('[가-힣]', w.replace('!플리', '')) for w in [y['summary'], *y['keywords'], *y.get('queries', [])]):
                    add('오류', f'{l} 번역에 한글이 남음', s, ' | '.join([y['summary'], *y['keywords'], *y.get('queries', [])]))
                if len(y['summary']) > limit:
                    add('확인', f'{l} 설명이 너무 김', s, y['summary'])
                for m, a, b in zip(WHO, KO, names):
                    k, z = bool(re.search(a, NOT_NAME.sub('', ko))), bool(re.search(b, y['summary']))
                    if k and not z:
                        add('확인', f'{l} 번역에 멤버 이름이 빠짐', s, f"{m}: {ko} → {y['summary']}")
                    if z and not k and 'PLAVE' not in who and m not in who:
                        add('확인' if '멤버들' in ko else '오류', f'{l} 번역에 다른 멤버가 나옴', s, f"{m}: {ko} → {y['summary']}")
                for n in re.findall(r'\d{2,}', ko):      # ten, 百처럼 말로 쓰는 깔끔한 수는 넘어간다
                    if int(n) % 10 and int(n) > 20 and n not in re.sub(r'[,，]', '', y['summary']):
                        add('확인', f'{l} 번역의 숫자가 다름', s, f"{n}: {ko} → {y['summary']}")
    return found


if __name__ == '__main__':
    args = sys.argv[1:]
    out = args.pop(args.index('--json') + 1) if '--json' in args else None
    got = check({a for a in args if a.isdigit()})
    if out:
        Path(out).write_text(json.dumps(got, ensure_ascii=False, indent=0), 'utf-8')
    n = collections.Counter((a, b) for a, b, *_ in got)
    for (a, b), k in sorted(n.items(), key=lambda x: (x[0][0] != '오류', -x[1])):
        print(f'[{a}] {b}: {k}')
        for r in [r for r in got if r[:2] == [a, b]][:3]:
            print(f'    {r[2]} {r[3]}초  {r[4][:150]}')
    bad = sum(k for (a, _), k in n.items() if a == '오류')
    print(f'\n오류 {bad}, 확인 {len(got) - bad}')
    sys.exit(bool(bad))
