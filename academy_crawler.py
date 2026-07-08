"""네이버 지도(map.naver.com)에서 대전광역시 서구 관저동 일대 학원·교습소 정보를
세부 생활권(동네) x 분야 조합으로 검색해 CSV로 저장한다.

crawler.py(맛집 크롤러)에서 실측으로 검증된 것과 같은 접근 방식을 쓴다.
  1) iframe id(searchIframe/entryIframe), 리스트 컨테이너 id(#_pcmap_list_scroll_container)처럼
     오래 유지되는 구조적 앵커를 우선 사용한다. 실제 DOM에는 iframe에 name 속성이 아니라
     id 속성만 있어 `iframe[name=...]` 셀렉터는 매칭되지 않는다(id 셀렉터 + URL 기반 프레임
     탐색을 함께 써야 한다).
  2) 해시 클래스 대신 "role=button" 같은 의미 속성이나, "주소"/"다음페이지"/"리뷰" 같은
     화면에 노출되는 한국어 라벨 문자열을 기준으로 탐색한다.
  3) 이름/카테고리는 "각 항목의 첫 번째 role=button 링크 안에 <span>이 이름 → (배지) → 분야
     순서로 온다"는 구조적 위치를 이용해 해시 클래스 없이 추출한다.
  4) 네이버 지도는 짧은 시간에 클릭이 몰리면 보안 인증(캡차)을 띄운다. 감지되면 이후
     클릭 기반 동작(상세 정보 조회, 다음 페이지 이동)을 모두 건너뛰고 리스트 정보만 모은다.
그래도 마크업이 크게 바뀌면 동작하지 않을 수 있으니, README의 "셀렉터가 깨졌을 때" 절 참고.
"""

import argparse
import csv
import random
import re
import sys
import urllib.parse
from datetime import datetime

from playwright.sync_api import sync_playwright

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

# ---------------------------------------------------------------------------
# 상수: 대상 구역 / 분야
# ---------------------------------------------------------------------------

TARGET_REGION = "관저동"

# 관저동은 단일 행정동이므로 생활권/상권/아파트 단지 단위로 나눠 검색한다.
# 실제 검색이 잘 되도록 --areas 로 언제든 덮어쓸 수 있다.
AREAS = [
    "관저동",  # 전체
    "관저동 느리울마을",
    "관저동 원앙마을",
    "관저동 구봉마을",
    "관저초등학교",
    "관저중학교",
    "가온마을",
    "관저네거리",
]

# --categories 미지정 시에는 과다 요청을 막기 위해 DEFAULT_CATEGORIES(학원/교습소)만 사용한다.
# 아래 CATEGORIES는 --categories 로 지정할 수 있는 전체 후보 목록이다.
CATEGORIES = [
    "학원",
    "교습소",
    "영어학원",
    "영어교습소",
    "수학학원",
    "국어학원",
    "입시학원",
    "보습학원",
    "피아노학원",
    "미술학원",
    "태권도장",
    "코딩학원",
]
DEFAULT_CATEGORIES = ["학원", "교습소"]

# ---------------------------------------------------------------------------
# 상수: 셀렉터 / 정규식 (네이버 UI 변경 시 이 블록만 수정하면 된다)
# ---------------------------------------------------------------------------

SEARCH_URL = "https://map.naver.com/p/search/{query}"
SEARCH_IFRAME_SELECTOR = "iframe#searchIframe"
LIST_CONTAINER_SELECTOR = "#_pcmap_list_scroll_container"
LIST_ITEM_SELECTOR = f"{LIST_CONTAINER_SELECTOR} > ul > li"
ITEM_LINK_SELECTOR = 'a[role="button"]'

NAV_TIMEOUT_MS = 15_000
FRAME_POLL_TIMEOUT_MS = 8_000
MAX_RETRIES = 3
MAX_PAGES_PER_AREA = 30  # max-per-area 값이 매우 클 때의 안전장치(약 10건/페이지)

