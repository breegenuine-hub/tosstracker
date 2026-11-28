# tosstracker — 토스·배민·쿠팡·컬리 실험/개편 로그

토스·배민·쿠팡·컬리의 **기술블로그 글 / 앱스토어 릴리즈 노트 / Play 스토어 업데이트 / 업계 뉴스 / 웹 화면 변화**를
월·수·금 10:00(KST)에 자동으로 모아 Google Sheets `raw_수집로그` 탭에 쌓는 프로그램입니다.
GitHub Actions + Google Sheets 조합이라 **서버비 0원**이고, PC를 켜 둘 필요도 없습니다.

여기에 더해, **안드로이드 공기계를 USB-C로 PC에 꽂아 두고 앱 화면을 자동 캡처·비교**하는
`android_capture.py` 가 함께 들어 있습니다(선택 기능, 폰과 내 PC가 필요).
서버로는 볼 수 없는 **앱 안쪽 화면(홈·추천·배너)** 의 변화를 잡는 용도입니다.
→ 세팅·자동 실행은 `docs/안드로이드-ADB-앱-자동캡처-가이드.md` 참고

수집하는 것(자동)과 해석하는 것(사람/AI)을 분리했습니다. 시트에는 **"무엇이 바뀌었나"(사실)** 만 쌓이고,
`추정 가설`·`추정 KPI` 열은 비어 있습니다 — 그건 나중에 다이제스트에서 채우는 자리입니다.

---

## 폴더 구성

```
tosstracker/
├─ .github/workflows/track.yml   # 월·수·금 10:00 KST 자동 실행 (수동 실행 버튼 포함)
├─ config.yaml                   # ★ 추적 대상은 여기만 고치면 됩니다
├─ main.py                       # 진입점(블로그·스토어·뉴스·웹)
├─ android_capture.py            # ★ 안드로이드 공기계 앱 화면 자동 캡처(선택 기능)
├─ android_config.yaml           # ★ 캡처할 앱·대기시간 설정 (여기만 고치면 됩니다)
├─ collectors/
│  ├─ rss.py        기술블로그 RSS (토스·배민·컬리)
│  ├─ news.py       Google News 키워드 뉴스
│  ├─ itunes.py     iOS 앱 버전·릴리즈 노트·스크린샷 URL
│  ├─ play.py       Play 스토어 "새로운 기능" 텍스트
│  └─ snapshot.py   웹 화면 스크린샷 + 변경 감지 (Playwright)
├─ lib/
│  ├─ dedupe.py     중복 제거 (data/seen.json)
│  ├─ diff.py       픽셀 변화율 + 텍스트 해시 비교
│  ├─ sheets.py     Google Sheets 적재
│  ├─ fetch.py      재시도 포함 HTTP 요청
│  └─ text.py       HTML 정리
├─ tests/           폰 없이 돌리는 테스트 (가짜 adb 포함)
├─ data/seen.json    중복 제거 상태 (자동 커밋되어 보존됨)
└─ output/           수동 실행 결과 JSON·CSV·캡처 (git 에는 안 올라감)
```

---

## 5분 셋업

### 1️⃣ GitHub에 public 저장소 만들기 (1분)

1. <https://github.com/new> 접속
2. **Repository name**: `tosstracker` / **Public** 선택 (Public 이어야 Actions 무료·무제한)
3. `Create repository` → 다음 화면에서 **"uploading an existing file"** 클릭
4. 이 폴더(`tosstracker`) 안의 파일을 **전부** 끌어다 놓고 `Commit changes`
   - ⚠️ `.github` 폴더가 빠지면 자동 실행이 안 됩니다. 숨김 폴더라 안 보이면, 아래 "폴더째 올리기" 참고.

<details>
<summary>폴더째 올리기(터미널이 편할 때)</summary>

```bash
cd tosstracker
git init && git add . && git commit -m "init"
git branch -M main
git remote add origin https://github.com/<본인아이디>/tosstracker.git
git push -u origin main
```
</details>

### 2️⃣ Google Sheet 만들기 (1분)

1. <https://sheets.google.com> → 새 스프레드시트 → 이름 `실험·개편 로그`
2. 아래쪽 `+` 로 탭을 추가하고 이름을 **`raw_수집로그`** 로 (프로그램이 자동으로 만들 수도 있지만 미리 있으면 확실합니다)
3. 주소창의 ID 를 복사: `docs.google.com/spreadsheets/d/`**`이부분`**`/edit` → 이게 `SHEET_ID`

