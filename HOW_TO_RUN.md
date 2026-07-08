# 실행 가이드 (How to Run)

이 저장소에는 네이버에서 가게/학원 정보를 수집해 CSV로 저장하는 프로그램이 3개 있습니다.
이 문서는 Windows + PowerShell 환경 기준으로, 처음부터 끝까지 그대로 따라 하면 실행되도록
작성했습니다.

| 파일 | 무엇을 하나 | API 키 필요? | 대상 |
|---|---|---|---|
| `main.py` | 네이버 오픈API로 맛집 검색 | 필요 (`.env`) | 광주광역시 맛집 |
| `crawler.py` | 네이버 지도 화면을 직접 크롤링(페이지네이션+캡차 대응) | 불필요 | 광주광역시 맛집 |
| `academy_crawler.py` | 네이버 지도 화면을 직접 크롤링 | 불필요 | 대전 서구 관저동 학원/교습소 |

---

## 0. 시작 전 확인할 것

- OS: Windows, 셸: PowerShell (이 문서의 명령어는 PowerShell 기준입니다)
- Python 3.10 이상 (`.python-version` 파일에 `3.10`으로 고정되어 있음)
- 인터넷 연결 (네이버 접속)
- 패키지 매니저: **uv**를 권장합니다. 이 프로젝트는 `uv`로 이미 설정되어 있고(`uv.lock`,
  `pyproject.toml`), `uv`가 없으면 pip으로도 가능합니다(아래 1-B).

터미널에서 프로젝트 폴더로 이동하세요.

```powershell
cd C:\apps\web_crawling
```

`uv`가 설치되어 있는지 확인:

```powershell
uv --version
```

버전이 출력되면 준비 완료입니다. "찾을 수 없음" 오류가 나면 아래 1-B(pip 방식)를 사용하거나,
https://docs.astral.sh/uv/getting-started/installation/ 안내에 따라 uv를 설치하세요.

---

## 1. 의존성 설치 (최초 1회)

### 1-A. uv 사용 (권장)

```powershell
uv sync
```

`pyproject.toml`에 명시된 `requests`, `python-dotenv`, `playwright`가 `.venv` 가상환경에
자동으로 설치됩니다.

### 1-B. uv 없이 pip 사용

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .
```

(`requirements.txt`는 `academy_crawler.py`/`crawler.py` 실행에 필요한 `playwright`만 담고
있습니다. `main.py`까지 쓰려면 `requests`, `python-dotenv`도 필요하므로 위처럼 `pip install -e .`
로 `pyproject.toml` 전체를 설치하는 것을 권장합니다.)

### 1-C. Playwright 브라우저 설치 (최초 1회, `crawler.py`/`academy_crawler.py`에 필수)

`main.py`(오픈API 방식)만 쓸 거라면 이 단계는 필요 없습니다. 실제 브라우저를 띄워 네이버
지도를 조작하는 `crawler.py`, `academy_crawler.py`를 쓰려면 Chromium을 한 번 설치해야 합니다.

```powershell
# uv 사용시
uv run playwright install chromium

