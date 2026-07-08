"""네이버 지도(map.naver.com) 검색 결과를 실제로 크롤링해 맛집 정보를 CSV로 저장한다.

main.py(네이버 오픈API 버전)는 검색어 1건당 최대 5개 결과만 반환하는 한계가 있어,
이 스크립트는 Playwright로 브라우저를 직접 조작해 지도 검색 결과 리스트(페이지네이션)를
순회하며 더 많은 가게 정보를 수집한다.

네이버는 컴포넌트 CSS 클래스명(예: TYaxT, KCMnt, mBN2s 같은 해시 클래스)을 주기적으로
바꾸는 것으로 알려져 있어, 다음 원칙으로 셀렉터 변경에 최대한 버티도록 만들었다.
  1) iframe id(searchIframe/entryIframe), 리스트 컨테이너 id(#_pcmap_list_scroll_container)처럼
     오래 유지되는 구조적 앵커를 우선 사용한다.
  2) 해시 클래스 대신 "role=button", "span.place_blind"(접근성용 텍스트) 같은 의미 속성이나,
     "주소"/"다음페이지"/"리뷰" 같은 화면에 노출되는 한국어 라벨 문자열을 기준으로 탐색한다.
  3) 이름/카테고리는 "각 항목의 첫 번째 role=button 링크 안에 <span>이 이름 → (배지) → 카테고리
     순서로 온다"는 구조적 위치를 이용해 해시 클래스 없이 추출한다.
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

# 도시별 기본 동네(구/동) 목록. --neighborhoods 로 직접 지정하지 않으면 여기서 조회한다.
# 필요하면 이 딕셔너리에 다른 도시를 추가해서 확장할 수 있다.
NEIGHBORHOODS = {
    "광주광역시": ["동구", "서구", "남구", "북구", "광산구"],
    "광주": ["동구", "서구", "남구", "북구", "광산구"],
}

SEARCH_URL = "https://map.naver.com/p/search/{query}"
SEARCH_IFRAME_SELECTOR = "iframe#searchIframe"
LIST_CONTAINER_SELECTOR = "#_pcmap_list_scroll_container"
LIST_ITEM_SELECTOR = f"{LIST_CONTAINER_SELECTOR} > ul > li"
ITEM_LINK_SELECTOR = 'a[role="button"]'

NAV_TIMEOUT_MS = 15_000
FRAME_POLL_TIMEOUT_MS = 8_000
MAX_RETRIES = 3
MAX_PAGES_PER_NEIGHBORHOOD = 30  # max-per-neighborhood 값이 매우 클 때의 안전장치(약 10건/페이지)

REVIEW_RE = re.compile(r"리뷰\s*([\d,]+)")
RATING_RE = re.compile(r"\b(\d\.\d)\b")
CAPTCHA_MARKERS = ("보안 인증", "비정상적인 접근", "보안 확인")
CAPTCHA_ROOT_SELECTOR = "#wtm-captcha-root"
ADDRESS_CLICK_TIMEOUT_MS = 6_000
# 검색 리스트 프레임도 URL이 "pcmap.place.naver.com/restaurant/list?..."로 시작해
# 단순 부분 문자열 매칭으로는 상세(entry) 프레임과 구분이 안 된다.
# 상세 프레임은 항상 "/restaurant/<숫자 id>/"를 포함하므로 이를 기준으로 구분한다.
ENTRY_FRAME_URL_RE = re.compile(r"pcmap\.place\.naver\.com/restaurant/\d+/")

FIELDNAMES = [
    "city",
    "neighborhood",
    "name",
    "category",
    "rating",
    "review_count",
    "address",
]


class CrawlState:
    """여러 동네/페이지에 걸쳐 공유되는 상태. 캡차가 한 번 뜨면 세션 전체에서
    클릭 기반 동작(상세페이지 진입, 페이지네이션)이 막히므로, 이후에는 클릭을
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
        "이후로는 클릭이 필요한 동작(상세 주소 조회, 다음 페이지 이동)을 건너뛰고 "
        "리스트에서 바로 읽을 수 있는 정보(이름/카테고리/평점/리뷰수)만 계속 수집합니다.",
        file=sys.stderr,
    )
    print(
        "전체 데이터가 필요하면: --headless 없이 실행해 뜬 브라우저 창에서 캡차를 직접 풀고 "
        "다시 실행하거나, --max-per-neighborhood 값을 낮추고 요청 간격을 늘려 재시도하세요.",
        file=sys.stderr,
    )
    print("=" * 70 + "\n", file=sys.stderr)


