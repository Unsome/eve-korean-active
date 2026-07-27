# 이브온라인 한인 코퍼레이션 액티브 순위

서원정 사이트의 "액티브 순 정렬"을 대체하는 정적 웹페이지입니다.
매일 자동으로 zKillboard + ESI 에서 데이터를 받아 **액티브 순위**를 보여줍니다.

**액티브 정의** — 최근 7일간 killboard 킬메일에 *공격자(attacker)* 로 등장한
해당 코퍼레이션 소속 고유 캐릭터 수.

---

## 구성

| 파일 | 역할 |
|------|------|
| `corps.json` | 대상 콥 목록(콥 ID). 이미 80개가 채워져 있음 |
| `fetch_corps.py` | seowonjung.com 에서 콥 목록을 다시 긁어 `corps.json` 갱신 (가끔 1회) |
| `fetch_data.py` | **매일 실행.** zKillboard+ESI 조회 → `site/data.json` 생성 |
| `site/index.html` | 웹페이지 (data.json 을 읽어 랭킹 표시) |
| `site/data.json` | 생성된 데이터 (자동 갱신) |
| `.github/workflows/update.yml` | GitHub Actions: 매일 갱신 + Pages 배포 |

`site/` 폴더 하나만 웹에 올리면 사이트가 됩니다. 백엔드 서버는 필요 없습니다.

---

## 로컬에서 먼저 확인

```bash
pip install -r requirements.txt

# UI만 빠르게 보기 (네트워크 없이 가짜 데이터)
python fetch_data.py --sample

# 실제 데이터 수집 (처음엔 킬메일이 많아 수 분 걸릴 수 있음)
python fetch_data.py            # 앞부분만 테스트하려면  --limit 5

# 브라우저로 확인
cd site && python -m http.server 8000   # → http://localhost:8000
```

> `index.html` 을 파일로 직접 열지 말고 반드시 웹서버(`http.server`)로 여세요.
> `fetch()` 가 `file://` 에서는 막힙니다.

---

## 인터넷에 공개하는 법 (누구나 접속)

### 방법 A. GitHub Pages — 무료·서버 불필요 (추천)

1. GitHub 에 새 저장소를 만들고 이 폴더 전체를 push.
2. 저장소 **Settings → Pages → Build and deployment → Source** 를 **GitHub Actions** 로 설정.
3. **Settings → Actions → General → Workflow permissions** 에서 read/write 허용.
4. **Actions** 탭에서 `Update ranking & deploy` 를 한 번 수동 실행(Run workflow).
5. 완료되면 `https://<사용자명>.github.io/<저장소명>/` 에서 누구나 볼 수 있습니다.

이후 매일 UTC 18:00(한국 새벽 3시)에 자동으로 데이터를 갱신·재배포합니다.
갱신 시각은 `update.yml` 의 `cron` 값으로 조절하세요.

### 방법 B. 직접 서버(VPS) + cron

```bash
# nginx 등으로 site/ 폴더를 정적 서빙
# crontab -e 에 매일 갱신 등록 (예: 새벽 3시)
0 3 * * *  cd /path/to/eve-korean-active && /usr/bin/python3 fetch_data.py >> update.log 2>&1
```

`site/` 를 웹루트로 지정하면 끝입니다.

---

## 참고 / 주의

- **첫 실행은 느릴 수 있습니다.** 콥별로 7일치 킬메일을 ESI 에서 하나씩 여니까요.
  킬메일은 불변이라 `cache/` 에 저장되어 다음날부터는 새 킬메일만 받아 빨라집니다.
- zKillboard 는 식별 가능한 **User-Agent** 를 요구합니다. `fetch_data.py` 상단
  `UA` 값의 연락처를 본인 것으로 바꿔 두세요. (rate limit 도 준수하도록 되어 있음)
- 콥이 새로 생기거나 없어지면 `python fetch_corps.py` 로 목록을 갱신하세요.
- `total_members`(총 멤버)는 ESI 공개 정보 기준이며, 액티브 수와는 다른 지표입니다.