# pip/venv 사용시 (venv 활성화된 상태에서)
playwright install chromium
```

여기까지 하면 설치는 끝입니다. 아래부터는 프로그램별 실행 방법입니다.

---

## 2. main.py — 네이버 오픈API 광주 맛집 크롤러

브라우저를 띄우지 않고 네이버 공식 검색 API를 호출합니다. 가장 안정적이지만, API 특성상
검색어 하나당 최대 5건만 가져옵니다(그래서 구 이름과 음식 카테고리를 조합해 여러 번 검색).

### 2-1. 네이버 API 키 발급 (최초 1회)

1. https://developers.naver.com/apps/#/register 에서 애플리케이션을 등록합니다.
2. 사용할 API로 "검색"을 체크합니다.
3. 발급된 **Client ID / Client Secret**을 복사해 둡니다.

### 2-2. `.env` 파일 설정 (최초 1회)

```powershell
Copy-Item .env.example .env
notepad .env
```

열린 메모장에서 아래처럼 실제 값으로 채우고 저장합니다.

```
NAVER_CLIENT_ID=발급받은_클라이언트_ID
NAVER_CLIENT_SECRET=발급받은_클라이언트_시크릿
```

### 2-3. 실행

```powershell
uv run main.py
```

기본값: 광주 5개 구(동구/서구/남구/북구/광산구) x 음식 카테고리 12종(맛집/한식/중식/일식/양식/
분식/고깃집/국밥/해산물/카페/치킨/술집) 조합으로 검색해 `gwangju_restaurants.csv`에 저장합니다.

옵션으로 범위를 좁힐 수 있습니다.

```powershell
uv run main.py --districts 동구 서구 --categories 맛집 한식 --output result.csv
```

| 옵션 | 설명 | 기본값 |
|---|---|---|
| `--districts` | 검색할 구 목록(공백 구분) | 5개 구 전체 |
| `--categories` | 조합할 음식 키워드(공백 구분) | 12종 전체 |
| `--output` | 결과 CSV 경로 | `gwangju_restaurants.csv` |

---

## 3. crawler.py — 네이버 지도 실크롤링 광주 맛집 크롤러

실제 브라우저(Chromium)를 띄워 map.naver.com 검색 결과를 직접 읽습니다. API 키가 필요 없고,
페이지네이션을 따라가며 더 많은 결과를 모을 수 있지만, 네이버의 캡차(보안 인증)에 걸릴 수
있습니다.

### 3-1. 기본 실행

```powershell
uv run crawler.py
```

브라우저 창이 뜨는 것이 정상입니다(안티봇 회피를 위해 기본값이 headful, 즉 창이 보이는
모드입니다). 기본값으로 광주광역시 5개 구를 각각 `"광주광역시 {구} 맛집"`으로 검색해 구당
최대 20건을 수집하고, 완료되면 창이 자동으로 닫힙니다.

### 3-2. 옵션으로 범위/속도 조정

```powershell
# 도시/동네/수량 지정
uv run crawler.py 광주광역시 --neighborhoods 동구,서구 --max-per-neighborhood 30

# 주소 조회(상세페이지 클릭)를 생략 - 더 빠르고 캡차 위험이 적음
uv run crawler.py --no-address

# 헤드리스(창 없이) 실행 - 캡차가 뜨면 직접 풀 수 없으니 주의
uv run crawler.py --headless
```

| 옵션 | 설명 | 기본값 |
|---|---|---|
| `city` (위치 인자) | 대상 도시 | `광주광역시` |
| `--neighborhoods` | 동네 목록(콤마 구분) | 도시별 기본 5개 구 |
| `--max-per-neighborhood` | 동네당 최대 수집 건수 | 20 |
| `--headless` | 창 없이 실행 | 꺼짐(창 보임) |
| `--no-address` | 주소 조회 클릭 생략 | 꺼짐(주소 조회함) |
| `--output` | 결과 CSV 경로 | `naver_restaurants_{도시}_{시각}.csv` |

결과 CSV 컬럼: `city, neighborhood, name, category, rating, review_count, address`

### 3-3. 캡차(보안 인증)가 뜨면?

네이버 지도는 짧은 시간에 클릭이 몰리면 보안 인증 화면을 띄웁니다. 이 스크립트는 캡차를
감지하면 이후 클릭이 필요한 동작(주소 조회, 다음 페이지 이동)만 멈추고, 이미 화면에 로드된
목록 정보(이름/카테고리/평점/리뷰수)는 계속 수집합니다. 전체 데이터가 필요하면:

- `--headless` 없이 실행해서 뜬 창에서 캡차를 직접 풀고 다시 실행하거나,
- `--max-per-neighborhood`를 낮추고 나눠서 여러 번 실행하거나,
- 주소가 필요 없다면 `--no-address`로 클릭 자체를 없애세요.

---

## 4. academy_crawler.py — 대전 서구 관저동 학원·교습소 크롤러

`crawler.py`와 같은 방식(Playwright + map.naver.com 직접 크롤링)으로, 관저동 세부
구역(동네) x 학원 분야 조합을 검색합니다.

### 4-1. 기본 실행

```powershell
uv run academy_crawler.py
```

기본값: 관저동 세부 구역 8곳(관저동/느리울마을/원앙마을/구봉마을/관저초등학교/관저중학교/
가온마을/관저네거리) x 분야 2종(`학원`, `교습소`) 조합으로 검색해 조합당 최대 30건을 수집하고,
`naver_academies_관저동_{시각}.csv`에 저장합니다.

### 4-2. 옵션으로 범위 조정

```powershell
uv run academy_crawler.py --areas "관저동,가온마을" --categories "영어학원,수학학원,피아노학원" --max-per-area 20
```

| 옵션 | 설명 | 기본값 |
|---|---|---|
| `--areas` | 세부 구역 목록(콤마 구분) | 관저동 세부 구역 8곳 |
| `--categories` | 학원 분야(콤마 구분) | `학원`, `교습소` |
| `--max-per-area` | 구역x분야 조합당 최대 수집 건수 | 30 |
| `--headless` | 창 없이 실행 | 꺼짐(창 보임) |
| `--output` | 결과 CSV 경로 | `naver_academies_관저동_{시각}.csv` |

결과 CSV 컬럼: `area, search_category, name, type, category, rating, visitor_review_count,
blog_review_count, phone, address`

### ⚠️ 4-3. 현재 알려진 문제 (실행 전에 꼭 읽어주세요)

실제 map.naver.com에 대해 라이브로 테스트한 결과, 이 파일은 **정상 동작하지 않을 가능성이
높습니다.** 원인은 이렇습니다.

- `crawler.py`는 최근 아래와 같은 문제들이 실제로 확인되어 수정이 반영되었습니다.
  - 검색 결과 iframe이 `name` 속성이 아니라 `id="searchIframe"`으로 되어 있어, `iframe[name=...]`
    셀렉터로는 절대 찾아지지 않고 계속 타임아웃이 남 → `iframe#searchIframe` + URL 기반 프레임
    탐색으로 수정됨.
  - 네이버가 캡차(보안 인증)를 띄우는 경우가 실제로 있음 → 캡차 감지/우회 로직이 추가됨.
  - 페이지네이션 버튼은 `aria-label="다음페이지"`가 아니라 `span.place_blind` 텍스트
    "다음페이지"로 찾아야 함 → 수정됨.
