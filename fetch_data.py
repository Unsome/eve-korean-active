#!/usr/bin/env python3
"""
EVE Online 한인 코퍼레이션 액티브 - 데이터 수집

액티브 = 킬메일에 '공격자'로 등장한, 킬 당시 해당 콥 소속이던 고유 캐릭터 수.

입력  corps.json          대상 콥 목록
상태  data/activity.json  콥별·날짜별 액티브 캐릭터 ID (추이 계산의 원본, 저장소에 커밋됨)
출력  site/data.json      순위 탭 (최근 7일)
      site/history.json   추이 탭 (상위 5개 콥의 일간/주간/월간)

날짜 경계는 EVE 시간(UTC) = 한국시간 오전 9시.

  python fetch_data.py            정상 수집
  python fetch_data.py --limit 5  앞 5개 콥만, 결과는 저장하지 않음 (동작 확인용)
"""
from __future__ import annotations
import argparse, json, logging, os, random, sys, time
from datetime import date, datetime, timedelta, timezone

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
CORPS_FILE    = os.path.join(HERE, "corps.json")
ACTIVITY_FILE = os.path.join(HERE, "data", "activity.json")
DATA_FILE     = os.path.join(HERE, "site", "data.json")
HISTORY_FILE  = os.path.join(HERE, "site", "history.json")

ZKB = "https://zkillboard.com/api"
ESI = "https://esi.evetech.net/latest"
UA = "eve-korean-active-ranking/2.0 (+https://github.com/Unsome/eve-korean-active)"

WINDOW_DAYS = 7
TOP_N = 5                  # 추이 탭에 표시할 콥 수
BACKFILL_MONTHS = 12       # 상위권 콥은 이만큼 과거 달까지 소급
ZKB_DELAY = 1.05           # zKillboard 요청 간격(초)
ZKB_PAGE = 200             # 페이지당 킬메일 수
MAX_PAGES = 100
MAX_FAIL_RATIO = 0.2       # 이보다 많이 실패하면 배포하지 않고 기존 사이트를 유지
KEEP_DAILY, KEEP_WEEKLY = 90, 53

log = logging.getLogger("fetch")


class FetchError(Exception):
    """조회 실패. '킬 0건'과 반드시 구분해야 한다."""


# ---------------------------------------------------------------- HTTP
def get_json(sess, url, tries=6):
    reason = ""
    for attempt in range(tries):
        wait = 2 ** (attempt + 1) + random.random()
        try:
            r = sess.get(url, timeout=30)
            if r.status_code == 200:
                return r.json()
            reason = f"HTTP {r.status_code}"
            if r.status_code in (400, 401, 403, 404):
                break
            retry_after = r.headers.get("Retry-After", "")
            if retry_after.isdigit():
                wait = min(int(retry_after) + 1, 120)
        except (requests.RequestException, ValueError) as e:
            reason = type(e).__name__
        if attempt < tries - 1:
            log.warning("%s → %s, %.0f초 후 재시도", url, reason, wait)
            time.sleep(wait)
    raise FetchError(f"{url} → {reason}")


def zkb_kills(sess, corp_id, period):
    """period 예: 'pastSeconds/604800', 'year/2026/month/11'"""
    out = []
    for page in range(1, MAX_PAGES + 1):
        kills = get_json(sess, f"{ZKB}/kills/corporationID/{corp_id}/{period}/page/{page}/")
        time.sleep(ZKB_DELAY)
        if not isinstance(kills, list):
            raise FetchError(f"zKillboard 응답 형식 이상 (콥 {corp_id})")
        for km in kills:
            if "attackers" not in km:      # 예전 응답 형식이면 ESI 에서 상세를 받는다
                km = get_json(sess, f"{ESI}/killmails/{km['killmail_id']}/{km['zkb']['hash']}/")
            out.append(km)
        if len(kills) < ZKB_PAGE:
            return out
    raise FetchError(f"콥 {corp_id} {period}: 페이지 상한 초과")