# 실측 결과, 리스트 카드에는 "방문자리뷰"/"블로그리뷰"가 따로 표시되지 않고 "리뷰 N"
# 하나로만 노출된다. 상세 패널에는 구분되어 나오는 경우가 있어 그쪽에서 한 번 더 찾아본다.
REVIEW_RE = re.compile(r"리뷰\s*([\d,]+)")
REVIEW_VISITOR_RE = re.compile(r"방문자\s*리뷰\s*([\d,]+)")
REVIEW_BLOG_RE = re.compile(r"블로그\s*리뷰\s*([\d,]+)")
RATING_RE = re.compile(r"\b(\d\.\d)\b")
CAPTCHA_MARKERS = ("보안 인증", "비정상적인 접근", "보안 확인")
CAPTCHA_ROOT_SELECTOR = "#wtm-captcha-root"
DETAIL_CLICK_TIMEOUT_MS = 6_000
# 검색 리스트 프레임도 URL이 "pcmap.place.naver.com/rest/list?..." 형태라 단순 부분 문자열
# 매칭으로는 상세(entry) 프레임과 구분이 안 된다. 상세 프레임은 항상 카테고리 세그먼트 뒤에
# 숫자 id가 붙으므로(".../<category>/<id>/...") 이를 기준으로 구분한다.
ENTRY_FRAME_URL_RE = re.compile(r"pcmap\.place\.naver\.com/[^/?]+/\d+/")
# 지역번호-국번-번호 또는 1588/1600류 대표번호 형태(라벨 기반 추출이 실패했을 때 대비용)
PHONE_RE = re.compile(r"(0\d{1,2}-\d{3,4}-\d{4}|\d{4}-\d{4})")

FIELDNAMES = [
    "area",
    "search_category",
    "name",
    "type",
    "category",
    "rating",
    "visitor_review_count",
    "blog_review_count",
    "phone",
    "address",
]


class CrawlState:
    """여러 구역/분야/페이지에 걸쳐 공유되는 상태. 캡차가 한 번 뜨면 세션 전체에서
    클릭 기반 동작(상세정보 조회, 페이지네이션)이 막히므로, 이후에는 클릭을
    아예 시도하지 않고 리스트에서 읽을 수 있는 정보만 계속 수집한다."""

    def __init__(self):
        self.captcha_blocked = False


def is_captcha_active(page):
    try:
        return page.locator(CAPTCHA_ROOT_SELECTOR).count() > 0
    except Exception:  # noqa: BLE001
        return False


def warn_captcha_blocked(context_label):
    print("\n" + "=" * 70, file=sys.stderr)
    print(f"[{context_label}] 네이버 보안 인증(캡차)이 감지되었습니다.", file=sys.stderr)
    print(
        "이후로는 클릭이 필요한 동작(상세 정보 조회, 다음 페이지 이동)을 건너뛰고 "
        "리스트에서 바로 읽을 수 있는 정보(이름/분야/평점/리뷰수)만 계속 수집합니다.",
        file=sys.stderr,
    )
    print(
        "전체 데이터가 필요하면: --headless 없이 실행해 뜬 브라우저 창에서 캡차를 직접 풀고 "
        "다시 실행하거나, --max-per-area 값을 낮추고 요청 간격을 늘려 재시도하세요.",
        file=sys.stderr,
    )
    print("=" * 70 + "\n", file=sys.stderr)


def polite_wait(page, a=1.0, b=2.0):
    page.wait_for_timeout(random.uniform(a, b) * 1000)


def with_retries(label, fn):
    last_error = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - 크롤링 특성상 광범위 예외 처리
            last_error = exc
            print(f"  [{label}] {attempt}/{MAX_RETRIES}회 시도 실패: {exc}", file=sys.stderr)
    print(f"  [{label}] 최종 실패, 건너뜁니다: {last_error}", file=sys.stderr)
    return None