def get_neighborhoods(city, override):
    if override:
        return override
    neighborhoods = NEIGHBORHOODS.get(city)
    if neighborhoods:
        return neighborhoods
    print(
        f"경고: '{city}'에 대한 기본 동네 목록이 없습니다. "
        f"'{city} 맛집'으로만 검색합니다. 더 세밀하게 수집하려면 --neighborhoods 옵션을 사용하세요.",
        file=sys.stderr,
    )
    return [""]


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


def get_search_frame(page):
    page.wait_for_selector(SEARCH_IFRAME_SELECTOR, timeout=NAV_TIMEOUT_MS)
    frame = find_frame_by_url_fragment(page, "pcmap.place.naver.com")
    if frame is None:
        raise RuntimeError("searchIframe(검색 결과 프레임)을 찾지 못했습니다.")
    frame.wait_for_selector(LIST_CONTAINER_SELECTOR, timeout=NAV_TIMEOUT_MS)
    return frame


def parse_list_item(li_handle):
    """리스트 항목 하나에서 이름/카테고리/평점/리뷰수를 추출한다.

    이름·카테고리는 항목 안 첫 번째 role="button" 링크의 자식 <span> 순서
    (이름 → 배지 → 카테고리)를 이용한다. 해시 클래스명에 의존하지 않으므로
    마크업 스타일이 바뀌어도 비교적 안전하다. 평점/리뷰수는 화면에 노출되는
    "리뷰 N", "N.N" 형태의 텍스트를 정규식으로 뽑아낸다(라벨 문자열은 잘 안 바뀐다).
    """
    name, category = "", ""
    link = li_handle.query_selector(ITEM_LINK_SELECTOR)
    if link is not None:
        spans = link.query_selector_all(":scope > span")
        if spans:
            name = spans[0].inner_text().strip()
        if len(spans) > 1:
            category = spans[-1].inner_text().strip()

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


def extract_address(page):
    """entryIframe이 열렸다고 가정하고, "주소" 라벨 다음 줄의 텍스트를 가져온다."""
    entry_frame = find_entry_frame(page)
    if entry_frame is None:
        return ""
    entry_frame.wait_for_timeout(400)
    body_text = entry_frame.locator("body").inner_text(timeout=ADDRESS_CLICK_TIMEOUT_MS)

    if any(marker in body_text for marker in CAPTCHA_MARKERS):
        raise RuntimeError("captcha")

    lines = [line.strip() for line in body_text.split("\n") if line.strip()]
    if "주소" in lines:
        idx = lines.index("주소")
        if idx + 1 < len(lines):
            return lines[idx + 1]
    return ""


def fetch_address_for_item(page, li_locator, index, name, state):
    """리스트 항목을 클릭해 상세페이지의 주소를 가져온다.

    캡차가 감지되면 state.captcha_blocked를 세워 이후 모든 항목에서
    클릭을 건너뛰게 하고, 낭비되는 재시도 대기 시간을 없앤다.
    """
    if state.captcha_blocked:
        return ""

    last_error = None
    for attempt in range(1, MAX_RETRIES + 1):
        if state.captcha_blocked:
            return ""
        try:
            name_link = li_locator.nth(index).locator(ITEM_LINK_SELECTOR).first
            name_link.click(timeout=ADDRESS_CLICK_TIMEOUT_MS)
            polite_wait(page, 1.3, 2.2)
            return extract_address(page)
        except Exception as exc:  # noqa: BLE001 - 크롤링 특성상 광범위 예외 처리
            last_error = exc
            if "captcha" in str(exc) or is_captcha_active(page):
                state.captcha_blocked = True
                warn_captcha_blocked(f"{name} 상세 정보")
                return ""
            print(f"  [{name} 상세 정보] {attempt}/{MAX_RETRIES}회 시도 실패: {exc}", file=sys.stderr)

    print(f"  [{name} 상세 정보] 최종 실패, 건너뜁니다: {last_error}", file=sys.stderr)
    return ""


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
        next_link.click(timeout=ADDRESS_CLICK_TIMEOUT_MS)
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


