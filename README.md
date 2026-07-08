# web-crawling

네이버 지역 검색 오픈API를 이용해 광주광역시 5개 구(동구, 서구, 남구, 북구, 광산구)의
맛집 정보를 수집하여 CSV 파일로 저장하는 프로그램입니다.

## 준비

1. [네이버 개발자센터](https://developers.naver.com/apps/#/register)에서
   애플리케이션을 등록하고 "검색" API 사용 설정을 합니다.
2. 발급받은 Client ID / Client Secret을 `.env` 파일에 채웁니다.

   ```bash
   cp .env.example .env
   # .env 파일을 열어 NAVER_CLIENT_ID / NAVER_CLIENT_SECRET 값을 채워주세요
   ```

3. 의존성을 설치합니다.

   ```bash
   uv sync
   # 또는
   pip install -e .
   ```

## 실행

```bash
uv run main.py
```

기본적으로 5개 구 x 12개 음식 카테고리(맛집/한식/중식/일식/양식/분식/고깃집/국밥/해산물/카페/치킨/술집)
조합으로 검색하여 `gwangju_restaurants.csv` 파일에 결과를 저장합니다.

구/카테고리/출력 경로는 옵션으로 조정할 수 있습니다.

```bash
uv run main.py --districts 동구 서구 --categories 맛집 한식 --output result.csv
```

## 참고

- 네이버 지역 검색 API는 검색어 1건당 최대 5개 결과만 반환하며 페이지네이션을 지원하지 않습니다.
  따라서 구 이름에 다양한 음식 카테고리 키워드를 조합해 여러 번 검색한 뒤 중복(상호명+주소 기준)을
  제거하는 방식으로 커버리지를 넓혔습니다.
- API 일일 호출 한도(기본 25,000회)를 넘지 않도록 요청 사이에 짧은 대기시간을 둡니다.

---

# academy_crawler.py — 대전 서구 관저동 학원·교습소 크롤러

네이버 지도(map.naver.com) 검색 결과를 Playwright로 직접 조작해, 대전광역시 서구 관저동
일대의 학원/교습소 정보를 세부 생활권(동네) x 분야 조합으로 수집하는 프로그램입니다.
오픈API가 아닌 지도 검색 화면을 그대로 크롤링하므로 `.env` 없이 동작합니다.

## 설치

```bash
uv sync
# 또는
pip install -r requirements.txt

# 최초 1회, Playwright용 Chromium 브라우저 설치
playwright install chromium
```

## 실행

```bash
uv run academy_crawler.py
```

기본 실행 시 아래 조건으로 수집합니다.

- 구역: 관저동, 관저동 느리울마을, 관저동 원앙마을, 관저동 구봉마을, 관저초등학교,
  관저중학교, 가온마을, 관저네거리 (파일 상단 `AREAS` 상수)
- 분야: `학원`, `교습소` (과다 요청 방지를 위한 기본값, 파일 상단 `DEFAULT_CATEGORIES` 상수)
- 구역 x 분야 조합당 최대 30건

옵션으로 조정할 수 있습니다.

```bash
uv run academy_crawler.py --areas "관저동,가온마을" --categories "영어학원,수학학원,피아노학원" --max-per-area 20
```

- `--areas`: 세부 구역 목록(콤마 구분). 미지정 시 기본 목록 사용
- `--categories`: 수집할 학원 분야(콤마 구분). 미지정 시 `학원`,`교습소`만 검색
  (전체 후보는 파일 상단 `CATEGORIES` 상수 참고: 영어학원/수학학원/국어학원/입시학원/보습학원/
  피아노학원/미술학원/태권도장/코딩학원 등)
- `--max-per-area`: 구역x분야 조합당 최대 수집 업체 수 (기본값 30)
- `--headless`: 헤드리스 모드로 실행 (기본값은 headful — 안티봇 회피에 더 유리)
- `--output`: 결과 CSV 경로 (기본값 `naver_academies_관저동_{YYYYMMDD_HHMM}.csv`)

결과 CSV는 `utf-8-sig`로 저장되며(엑셀 한글 깨짐 방지), 컬럼 순서는 다음과 같습니다.

```
area, search_category, name, type, category, rating, visitor_review_count, blog_review_count, phone, address
```

같은 업체가 여러 구역/분야 검색에서 중복 수집될 수 있어, `업체명 + 주소` 기준으로 한 번만 저장합니다.

## 셀렉터가 깨졌을 때 (디버깅)

네이버 지도는 CSS 클래스명을 몇 주 단위로 바꾸는 것으로 알려져 있습니다. 이 스크립트는
가급적 오래 유지되는 앵커(iframe 이름, 리스트 컨테이너 id, 화면에 노출되는 한국어 라벨
문자열)에 의존하도록 만들었지만, 그래도 동작하지 않으면 아래 순서로 확인하세요.

1. `--headless` 없이(headful) 실행해서 실제로 검색 결과 페이지가 뜨는지, iframe
   구조(`searchIframe`/`entryIframe`)가 그대로인지 브라우저 창에서 직접 확인합니다.
2. 파일 상단의 셀렉터/정규식 상수(`SEARCH_IFRAME_SELECTOR`, `LIST_CONTAINER_SELECTOR`,
   `LIST_ITEM_SELECTOR`, `NEXT_PAGE_SELECTOR`, `ADDRESS_RE`, `PHONE_RE` 등)를 개발자 도구로
   확인한 실제 마크업에 맞게 갱신합니다.
3. **별점이 노출되지 않을 때**: 네이버는 특정 업종/신규 업체에 별점을 표시하지 않는 경우가
   있습니다. 이 스크립트는 리스트 항목과 상세 패널(entryIframe) 두 곳에서 모두 별점을
   찾아보고, 그래도 없으면 `rating`을 빈 값으로 두고 `visitor_review_count`/
   `blog_review_count`(리뷰 수)로 인기도를 대체 판단하도록 설계되어 있습니다.
4. 페이지네이션 버튼(`NEXT_PAGE_SELECTOR`)의 `aria-label` 문구가 바뀌면 다음 페이지로
   못 넘어갈 수 있습니다. 이 경우 무한 스크롤만으로도 대부분의 결과는 수집되므로 큰 영향은
   없지만, 정확도를 높이려면 실제 aria-label 값으로 상수를 갱신하세요.

## 유의사항

- 네이버 이용약관 및 robots.txt를 확인하고, **개인적·비상업적 학습 용도**로만 사용하세요.
- 수집 결과에는 학원/교습소의 상호·주소·전화번호 등이 포함됩니다. 이런 사업자 정보를
  무단으로 배포하거나 영업/마케팅 목적으로 사용하지 마세요.
- 과도한 요청은 IP 차단을 유발할 수 있습니다. 지연 시간(`polite_sleep`)과 `--max-per-area`
  값을 보수적으로 유지하세요.
- 네이버 페이지 구조는 자주 바뀝니다. 위 "셀렉터가 깨졌을 때" 절을 참고해 상수부를
  주기적으로 점검/갱신하세요.