def build_queries(areas, categories):
    """(구역 x 분야) 조합으로 검색어 목록을 만든다. 검색어는 "{구역} {분야}" 형태."""
    queries = []
    for area in areas:
        for category in categories:
            query_text = f"{area} {category}".strip()
            queries.append({"area": area, "category": category, "query": query_text})
    return queries


def find_frame_by_url_fragment(page, fragment, timeout_ms=FRAME_POLL_TIMEOUT_MS):
    """searchIframe/entryIframe은 page.frame(name=...)이 타이밍상 None을 반환할 때가 있어
    URL 일부를 기준으로 폴링해 찾는다."""
    waited = 0
    step = 200
    while waited <= timeout_ms:
        frame = next((f for f in page.frames if fragment in f.url), None)
        if frame is not None:
            return frame
        page.wait_for_timeout(step)
        waited += step
    return None


def find_entry_frame(page, timeout_ms=FRAME_POLL_TIMEOUT_MS):
    waited = 0
    step = 200
    while waited <= timeout_ms:
        frame = next((f for f in page.frames if ENTRY_FRAME_URL_RE.search(f.url)), None)
        if frame is not None:
            return frame
        page.wait_for_timeout(step)
        waited += step
    return None


def get_search_frame(page):
    page.wait_for_selector(SEARCH_IFRAME_SELECTOR, timeout=NAV_TIMEOUT_MS)
    frame = find_frame_by_url_fragment(page, "pcmap.place.naver.com")
    if frame is None:
        raise RuntimeError("searchIframe(검색 결과 프레임)을 찾지 못했습니다.")
    frame.wait_for_selector(LIST_CONTAINER_SELECTOR, timeout=NAV_TIMEOUT_MS)
    return frame


def determine_type(name, naver_category, search_category):
    """상호명/네이버 분류에서 학원-교습소를 판별하고, 애매하면 검색 분야를 기준으로 삼는다."""
    combined = f"{name} {naver_category}"
    if "교습소" in combined:
        return "교습소"
    if "학원" in combined:
        return "학원"
    return "교습소" if "교습소" in search_category else "학원"


def parse_list_item(li_handle):
    """리스트 항목 하나에서 이름/분야/평점/리뷰수를 추출한다.

    항목 안에는 role="button" 링크가 두 개 있을 수 있다(사진 썸네일 링크 + 상호명 링크).
    썸네일 링크는 접근성 텍스트가 "이미지수 51" 같은 배지 형태라 이를 걸러내고, 실제
    상호명이 담긴 링크의 자식 <span> 순서(이름 → 배지 → 분야)를 이용해 추출한다.
    해시 클래스명에 의존하지 않으므로 마크업 스타일이 바뀌어도 비교적 안전하다.
    평점/리뷰수는 화면에 노출되는 "리뷰 N", "N.N" 형태의 텍스트를 정규식으로
    뽑아낸다(라벨 문자열은 잘 안 바뀐다).
    """
    name, category = "", ""
    for candidate in li_handle.query_selector_all(ITEM_LINK_SELECTOR):
        spans = candidate.query_selector_all(":scope > span")
        if not spans:
            continue
        candidate_name = spans[0].inner_text().strip()
        if not candidate_name or candidate_name.startswith("이미지수"):
            continue
        name = candidate_name
        if len(spans) > 1:
            category = spans[-1].inner_text().strip()
        break

    raw_text = li_handle.inner_text()
    if not name:
        lines = [line.strip() for line in raw_text.split("\n") if line.strip()]
        name = lines[0] if lines else ""

    rating_match = RATING_RE.search(raw_text)
    review_match = REVIEW_RE.search(raw_text)

    return {
        "name": name,
        "category": category,
        "rating": rating_match.group(1) if rating_match else "",
        "review_count": review_match.group(1).replace(",", "") if review_match else "",
    }