def collect_page_items(page, frame, city, neighborhood, remaining, fetch_address, state):
    li_locator = frame.locator(LIST_ITEM_SELECTOR)
    count = min(li_locator.count(), remaining)
    rows = []

    for index in range(count):
        li_handle = li_locator.nth(index).element_handle()
        if li_handle is None:
            continue
        try:
            parsed = parse_list_item(li_handle)
        except Exception as exc:  # noqa: BLE001 - 항목 하나가 실패해도 전체는 계속 진행
            print(f"  항목 {index} 파싱 실패, 건너뜁니다: {exc}", file=sys.stderr)
            continue
        if not parsed["name"]:
            continue

        address = ""
        if fetch_address and not state.captcha_blocked:
            address = fetch_address_for_item(page, li_locator, index, parsed["name"], state)
            polite_wait(page, 0.8, 1.6)

        rows.append(
            {
                "city": city,
                "neighborhood": neighborhood,
                "name": parsed["name"],
                "category": parsed["category"],
                "rating": parsed["rating"],
                "review_count": parsed["review_count"],
                "address": address,
            }
        )

    return rows


def search_neighborhood(page, city, neighborhood, max_per_neighborhood, fetch_address, state):
    query_text = " ".join(part for part in [city, neighborhood, "맛집"] if part)
    url = SEARCH_URL.format(query=urllib.parse.quote(query_text))

    def navigate():
        page.goto(url, timeout=NAV_TIMEOUT_MS)
        return get_search_frame(page)

    frame = with_retries(f"{query_text} 페이지 로딩", navigate)
    if frame is None:
        return []

    rows = []
    for page_num in range(1, MAX_PAGES_PER_NEIGHBORHOOD + 1):
        remaining = max_per_neighborhood - len(rows)
        if remaining <= 0:
            break

        page_rows = collect_page_items(page, frame, city, neighborhood, remaining, fetch_address, state)
        rows.extend(page_rows)
        print(f"[{query_text}] {page_num}페이지: {len(page_rows)}건 (누적 {len(rows)}건)")

        if len(rows) >= max_per_neighborhood:
            break

        if not go_to_next_page(page, frame, state):
            break

    return rows


def crawl(city, neighborhoods, max_per_neighborhood, headless, fetch_address):
    seen = set()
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

        for neighborhood in neighborhoods:
            neighborhood_rows = search_neighborhood(
                page, city, neighborhood, max_per_neighborhood, fetch_address, state
            )
            for row in neighborhood_rows:
                key = (row["name"], row["address"])
                if key in seen:
                    continue
                seen.add(key)
                rows.append(row)
            polite_wait(page, 1.5, 3.0)

        browser.close()

    return rows


def save_to_csv(rows, path):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(rows)


def parse_args():
    parser = argparse.ArgumentParser(
        description="네이버 지도 검색 결과를 크롤링해 도시/동네별 맛집 정보를 CSV로 저장한다."
    )
    parser.add_argument(
        "city",
        nargs="?",
        default="광주광역시",
        help="크롤링할 도시 이름 (기본값: 광주광역시)",
    )
    parser.add_argument(
        "--neighborhoods",
        help="크롤링할 동네 목록을 콤마로 구분해 직접 지정 (예: 충장로,상무지구,첨단)",
    )
    parser.add_argument(
        "--max-per-neighborhood",
        type=int,
        default=20,
        help="동네당 최대 수집 가게 수 (기본값: 20)",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="헤드리스 모드로 실행 (기본값: headful, 안티봇 회피에 더 유리)",
    )
    parser.add_argument(
        "--no-address",
        action="store_true",
        help="주소 조회를 위한 상세페이지 클릭을 건너뛰어 더 빠르고 안전하게 실행 (주소 칸은 빈 값)",
    )
    parser.add_argument(
        "--output",
        help="결과를 저장할 CSV 경로 (기본값: naver_restaurants_{도시}_{시각}.csv)",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    neighborhoods_override = (
        [n.strip() for n in args.neighborhoods.split(",") if n.strip()]
        if args.neighborhoods
        else None
    )
    neighborhoods = get_neighborhoods(args.city, neighborhoods_override)

    rows = crawl(
        args.city,
        neighborhoods,
        args.max_per_neighborhood,
        args.headless,
        fetch_address=not args.no_address,
    )

    output_path = args.output or (
        f"naver_restaurants_{args.city}_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
    )
    save_to_csv(rows, output_path)
    print(f"완료: 총 {len(rows)}건을 {output_path} 에 저장했습니다.")


if __name__ == "__main__":
    main()