def alliance_names(sess, ids):
    if not ids:
        return {}
    try:
        r = sess.post(f"{ESI}/universe/names/", json=sorted(ids), timeout=30)
        r.raise_for_status()
        return {e["id"]: e["name"] for e in r.json()}
    except (requests.RequestException, ValueError) as e:
        log.warning("얼라이언스 이름 조회 실패: %s", e)
        return {}


# ---------------------------------------------------------------- 집계
def kill_time(km):
    return datetime.fromisoformat(km["killmail_time"].replace("Z", "+00:00"))


def members_on(km, corp_id):
    return {a["character_id"] for a in km["attackers"]
            if a.get("corporation_id") == corp_id and a.get("character_id")}


def add_days(entry, kills, corp_id):
    """킬메일을 날짜별 캐릭터 집합에 합친다. 같은 킬을 여러 번 넣어도 결과는 같다."""
    for km in kills:
        chars = members_on(km, corp_id)
        if chars:
            entry["days"].setdefault(kill_time(km).date().isoformat(), set()).update(chars)


def unique_between(entry, start: date, end: date):
    """start~end(양끝 포함) 고유 캐릭터 수"""
    s, e = start.isoformat(), end.isoformat()
    return len(set().union(*(c for d, c in entry["days"].items() if s <= d <= e)))


def add_months(d: date, n: int):
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    return date(y, m + 1, 1)


def backfill(sess, corp_id, entry, today: date):
    start = add_months(today, -BACKFILL_MONTHS)
    month = start
    while month <= today:
        add_days(entry, zkb_kills(sess, corp_id, f"year/{month.year}/month/{month.month}"), corp_id)
        month = add_months(month, 1)
    entry["since"] = start.isoformat()


def build_history(top, activity, now):
    today = now.date()
    entries = [activity[r["corporation_id"]] for r in top]
    since = date.fromisoformat(max(e["since"] for e in entries))   # 항상 어느 달의 1일

    daily = [d for i in range(KEEP_DAILY - 1, -1, -1) if (d := today - timedelta(days=i)) >= since]
    monday = today - timedelta(days=today.weekday())
    weekly = [w for i in range(KEEP_WEEKLY - 1, -1, -1) if (w := monday - timedelta(weeks=i)) >= since]
    monthly, m = [], since
    while m <= today:
        monthly.append(m)
        m = add_months(m, 1)

    return {
        "generated_at": now.isoformat(timespec="seconds"),
        # 각 구간의 시작일. 마지막 구간은 항상 진행 중(미완료)이다.
        "daily": [d.isoformat() for d in daily],
        "weekly": [d.isoformat() for d in weekly],
        "monthly": [d.isoformat() for d in monthly],
        "corps": [{
            **{k: r[k] for k in ("corporation_id", "name", "ticker", "rank", "active_members")},
            "previous_7d": unique_between(e, today - timedelta(days=14), today - timedelta(days=8)),
            "series": {
                "daily": [unique_between(e, d, d) for d in daily],
                "weekly": [unique_between(e, d, d + timedelta(days=6)) for d in weekly],
                "monthly": [unique_between(e, d, add_months(d, 1) - timedelta(days=1)) for d in monthly],
            },
        } for r, e in zip(top, entries)],
    }


# ---------------------------------------------------------------- 파일
def load_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def load_activity():
    return {int(cid): {**e, "days": {d: set(c) for d, c in e["days"].items()}}
            for cid, e in load_json(ACTIVITY_FILE, {}).items()}


def save_activity(activity):
    """하루 = 한 줄로 써서 커밋 차이를 작게 유지한다."""
    blocks = []
    for cid, e in sorted(activity.items()):
        days = ",\n".join(f'  "{d}": {json.dumps(sorted(c), separators=(",", ":"))}'
                          for d, c in sorted(e["days"].items()))
        blocks.append(f' "{cid}": {{"since": {json.dumps(e["since"])}, "last_ok": {json.dumps(e["last_ok"])}, '
                      f'"days": {{\n{days}\n }}}}')
    os.makedirs(os.path.dirname(ACTIVITY_FILE), exist_ok=True)
    with open(ACTIVITY_FILE, "w", encoding="utf-8", newline="\n") as f:
        f.write("{\n" + ",\n".join(blocks) + "\n}\n")