def extract_detail(page):
    """entryIframe이 열렸다고 가정하고, "주소"/"전화" 라벨 다음 줄의 텍스트를 읽는다.

    라벨 기반 탐색이 실패하면(레이아웃이 바뀐 경우) 정규식으로 한 번 더 시도한다.
    별점과 방문자/블로그 리뷰수 구분이 상세 패널에 노출되는 경우도 함께 찾아본다.
    """
    entry_frame = find_entry_frame(page)
    if entry_frame is None:
        return {"address": "", "phone": "", "rating": "", "visitor_review_count": "", "blog_review_count": ""}

    entry_frame.wait_for_timeout(400)
    body_text = entry_frame.locator("body").inner_text(timeout=DETAIL_CLICK_TIMEOUT_MS)

    if any(marker in body_text for marker in CAPTCHA_MARKERS):
        raise RuntimeError("captcha")

    lines = [line.strip() for line in body_text.split("\n") if line.strip()]

    address = ""
    if "주소" in lines:
        idx = lines.index("주소")
        if idx + 1 < len(lines):
            address = lines[idx + 1]

    phone = ""
    tel_link = entry_frame.locator('a[href^="tel:"]').first
    if tel_link.count() > 0:
        phone = (tel_link.get_attribute("href") or "").replace("tel:", "").strip()
    if not phone and "전화" in lines:
        idx = lines.index("전화")
        if idx + 1 < len(lines):
            phone = lines[idx + 1]
    if not phone:
        phone_match = PHONE_RE.search(body_text)
        phone = phone_match.group(0) if phone_match else ""

    rating_match = RATING_RE.search(body_text)
    visitor_match = REVIEW_VISITOR_RE.search(body_text)
    blog_match = REVIEW_BLOG_RE.search(body_text)

    return {
        "address": address,
        "phone": phone,
        "rating": rating_match.group(1) if rating_match else "",
        "visitor_review_count": visitor_match.group(1).replace(",", "") if visitor_match else "",
        "blog_review_count": blog_match.group(1).replace(",", "") if blog_match else "",
    }


def fetch_detail_for_item(page, li_locator, index, name, state):
    """리스트 항목을 클릭해 상세 패널의 주소/전화/평점/리뷰수 구분을 가져온다.

    캡차가 감지되면 state.captcha_blocked를 세워 이후 모든 항목에서
    클릭을 건너뛰게 하고, 낭비되는 재시도 대기 시간을 없앤다.
    """
    empty = {"address": "", "phone": "", "rating": "", "visitor_review_count": "", "blog_review_count": ""}
    if state.captcha_blocked:
        return empty

    last_error = None
    for attempt in range(1, MAX_RETRIES + 1):
        if state.captcha_blocked:
            return empty
        try:
            links = li_locator.nth(index).locator(ITEM_LINK_SELECTOR).filter(has_not_text="이미지수")
            if links.count() == 0:
                links = li_locator.nth(index).locator(ITEM_LINK_SELECTOR)
            links.first.click(timeout=DETAIL_CLICK_TIMEOUT_MS)
            polite_wait(page, 1.3, 2.2)
            return extract_detail(page)
        except Exception as exc:  # noqa: BLE001 - 크롤링 특성상 광범위 예외 처리
            last_error = exc
            if "captcha" in str(exc) or is_captcha_active(page):
                state.captcha_blocked = True
                warn_captcha_blocked(f"{name} 상세 정보")
                return empty
            print(f"  [{name} 상세 정보] {attempt}/{MAX_RETRIES}회 시도 실패: {exc}", file=sys.stderr)

    print(f"  [{name} 상세 정보] 최종 실패, 건너뜁니다: {last_error}", file=sys.stderr)
    return empty


def has_next_page(frame):
    next_link = frame.locator("a").filter(has=frame.locator("span.place_blind", has_text="다음페이지"))
    if next_link.count() == 0:
        return None
    if next_link.first.get_attribute("aria-disabled") == "true":
        return None
    return next_link.first


