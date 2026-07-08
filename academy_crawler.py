"""네이버 지도(map.naver.com)에서 대전광역시 서구 관저동 일대 학원·교습소 정보를
세부 생활권(동네) x 분야 조합으로 검색해 CSV로 저장한다.

crawler.py(맛집 크롤러)와 같은 접근 방식을 쓴다. 네이버는 CSS 클래스명을 자주 바꾸므로
- iframe 이름(searchIframe/entryIframe), 리스트 컨테이너 id처럼 오래 유지되는 구조적 앵커
- "방문자리뷰", "블로그리뷰", 전화번호 형식 같은 화면에 노출되는 문자열/정규식
을 조합해 셀렉터 변경에 최대한 버티도록 만들었다. 마크업이 바뀌면 동작하지 않을 수 있으니
README의 "셀렉터가 깨졌을 때" 절을 참고해 아래 상수를 갱신할 것.
"""

import argparse
import csv
import random
import re
import sys
import time
import urllib.parse
from datetime import datetime

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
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
SEARCH_IFRAME_SELECTOR = 'iframe[name="searchIframe"]'
ENTRY_IFRAME_SELECTOR = 'iframe[name="entryIframe"]'
LIST_CONTAINER_SELECTOR = "#_pcmap_list_scroll_container"
LIST_ITEM_SELECTOR = f"{LIST_CONTAINER_SELECTOR} > ul > li"
# 검색 결과가 번호식 페이지네이션으로 나오는 경우를 대비한 "다음 페이지" 버튼.
# 네이버가 aria-label 문구를 바꾸면 이 셀렉터부터 확인할 것.
NEXT_PAGE_SELECTOR = 'a[aria-label="다음페이지"]'

NAV_TIMEOUT_MS = 15_000
MAX_RETRIES = 3
MAX_SCROLL_ROUNDS = 40
SCROLL_STALL_LIMIT = 3  # 스크롤해도 새 항목이 안 늘어나는 상태가 이만큼 반복되면 중단
MAX_PAGE_ROUNDS = 10  # 페이지네이션이 있는 경우 순회할 최대 페이지 수

REVIEW_VISITOR_RE = re.compile(r"방문자\s*리뷰\s*([\d,]+)")
REVIEW_BLOG_RE = re.compile(r"블로그\s*리뷰\s*([\d,]+)")
RATING_RE = re.compile(r"(\d\.\d)")
# 도로명/지번 주소 형태를 폭넓게 매칭
ADDRESS_RE = re.compile(
    r"[가-힣]+(?:특별시|광역시|특별자치시|특별자치도|도)\s+[가-힣0-9]+(?:시|군|구)\s+"
    r"[가-힣0-9]+(?:로|길|읍|면|동)[\s0-9\-,]*"
)
# 지역번호-국번-번호 또는 1588/1600류 대표번호 형태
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


def polite_sleep(a=1.5, b=3.5):
    """요청 사이 랜덤 지연으로 안티봇 탐지 위험을 낮춘다."""
    time.sleep(random.uniform(a, b))


def with_retries(label, fn):
    """실패 시 최대 MAX_RETRIES회 재시도하고, 그래도 실패하면 None을 반환해 상위에서 스킵한다."""
    last_error = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            return fn()
        except (PlaywrightTimeoutError, Exception) as exc:  # noqa: BLE001 - 크롤링 특성상 광범위 예외 처리
            last_error = exc
            print(f"  [{label}] {attempt}/{MAX_RETRIES}회 시도 실패: {exc}", file=sys.stderr)
            polite_sleep(1.0, 2.0)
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


def get_search_frame(page):
    page.wait_for_selector(SEARCH_IFRAME_SELECTOR, timeout=NAV_TIMEOUT_MS)
    frame = page.frame(name="searchIframe")
    if frame is None:
        raise RuntimeError("searchIframe을 찾지 못했습니다.")
    frame.wait_for_selector(LIST_CONTAINER_SELECTOR, timeout=NAV_TIMEOUT_MS)
    return frame


def scroll_and_collect_items(frame, max_items):
    """리스트를 스크롤하며 <li> 항목의 innerText를 max_items개까지 모은다(무한 스크롤 처리)."""
    seen_texts = set()
    items = []
    stall_rounds = 0

    for _ in range(MAX_SCROLL_ROUNDS):
        handles = frame.query_selector_all(LIST_ITEM_SELECTOR)
        new_found = False
        for handle in handles:
            text = handle.inner_text().strip()
            if not text or text in seen_texts:
                continue
            seen_texts.add(text)
            items.append(text)
            new_found = True
            if len(items) >= max_items:
                return items

        stall_rounds = 0 if new_found else stall_rounds + 1
        if stall_rounds >= SCROLL_STALL_LIMIT:
            break

        frame.eval_on_selector(LIST_CONTAINER_SELECTOR, "(el) => el.scrollBy(0, el.clientHeight)")
        polite_sleep(0.6, 1.2)

    return items


def go_to_next_page(frame):
    """번호식 페이지네이션이 있으면 다음 페이지로 이동한다. 없으면 False를 반환한다."""
    try:
        next_button = frame.locator(NEXT_PAGE_SELECTOR).first
        if next_button.count() == 0 or not next_button.is_enabled():
            return False
        next_button.click(timeout=NAV_TIMEOUT_MS)
        frame.wait_for_timeout(700)
        return True
    except (PlaywrightTimeoutError, Exception):  # noqa: BLE001
        return False


def determine_type(name, naver_category, search_category):
    """상호명/네이버 분류에서 학원-교습소를 판별하고, 애매하면 검색 분야를 기준으로 삼는다."""
    combined = f"{name} {naver_category}"
    if "교습소" in combined:
        return "교습소"
    if "학원" in combined:
        return "학원"
    return "교습소" if "교습소" in search_category else "학원"