### 3️⃣ 서비스 계정 만들기 (2분)

1. <https://console.cloud.google.com> → 프로젝트 새로 만들기(이름 아무거나)
2. **API 및 서비스 → 라이브러리** → `Google Sheets API` 검색 → **사용 설정**
3. **IAM 및 관리자 → 서비스 계정 → 서비스 계정 만들기** → 이름 `tracker` → `완료`
4. 만든 계정 클릭 → **키 → 키 추가 → JSON** → 다운로드 (이 JSON 파일이 비밀번호입니다)
5. 그 JSON 안의 `"client_email"` 값(예: `tracker@xxx.iam.gserviceaccount.com`)을 복사
6. 2️⃣의 스프레드시트 → **공유** → 그 이메일을 **편집자**로 추가

### 4️⃣ GitHub Secrets 등록 (1분)

저장소 → **Settings → Secrets and variables → Actions → New repository secret**

| 이름 | 값 |
|---|---|
| `GOOGLE_SERVICE_ACCOUNT_JSON` | 내려받은 JSON 파일을 메모장으로 열어 **전체 복사**해 붙여넣기 (`{` 부터 `}` 까지) |
| `SHEET_ID` | 2️⃣에서 복사한 시트 ID |
| `SLACK_WEBHOOK` (선택) | Slack Incoming Webhook 주소. 없으면 알림만 생략 |

### 5️⃣ 한 번 수동 실행 (30초)

저장소 상단 **Actions** 탭 → 왼쪽 `tracker` → **Run workflow** → 초록 버튼.
2~3분 뒤 초록 체크가 뜨면 시트의 `raw_수집로그` 탭에 행이 쌓여 있습니다.

그 다음부터는 **월·수·금 오전 10시(KST)** 에 자동으로 돕니다.

---

## 📱 안드로이드 공기계로 앱 화면 캡처 (선택)

블로그·스토어·뉴스만으로는 **앱 안쪽 화면(홈 배너, 추천 순서, 이벤트 팝업)** 의 변화가 안 보입니다.
안 쓰는 안드로이드 폰 한 대를 USB-C로 PC에 꽂아 두면, 정해진 시간에 4개 앱 화면을 자동으로
찍어서 **직전 실행과 픽셀·텍스트를 비교한 요약 Markdown** 을 만들어 줍니다.

```bash
# 준비: adb(platform-tools) 설치 + 폰의 USB 디버깅 켜기 → docs/안드로이드-ADB-앱-자동캡처-가이드.md
cd tosstracker
python3 android_capture.py --list                 # 연결된 폰과 앱 설치 상태 확인
python3 android_capture.py                        # 설정된 앱 전부 캡처(기본: 배민·쿠팡·컬리·토스)
python3 android_capture.py --only toss,baemin     # 일부만
python3 android_capture.py --scrolls 1             # 스크롤 횟수 줄이기(빠르게)
python3 android_capture.py --self-test            # 폰 없이 테스트만(19개)
```

결과는 `output/android_YYYYMMDD/run_HHMMSS/` 에 앱별 PNG·TXT·XML 로 쌓이고,
같은 폴더의 `summary_YYYYMMDD-HHMMSS.md` 에 **바뀐 화면만 표로** 정리됩니다.

| 판정 | 의미 |
|---|---|
| `OK` | 정상 캡처 · 직전 실행과 비교함 |
| `FLAG_SECURE_BLOCKED` | 앱이 보안 화면으로 가려 캡처가 검게 나옴(**토스 등은 정상 동작**) — 비교에서 제외 |
| `UNIFORM_BLANK` | 흰/단색 로딩 화면 — 비교에서 제외 |

- 필요한 것: `adb` + `Pillow` 뿐. 새로 설치할 무거운 패키지(Appium·numpy 등)는 없습니다.
- 화면 전환 사이 대기는 **1.8~3.5초 랜덤**(`android_config.yaml`) — 고정 대기보다 빠르고, 사람 손 속도에 가깝습니다.
- 앱 하나가 말을 안 들어도 `app_timeout`(기본 180초)에서 끊고 다음 앱으로 넘어갑니다.

---

## 내 PC에서 먼저 확인하기

```bash
cd tosstracker
pip install -r requirements.txt
python main.py --dry-run            # 시트에 쓰지 않고 수집만 → output/ 에 JSON·CSV 저장
python main.py --dry-run --only rss,itunes     # 일부 수집기만
python main.py --dry-run --verbose            # 상세 로그
python main.py                                # 실제 시트 적재 (SHEET_ID 환경변수 필요)
```