def go_to_next_page(page, frame, state):
    """다음 페이지로 이동한다.

    리스트 컨테이너(#_pcmap_list_scroll_container) 자체는 페이지가 바뀌어도
    DOM에서 사라지지 않고 내용만 갱신되므로, 컨테이너 존재 여부만 기다리면
    아직 이전 페이지 내용이 남아있는 상태를 "로딩 완료"로 착각해 같은 항목을
    중복 수집하게 된다. 그래서 첫 항목의 텍스트가 실제로 바뀔 때까지 기다린다.
    """
    if state.captcha_blocked:
        return False
    next_link = has_next_page(frame)
    if next_link is None:
        return False

    li_locator = frame.locator(LIST_ITEM_SELECTOR)
    before_first_text = li_locator.first.inner_text()[:80] if li_locator.count() > 0 else ""

    try:
        next_link.click(timeout=DETAIL_CLICK_TIMEOUT_MS)
    except Exception:  # noqa: BLE001
        if is_captcha_active(page):
            state.captcha_blocked = True
            warn_captcha_blocked("다음 페이지 이동")
        return False

    waited = 0
    step_ms = 200
    while waited <= NAV_TIMEOUT_MS:
        li_locator = frame.locator(LIST_ITEM_SELECTOR)
        if li_locator.count() > 0:
            current_first_text = li_locator.first.inner_text()[:80]
            if current_first_text and current_first_text != before_first_text:
                polite_wait(page, 0.4, 0.8)
                return True
        page.wait_for_timeout(step_ms)
        waited += step_ms
    return False


def parse_place(parsed, detail, area, search_category):
    """리스트 파싱 결과 + 상세 패널 정보를 합쳐 CSV 한 행(dict)을 만든다."""
    if parsed is None or not parsed["name"]:
        return None

    place_type = determine_type(parsed["name"], parsed["category"], search_category)
    visitor_review_count = detail.get("visitor_review_count", "") or parsed["review_count"]
    blog_review_count = detail.get("blog_review_count", "")

    return {
        "area": area,
        "search_category": search_category,
        "name": parsed["name"],
        "type": place_type,
        "category": parsed["category"],
        "rating": parsed["rating"] or detail.get("rating", ""),
        "visitor_review_count": visitor_review_count,
        "blog_review_count": blog_review_count,
        "phone": detail.get("phone", ""),
        "address": detail.get("address", ""),
    }


def collect_page_items(page, frame, area, search_category, remaining, fetch_detail, state):
    li_locator = frame.locator(LIST_ITEM_SELECTOR)
    count = min(li_locator.count(), remaining)
    rows = []

    for index in range(count):
        try:
            li_handle = li_locator.nth(index).element_handle(timeout=5_000)
            if li_handle is None:
                continue
            parsed = parse_list_item(li_handle)
        except Exception as exc:  # noqa: BLE001 - 항목 하나가 실패해도 전체는 계속 진행
            print(f"  항목 {index} 파싱 실패, 건너뜁니다: {exc}", file=sys.stderr)
            continue
        if not parsed["name"]:
            continue

        detail = {}
        if fetch_detail and not state.captcha_blocked:
            detail = fetch_detail_for_item(page, li_locator, index, parsed["name"], state)
            polite_wait(page, 0.8, 1.6)

        row = parse_place(parsed, detail, area, search_category)
        if row is not None:
            rows.append(row)

    return rows


def search_area(page, area, category, max_per_area, fetch_detail, state):
    """(구역, 분야) 하나를 검색하고, 페이지네이션을 따라가며 max_per_area건까지 수집한다."""
    query_text = f"{area} {category}".strip()
    url = SEARCH_URL.format(query=urllib.parse.quote(query_text))

    def navigate():
        page.goto(url, timeout=NAV_TIMEOUT_MS)
        return get_search_frame(page)

    frame = with_retries(f"{query_text} 페이지 로딩", navigate)
    if frame is None:
        return []

    rows = []
    for page_num in range(1, MAX_PAGES_PER_AREA + 1):
        remaining = max_per_area - len(rows)
        if remaining <= 0:
            break

        page_rows = collect_page_items(page, frame, area, category, remaining, fetch_detail, state)
        rows.extend(page_rows)
        print(f"[{query_text}] {page_num}페이지: {len(page_rows)}건 (누적 {len(rows)}건)")

        if len(rows) >= max_per_area:
            break

        if not go_to_next_page(page, frame, state):
            break

    return rows


