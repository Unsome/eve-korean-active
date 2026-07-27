#!/usr/bin/env python3
"""
EVE Online 한인 코퍼레이션 액티브 순위 - 데이터 수집 스크립트

'액티브' = 최근 7일간 killboard 킬메일에 '공격자(attacker)'로 등장한
그 코퍼레이션 소속 고유 캐릭터 수.

데이터 소스
  - zKillboard : 콥이 딴 최근 7일 킬메일 목록 (killmail_id + hash)
  - ESI        : 각 킬메일의 공격자 캐릭터 정보, 콥/얼라이언스 이름·멤버수

결과물: site/data.json  (프론트엔드가 이 파일을 읽어 랭킹을 그림)

캐시: killmail 은 불변이므로 cache/km/ 에 영구 저장 → 다음 실행부터 빨라짐.

사용법:
  python fetch_data.py                 # 정상 수집
  python fetch_data.py --days 7        # 집계 기간(기본 7일)
  python fetch_data.py --limit 5       # 앞 N개 콥만 (테스트)
  python fetch_data.py --sample        # 네트워크 없이 가짜 data.json 생성 (UI 확인용)
"""
from __future__ import annotations
import argparse, json, os, sys, time, random, logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta

try:
    import requests
except ImportError:
    sys.exit("requests 가 필요합니다:  pip install requests")

# ---------------------------------------------------------------- 설정
HERE = os.path.dirname(os.path.abspath(__file__))
CORPS_FILE = os.path.join(HERE, "corps.json")
OUT_FILE   = os.path.join(HERE, "site", "data.json")
CACHE_DIR  = os.path.join(HERE, "cache", "km")

ZKB   = "https://zkillboard.com/api"
ESI   = "https://esi.evetech.net/latest"
# zKillboard 는 식별 가능한 User-Agent 를 요구한다. 본인 연락처로 바꿔도 좋다.
UA = "eve-korean-active-ranking/1.0 (https://github.com/; contact: unsome6448@gmail.com)"

ZKB_DELAY = 1.05          # zKillboard 초당 1회 권장 → 1초 이상 간격
ESI_WORKERS = 12          # ESI 병렬 요청 수 (에러리밋 보면서 조절)
ESI_MIN_ERROR_REMAIN = 15 # 남은 에러 허용치가 이보다 낮으면 대기

log = logging.getLogger("fetch")


# ---------------------------------------------------------------- HTTP
def make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept": "application/json"})
    return s


def get_json(sess, url, *, tries=4, timeout=30):
    """GET + 재시도. 429/5xx 는 백오프."""
    for attempt in range(tries):
        try:
            r = sess.get(url, timeout=timeout)
        except requests.RequestException as e:
            wait = 2 ** attempt
            log.warning("요청 실패 %s (%s) → %ss 후 재시도", url, e, wait)
            time.sleep(wait)
            continue
        # ESI 에러리밋 존중
        remain = r.headers.get("X-ESI-Error-Limit-Remain")
        if remain is not None and int(remain) < ESI_MIN_ERROR_REMAIN:
            reset = int(r.headers.get("X-ESI-Error-Limit-Reset", "5"))
            log.warning("ESI 에러리밋 임박(remain=%s) → %ss 대기", remain, reset + 1)
            time.sleep(reset + 1)
        if r.status_code == 200:
            try:
                return r.json()
            except ValueError:
                return None
        if r.status_code in (420, 429, 500, 502, 503, 504):
            wait = min(2 ** attempt + random.random(), 20)
            log.warning("%s → HTTP %s, %.1fs 후 재시도", url, r.status_code, wait)
            time.sleep(wait)
            continue
        if r.status_code == 404:
            return None
        log.warning("%s → HTTP %s", url, r.status_code)
        return None
    log.error("포기: %s", url)
    return None


# ---------------------------------------------------------------- zKillboard
def zkb_killmails(sess, corp_id, seconds):
    """콥이 딴 최근 kill 목록 [{killmail_id, hash}] 을 페이지네이션으로 모은다."""
    out, page = [], 1
    while True:
        url = f"{ZKB}/kills/corporationID/{corp_id}/pastSeconds/{seconds}/page/{page}/"
        data = get_json(sess, url)
        time.sleep(ZKB_DELAY)
        if not data:
            break
        for km in data:
            h = (km.get("zkb") or {}).get("hash")
            if km.get("killmail_id") and h:
                out.append((km["killmail_id"], h))
        if len(data) < 200:      # 마지막 페이지
            break
        page += 1
        if page > 50:            # 안전장치
            log.warning("콥 %s 페이지 상한 도달", corp_id)
            break
    return out