`--dry-run` 결과는 `output/items_<날짜시각>.json` · `.csv` · `summary_<날짜시각>.json` 로 저장됩니다.
두 번 연속 실행하면 **두 번째는 신규 0건**이 나오는 것이 정상입니다(중복 제거 작동).
(단, `--dry-run` 은 `data/seen.json` 을 바꾸지 않습니다. 상태까지 갱신하려면 `--save-state`.)

웹 화면 스냅샷까지 쓰려면 한 번만:

```bash
pip install playwright && python -m playwright install --with-deps chromium
python main.py --dry-run --only snapshot
```

---

## 자주 하는 수정

- **추적 대상 추가/삭제**: `config.yaml` 의 `companies` 만 수정 (RSS 주소, `itunes_id`, `play_id`, `web`)
- **뉴스 키워드 바꾸기**: `config.yaml` 의 `news_queries`
- **실행 요일/시간 바꾸기**: `.github/workflows/track.yml` 의 `cron` (UTC 기준! KST 10:00 = UTC 01:00)
- **스냅샷 빼고 가볍게 돌리기**: workflow 의 Run collectors 를 `python main.py --verbose --only rss,itunes,play,news` 로
- **배민 RSS 프록시 끄기**: `config.yaml` 의 `rss_fallback: rss2json` 줄 삭제 (직접 요청만 시도)

## 문제 해결

| 증상 | 원인 / 해결 |
|---|---|
| 시트에 아무것도 안 쌓임 | `SHEET_ID` 오타, 또는 서비스 계정 이메일에 시트 **편집자** 공유를 안 함 |
| 로그에 `403` (배민 기술블로그) | 우아한형제들 블로그가 데이터센터 IP(GitHub Actions 러너 포함)를 Cloudflare로 막습니다. `config.yaml` 의 `rss_fallback: rss2json` 이 켜져 있으면 자동으로 프록시를 거쳐 **정상 수집**됩니다. 끄려면 그 한 줄을 지우면 됩니다(그때는 배민 RSS만 건너뛰고 뉴스·Play 노트로 커버) |
| 로그에 `Playwright 미설치` | 웹 스냅샷만 건너뜁니다. 나머지는 정상 |
| 2~3개월 조용함 | GitHub은 **60일 무활동 시 스케줄을 자동 중지**합니다. Actions 탭에서 `Run workflow` 한 번 눌러 주세요 |
| 시트 열 이름이 다름 | 첫 실행이 자동으로 헤더를 넣습니다. 기존 내용이 있으면 지우고 다시 실행 |
| `android_capture.py`: `adb 를 찾지 못했습니다` | platform-tools 미설치 또는 PATH 미등록 — 가이드 3장 |
| `android_capture.py`: `unauthorized` | 폰 화면의 USB 디버깅 허용 팝업에서 [허용] — 가이드 4장 |
| 토스 캡처가 새까맣다 | 보안 화면(FLAG_SECURE)이라 정상. 판정 라벨 `FLAG_SECURE_BLOCKED` — 가이드 7장 |

## 지켜야 할 선 (중요)

- 서비스 계정 JSON·Slack webhook 은 **GitHub Secrets 에만**. 파일로 커밋하지 마세요(저장소가 public 입니다).
- 시트에는 공개 정보만 쌓입니다. 계정 정보·결제 내역·위치는 넣지 않습니다.
- 앱 내부 실험 플래그·로그인 세션은 수집하지 않습니다(약관 위반·계정 위험).
- **안드로이드 캡처는 본인 소유 기기·본인 계정으로만** 합니다. 로그인 자동화·자동 주문·결제는 하지 않습니다.
- 캡처 파일에는 주소·카드·계좌 같은 개인정보가 찍힐 수 있습니다. `output/` 를 통째로 공유하지 마세요(가이드 11장).
- Google News RSS 는 개인·비상업 용도 제한이 있습니다. 외부 배포용으로 쓰지 마세요.
- `rss_fallback: rss2json` 은 **공개된 블로그 피드 주소만** 외부 변환 서비스에 넘깁니다(로그인 정보 없음). 민감한 피드에는 쓰지 마세요.

자세한 배경·설계 근거는 `docs/토스·배민-추적-서버-가이드.md`,
안드로이드 캡처 설정·자동 실행은 `docs/안드로이드-ADB-앱-자동캡처-가이드.md` 참고.