- `academy_crawler.py`는 아직 이 수정이 반영되지 않은 **이전 버전의 방식**을 그대로 쓰고
  있어서, 실행하면 `searchIframe`을 못 찾고 매 검색어마다 재시도 3회 후 스킵되어 **결과가
  0건으로 나올 가능성이 큽니다.**

지금 바로 정상 동작하는 크롤러가 필요하면 **3번 `crawler.py`**를 우선 사용하시고, 원하시면
`academy_crawler.py`에도 같은 수정을 적용해 드릴 수 있으니 말씀해 주세요.

---

## 5. 결과 파일 확인하기

- 모든 CSV는 실행한 폴더(`C:\apps\web_crawling`)에 생성됩니다.
- 인코딩은 `utf-8-sig`라서 엑셀로 더블클릭해서 열어도 한글이 깨지지 않습니다.
- `.gitignore`에 `*.csv`가 포함되어 있어 생성된 결과 파일은 git에 커밋되지 않습니다(의도된
  동작입니다 — 개인 수집 데이터를 실수로 커밋/공유하지 않도록).

---

## 6. 자주 겪는 문제

| 증상 | 원인/해결 |
|---|---|
| `playwright._impl._errors.Error: Executable doesn't exist` | 1-C 단계(`playwright install chromium`)를 안 했을 때 나옵니다. 실행하세요. |
| 콘솔에 한글이 `????` 로 깨져 보임 | 실제 데이터는 정상입니다. PowerShell 콘솔 코드페이지 문제이므로, CSV를 엑셀로 열어 확인하세요. |
| `iframe[name=...]` 관련 타임아웃/0건 수집 | 4-3 참고. `academy_crawler.py`의 알려진 이슈입니다. |
| 캡차(보안 인증) 화면이 뜸 | 3-3 참고. `--headless` 없이 실행해 직접 풀거나, 요청량(`--max-per-*`)을 줄이세요. |
| `NAVER_CLIENT_ID / ... 환경변수가 설정되지 않았습니다` | `main.py`용 `.env`를 아직 안 채운 것입니다. 2-2 참고. |

---

## 7. 사용 시 유의사항

- 네이버 이용약관 및 robots.txt를 확인하고, **개인적·비상업적 학습 용도**로만 사용하세요.
- 수집 데이터에는 상호명·주소·전화번호 등이 포함될 수 있습니다. 무단 배포나 영업/마케팅
  목적으로 사용하지 마세요.
- 과도한 요청은 IP 차단/캡차를 유발합니다. `--max-per-neighborhood`, `--max-per-area` 값을
  보수적으로 유지하고, 필요 이상으로 자주 실행하지 마세요.