# ---------------------------------------------------------------- ESI killmail (+캐시)
def km_detail(sess, km_id, km_hash):
    cache = os.path.join(CACHE_DIR, f"{km_id}.json")
    if os.path.exists(cache):
        try:
            with open(cache, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    data = get_json(sess, f"{ESI}/killmails/{km_id}/{km_hash}/?datasource=tranquility")
    if data:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(cache, "w", encoding="utf-8") as f:
            json.dump(data, f)
    return data


def active_attackers(sess, kills, corp_id, cutoff):
    """킬메일들을 열어 해당 콥 소속 '공격자' 고유 캐릭터 id 집합을 반환."""
    chars = set()
    counted = 0
    with ThreadPoolExecutor(max_workers=ESI_WORKERS) as ex:
        futs = {ex.submit(km_detail, sess, kid, kh): kid for kid, kh in kills}
        for fut in as_completed(futs):
            km = fut.result()
            if not km:
                continue
            # 기간 필터 (zKB pastSeconds 로 이미 걸러지지만 이중 확인)
            t = km.get("killmail_time")
            if t:
                try:
                    kt = datetime.fromisoformat(t.replace("Z", "+00:00"))
                    if kt < cutoff:
                        continue
                except ValueError:
                    pass
            counted += 1
            for a in km.get("attackers", []):
                if a.get("corporation_id") == corp_id and a.get("character_id"):
                    chars.add(a["character_id"])
    return chars, counted


# ---------------------------------------------------------------- ESI 이름 해석
def resolve_names(sess, ids):
    """캐릭터/콥/얼라이언스 id → 이름. /universe/names/ 벌크 (최대 1000/요청)."""
    names, ids = {}, [i for i in ids if i]
    for i in range(0, len(ids), 1000):
        chunk = ids[i:i + 1000]
        r = sess.post(f"{ESI}/universe/names/?datasource=tranquility", json=chunk, timeout=30)
        if r.status_code == 200:
            for e in r.json():
                names[e["id"]] = e["name"]
        time.sleep(0.2)
    return names


def corp_info(sess, corp_id):
    d = get_json(sess, f"{ESI}/corporations/{corp_id}/?datasource=tranquility") or {}
    return {
        "name": d.get("name"),
        "ticker": d.get("ticker"),
        "member_count": d.get("member_count"),
        "alliance_id": d.get("alliance_id"),
    }


# ---------------------------------------------------------------- 메인 수집
def collect(days, limit):
    with open(CORPS_FILE, encoding="utf-8") as f:
        corps = json.load(f)
    if limit:
        corps = corps[:limit]
    seconds = days * 86400
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=seconds)
    sess = make_session()

    rows, alliance_ids = [], set()
    for idx, c in enumerate(corps, 1):
        cid = c["corporation_id"]
        log.info("[%d/%d] 콥 %s (%s) 처리 중…", idx, len(corps), c.get("name"), cid)
        info = corp_info(sess, cid)
        kills = zkb_killmails(sess, cid, seconds)
        chars, kill_count = active_attackers(sess, kills, cid, cutoff)
        if info.get("alliance_id"):
            alliance_ids.add(info["alliance_id"])
        rows.append({
            "corporation_id": cid,
            "name": info.get("name") or c.get("name"),
            "ticker": info.get("ticker") or c.get("ticker"),
            "alliance_id": info.get("alliance_id"),
            "total_members": info.get("member_count"),
            "active_members": len(chars),
            "kills_7d": kill_count,
            "closed": c.get("closed", False),
            "zkb_url": f"https://zkillboard.com/corporation/{cid}/",
        })
        log.info("    → 액티브 %d명, 7일 킬 %d", len(chars), kill_count)

    # 얼라이언스 이름 해석
    al_names = resolve_names(sess, list(alliance_ids)) if alliance_ids else {}
    for r in rows:
        r["alliance"] = al_names.get(r.get("alliance_id"), "")

    rows.sort(key=lambda r: (r["active_members"], r["kills_7d"]), reverse=True)
    for i, r in enumerate(rows, 1):
        r["rank"] = i

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "window_days": days,
        "corp_count": len(rows),
        "definition": "액티브 = 최근 %d일간 킬메일에 공격자로 등장한 콥 소속 고유 캐릭터 수" % days,
        "corps": rows,
    }


# ---------------------------------------------------------------- 샘플(오프라인)
def sample():
    base = json.load(open(CORPS_FILE, encoding="utf-8"))
    rows = []
    for c in base:
        act = 0 if c.get("closed") else random.randint(0, 120)
        rows.append({
            "corporation_id": c["corporation_id"], "name": c["name"], "ticker": c["ticker"],
            "alliance_id": None, "alliance": random.choice(["", "Fraternity.", "Pandemic Horde", "Goonswarm Federation"]),
            "total_members": random.randint(act, act + 200) or None,
            "active_members": act, "kills_7d": act * random.randint(1, 8),
            "closed": c.get("closed", False),
            "zkb_url": f"https://zkillboard.com/corporation/{c['corporation_id']}/",
        })
    rows.sort(key=lambda r: (r["active_members"], r["kills_7d"]), reverse=True)
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "window_days": 7, "corp_count": len(rows),
        "definition": "액티브 = 최근 7일간 킬메일에 공격자로 등장한 콥 소속 고유 캐릭터 수 (샘플 데이터)",
        "corps": rows,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--sample", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO if args.verbose or True else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")

    data = sample() if args.sample else collect(args.days, args.limit)
    os.makedirs(os.path.dirname(OUT_FILE), exist_ok=True)
    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    log.info("완료 → %s (%d개 콥)", OUT_FILE, data["corp_count"])


if __name__ == "__main__":
    main()