# ---------------------------------------------------------------- 메인
def collect_corp(sess, corp, entry, now):
    cid = corp["corporation_id"]
    info = get_json(sess, f"{ESI}/corporations/{cid}/")
    cutoff = now - timedelta(days=WINDOW_DAYS)
    kills = [k for k in zkb_kills(sess, cid, f"pastSeconds/{WINDOW_DAYS * 86400}") if kill_time(k) >= cutoff]

    # 7일 넘게 수집이 끊겼으면 빈 구간이 생긴 것 → 상위권일 때 다시 소급하도록 표시
    if entry["last_ok"] and datetime.fromisoformat(entry["last_ok"]) < cutoff:
        entry["since"] = None
    add_days(entry, kills, cid)
    entry["last_ok"] = now.isoformat(timespec="seconds")

    return {
        "corporation_id": cid,
        "name": info["name"],
        "ticker": info["ticker"],
        "alliance_id": info.get("alliance_id"),
        "total_members": info["member_count"],
        "active_members": len(set().union(*(members_on(k, cid) for k in kills))),
        "kills_7d": len(kills),
        "closed": corp.get("closed", False) or info["member_count"] == 0,
        "zkb_url": f"https://zkillboard.com/corporation/{cid}/",
    }


def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except AttributeError:
            pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")

    corps = load_json(CORPS_FILE, [])
    if args.limit:
        corps = corps[:args.limit]
    previous = {r["corporation_id"]: r for r in load_json(DATA_FILE, {}).get("corps", [])}
    activity = load_activity()
    now = datetime.now(timezone.utc)
    sess = requests.Session()
    sess.headers.update({"User-Agent": UA, "Accept": "application/json"})

    rows, failed = [], []
    for i, corp in enumerate(corps, 1):
        cid = corp["corporation_id"]
        entry = activity.setdefault(cid, {"since": None, "last_ok": None, "days": {}})
        try:
            row = collect_corp(sess, corp, entry, now)
            log.info("[%d/%d] %s: 액티브 %d, 킬 %d", i, len(corps), row["name"], row["active_members"], row["kills_7d"])
        except FetchError as e:
            failed.append(cid)
            log.error("[%d/%d] %s 실패: %s", i, len(corps), corp["name"], e)
            if cid not in previous:
                continue
            row = {**previous[cid], "stale": True}   # 0명으로 만들지 않고 직전 값을 유지
        rows.append(row)

    if len(failed) > len(corps) * MAX_FAIL_RATIO:
        sys.exit(f"{len(corps)}개 중 {len(failed)}개 콥 조회 실패 - 기존 사이트를 유지하고 중단합니다.")

    names = alliance_names(sess, {r["alliance_id"] for r in rows if r["alliance_id"]})
    for r in rows:
        old = previous.get(r["corporation_id"], {})
        same = old.get("alliance_id") == r["alliance_id"]
        r["alliance"] = names.get(r["alliance_id"], old.get("alliance", "") if same else "")
    rows.sort(key=lambda r: (-r["active_members"], -r["kills_7d"], r["name"].lower()))
    for i, r in enumerate(rows, 1):
        r["rank"] = i

    if args.limit:
        log.info("--limit 실행이므로 저장하지 않습니다.")
        return

    top = rows[:TOP_N]
    history = None
    try:
        for r in top:
            cid = r["corporation_id"]
            if activity[cid]["since"] is None:
                log.info("%s: 과거 %d개월 소급 수집 (최초 1회)", r["name"], BACKFILL_MONTHS)
                backfill(sess, cid, activity[cid], now.date())
        history = build_history(top, activity, now)
    except FetchError as e:
        log.error("소급 수집 실패, 추이는 다음 실행에서 갱신: %s", e)

    save_json(DATA_FILE, {"generated_at": now.isoformat(timespec="seconds"), "window_days": WINDOW_DAYS,
                          "corp_count": len(rows), "failed_count": len(failed), "corps": rows})
    if history:
        save_json(HISTORY_FILE, history)
    save_activity(activity)
    log.info("완료: %d개 콥, 실패 %d개", len(rows), len(failed))


if __name__ == "__main__":
    main()
