#!/usr/bin/env python3
"""
한인 코퍼레이션 목록을 seowonjung.com 에서 1회성으로 긁어 corps.json 갱신.

콥이 새로 생기거나 사라졌을 때 가끔 한 번 실행하면 된다. 매일 돌릴 필요는 없다.
콥 이름/티커는 참고용이며, 실제 표시 이름은 fetch_data.py 가 ESI 로 다시 해석한다.

사용법:  python fetch_corps.py
"""
from __future__ import annotations
import json, os, re, sys

try:
    import requests
except ImportError:
    sys.exit("requests 가 필요합니다:  pip install requests")

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "corps.json")
URL = "https://seowonjung.com/eve_korean_corps/"
UA = "eve-korean-active-ranking/1.0 (contact: unsome6448@gmail.com)"

# seowonjung 표의 한 행 = 콥 로고 이미지(alt=콥이름) + zkillboard 링크(콥ID)
ROW_RE = re.compile(
    r'corporations/(?P<id>\d+)/logo[^>]*?alt="(?P<name>[^"]*)"', re.I)
# 로고 img 태그에서 alt 가 src 앞에 오는 경우 대비한 대체 패턴
ALT_FIRST_RE = re.compile(
    r'alt="(?P<name>[^"]*)"[^>]*?corporations/(?P<id>\d+)/logo', re.I)


def main():
    r = requests.get(URL, headers={"User-Agent": UA}, timeout=30)
    r.raise_for_status()
    html = r.text

    corps = {}
    for rx in (ROW_RE, ALT_FIRST_RE):
        for m in rx.finditer(html):
            cid = int(m.group("id"))
            name = (m.group("name") or "").strip()
            corps.setdefault(cid, name)

    # 로고 alt 로 못 잡은 콥은 zkillboard 링크로 보강 (이름은 빈값)
    for cid in re.findall(r'zkillboard\.com/corporation/(\d+)', html):
        corps.setdefault(int(cid), "")

    closed_ids = set()
    # '(Closed)' 표시가 붙은 콥 감지: 콥ID 근처 텍스트에 (Closed) 존재
    for cid in list(corps):
        # 콥ID 등장 위치 주변 400자에 (Closed) 있는지
        for m in re.finditer(str(cid), html):
            seg = html[m.start():m.start() + 400]
            if "(Closed)" in seg:
                closed_ids.add(cid)
                break

    out = [{"corporation_id": cid, "name": corps[cid], "ticker": "",
            "closed": cid in closed_ids}
           for cid in sorted(corps)]

    if not out:
        sys.exit("콥을 하나도 못 찾았습니다. 사이트 구조가 바뀌었는지 확인하세요.")

    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"corps.json 갱신: {len(out)}개 콥 (닫힘 {len(closed_ids)}개)")


if __name__ == "__main__":
    main()