def dedupe(rows):
    """업체명 + 주소 기준으로 중복을 제거한다(여러 구역/분야 검색에서 같은 업체가 반복 수집되므로)."""
    seen = set()
    deduped = []
    for row in rows:
        key = (row["name"], row["address"])
        if key in seen:
            continue
        seen.add(key)
        deduped.append(row)
    return deduped


def crawl(areas, categories, max_per_area, headless, fetch_detail, output_path=None):
    """구역x분야 조합을 순회하며 수집한다.

    조합 하나 전체가 예기치 못한 이유로 실패하더라도(캡차 이후의 프레임 붕괴 등) 이미
    모은 데이터를 잃지 않도록, 조합 단위로도 예외를 잡고 output_path가 주어지면 매
    조합이 끝날 때마다 지금까지의 결과를 중복 제거해 즉시 CSV에 다시 써 둔다.
    """
    rows = []
    state = CrawlState()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=headless)
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1400, "height": 1000},
            locale="ko-KR",
        )
        page = context.new_page()

        queries = build_queries(areas, categories)
        for i, q in enumerate(queries, start=1):
            print(f"[{i}/{len(queries)}] 구역='{q['area']}' 분야='{q['category']}' 검색 중 "
                  f"(누적 {len(rows)}건)")
            try:
                rows.extend(search_area(page, q["area"], q["category"], max_per_area, fetch_detail, state))
            except Exception as exc:  # noqa: BLE001 - 조합 하나가 실패해도 나머지 조합은 계속 진행
                print(f"  [{q['query']}] 조합 처리 중 오류, 건너뜁니다: {exc}", file=sys.stderr)

            if output_path is not None:
                save_csv(dedupe(rows), output_path)

            polite_wait(page, 1.5, 3.0)

        browser.close()

    return rows


def save_csv(rows, path):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(rows)


def parse_args():
    parser = argparse.ArgumentParser(
        description="네이버 지도에서 대전광역시 서구 관저동 일대 학원/교습소 정보를 크롤링해 CSV로 저장한다."
    )
    parser.add_argument(
        "--areas",
        help="크롤링할 세부 구역 목록을 콤마로 구분해 지정 (미지정 시 기본 관저동 세부 구역 사용)",
    )
    parser.add_argument(
        "--categories",
        help="수집할 학원 분야를 콤마로 구분해 지정 (미지정 시 '학원','교습소' 두 가지만 검색)",
    )
    parser.add_argument(
        "--max-per-area",
        type=int,
        default=30,
        help="구역(x분야 조합)당 최대 수집 업체 수 (기본값 30)",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="헤드리스 모드로 실행 (기본값: headful, 안티봇 회피에 더 유리)",
    )
    parser.add_argument(
        "--no-detail",
        action="store_true",
        help="상세정보(주소/전화) 조회를 위한 클릭을 건너뛰어 더 빠르고 안전하게 실행",
    )
    parser.add_argument(
        "--output",
        help="결과를 저장할 CSV 경로 (기본값: naver_academies_관저동_{시각}.csv)",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    areas = [a.strip() for a in args.areas.split(",") if a.strip()] if args.areas else AREAS
    categories = (
        [c.strip() for c in args.categories.split(",") if c.strip()]
        if args.categories
        else DEFAULT_CATEGORIES
    )

    output_path = args.output or (
        f"naver_academies_{TARGET_REGION}_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
    )

    rows = crawl(
        areas, categories, args.max_per_area, args.headless,
        fetch_detail=not args.no_detail, output_path=output_path,
    )
    deduped_rows = dedupe(rows)
    save_csv(deduped_rows, output_path)
    print(f"완료: 총 {len(deduped_rows)}건(중복 제거 전 {len(rows)}건)을 {output_path} 에 저장했습니다.")


if __name__ == "__main__":
    main()