def parse_list_item_text(raw_text):
    """리스트 항목의 innerText를 이름/분야/평점/리뷰수로 파싱한다.

    항목은 보통 '상호명' 다음 줄에 '분야 · 거리' 형태로 이어지고, 이후 줄에
    방문자리뷰/블로그리뷰 라벨이 뒤따르는 레이아웃을 오래 유지해왔다.
    """
    lines = [line.strip() for line in raw_text.split("\n") if line.strip()]
    if not lines:
        return None

    name = lines[0]
    category = ""
    if len(lines) > 1:
        category = re.sub(r"·?\s*\d+(\.\d+)?\s*(m|km)\s*$", "", lines[1]).strip(" ·")

    rating_match = RATING_RE.search(raw_text)
    visitor_match = REVIEW_VISITOR_RE.search(raw_text)
    blog_match = REVIEW_BLOG_RE.search(raw_text)

    return {
        "name": name,
        "category": category,
        "rating": rating_match.group(1) if rating_match else "",
        "visitor_review_count": visitor_match.group(1).replace(",", "") if visitor_match else "",
        "blog_review_count": blog_match.group(1).replace(",", "") if blog_match else "",
    }


def extract_detail(page):
    """entryIframe이 열려 있다고 가정하고, 노출된 텍스트에서 주소/전화번호를 추출한다.

    별점이 리스트에는 없고 상세 패널에만 노출되는 경우가 있어, 여기서도 한 번 더 찾아본다.
    """
    try:
        page.wait_for_selector(ENTRY_IFRAME_SELECTOR, timeout=NAV_TIMEOUT_MS)
        entry_frame = page.frame(name="entryIframe")
        if entry_frame is None:
            return {"address": "", "phone": "", "rating": ""}
        entry_frame.wait_for_timeout(500)

        phone = ""
        tel_link = entry_frame.locator('a[href^="tel:"]').first
        if tel_link.count() > 0:
            phone = (tel_link.get_attribute("href") or "").replace("tel:", "").strip()

        body_text = entry_frame.locator("body").inner_text(timeout=NAV_TIMEOUT_MS)
    except (PlaywrightTimeoutError, Exception):  # noqa: BLE001
        return {"address": "", "phone": "", "rating": ""}

    address_match = ADDRESS_RE.search(body_text)
    if not phone:
        phone_match = PHONE_RE.search(body_text)
        phone = phone_match.group(0) if phone_match else ""
    rating_match = RATING_RE.search(body_text)

    return {
        "address": address_match.group(0).strip() if address_match else "",
        "phone": phone,
        "rating": rating_match.group(1) if rating_match else "",
    }


def parse_place(raw_text, detail, area, search_category):
    """리스트 텍스트 + 상세 패널 정보를 합쳐 CSV 한 행(dict)을 만든다. 없는 값은 빈 문자열로 둔다."""
    parsed = parse_list_item_text(raw_text)
    if parsed is None or not parsed["name"]:
        return None

    place_type = determine_type(parsed["name"], parsed["category"], search_category)

    return {
        "area": area,
        "search_category": search_category,
        "name": parsed["name"],
        "type": place_type,
        "category": parsed["category"],
        "rating": parsed["rating"] or detail.get("rating", ""),
        "visitor_review_count": parsed["visitor_review_count"],
        "blog_review_count": parsed["blog_review_count"],
        "phone": detail.get("phone", ""),
        "address": detail.get("address", ""),
    }


def search_area(page, area, category, max_per_area):
    """(구역, 분야) 하나를 검색하고, 결과 리스트를 스크롤/페이지네이션하며 max_per_area건까지 수집한다."""
    query_text = f"{area} {category}".strip()
    query = urllib.parse.quote(query_text)
    url = SEARCH_URL.format(query=query)

    def navigate():
        page.goto(url, timeout=NAV_TIMEOUT_MS)
        return get_search_frame(page)

    frame = with_retries(f"{query_text} 페이지 로딩", navigate)
    if frame is None:
        return []

    raw_items = []
    for _ in range(MAX_PAGE_ROUNDS):
        raw_items.extend(scroll_and_collect_items(frame, max_per_area - len(raw_items)))
        if len(raw_items) >= max_per_area:
            break
        if not go_to_next_page(frame):
            break

    rows = []
    for index, raw_text in enumerate(raw_items):
        try:
            item_locator = frame.locator(LIST_ITEM_SELECTOR).nth(index)

            def click_and_get_detail(loc=item_locator):
                loc.click(timeout=NAV_TIMEOUT_MS)
                return extract_detail(page)

            detail = with_retries(f"{query_text} 항목 {index} 상세 정보", click_and_get_detail) or {}

            row = parse_place(raw_text, detail, area, category)
            if row is not None:
                rows.append(row)
        except Exception as exc:  # noqa: BLE001 - 항목 하나가 실패해도 전체는 계속 진행
            print(f"  [{query_text}] 항목 {index} 처리 중 오류, 건너뜁니다: {exc}", file=sys.stderr)
            continue

    print(f"[{query_text}] {len(rows)}건 수집")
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


def crawl(areas, categories, max_per_area, headless):
    rows = []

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
            rows.extend(search_area(page, q["area"], q["category"], max_per_area))
            polite_sleep()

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

    rows = crawl(areas, categories, args.max_per_area, args.headless)
    deduped_rows = dedupe(rows)

    output_path = args.output or (
        f"naver_academies_{TARGET_REGION}_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
    )
    save_csv(deduped_rows, output_path)
    print(f"완료: 총 {len(deduped_rows)}건(중복 제거 전 {len(rows)}건)을 {output_path} 에 저장했습니다.")


if __name__ == "__main__":
    main()
