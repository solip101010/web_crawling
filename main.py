import argparse
import csv
import html
import os
import re
import sys
import time

import requests
from dotenv import load_dotenv

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

API_URL = "https://openapi.naver.com/v1/search/local.json"
MAX_DISPLAY = 5  # Naver local search API hard limit; no pagination is supported.
REQUEST_INTERVAL_SEC = 0.3

GWANGJU_DISTRICTS = ["동구", "서구", "남구", "북구", "광산구"]

# The local search API caps each query at 5 results and offers no pagination,
# so we widen coverage per district by combining it with food categories.
FOOD_CATEGORIES = [
    "맛집",
    "한식",
    "중식",
    "일식",
    "양식",
    "분식",
    "고깃집",
    "국밥",
    "해산물",
    "카페",
    "치킨",
    "술집",
]

TAG_RE = re.compile(r"<.*?>")


def load_credentials():
    load_dotenv()
    client_id = os.getenv("NAVER_CLIENT_ID")
    client_secret = os.getenv("NAVER_CLIENT_SECRET")
    if not client_id or not client_secret:
        sys.exit(
            "NAVER_CLIENT_ID / NAVER_CLIENT_SECRET 환경변수가 설정되지 않았습니다.\n"
            "https://developers.naver.com 에서 애플리케이션을 등록하고 "
            "'검색' API 사용 설정을 한 뒤, .env 파일에 값을 채워주세요 "
            "(.env.example 참고)."
        )
    return client_id, client_secret


def clean_text(raw):
    return html.unescape(TAG_RE.sub("", raw)).strip()


def search_local(query, client_id, client_secret, display=MAX_DISPLAY):
    headers = {
        "X-Naver-Client-Id": client_id,
        "X-Naver-Client-Secret": client_secret,
    }
    params = {"query": query, "display": display, "sort": "comma"}
    response = requests.get(API_URL, headers=headers, params=params, timeout=10)
    if response.status_code == 401:
        sys.exit("네이버 API 인증에 실패했습니다. Client ID/Secret 값을 확인해주세요.")
    if response.status_code == 429:
        print("요청 한도를 초과했습니다. 잠시 후 다시 시도해주세요.", file=sys.stderr)
        return []
    response.raise_for_status()
    return response.json().get("items", [])


def collect_restaurants(districts, categories, client_id, client_secret):
    seen = set()
    rows = []
    for district in districts:
        for category in categories:
            query = f"광주 {district} {category}"
            items = search_local(query, client_id, client_secret)
            for item in items:
                name = clean_text(item.get("title", ""))
                address = item.get("address", "")
                key = (name, address)
                if key in seen:
                    continue
                seen.add(key)
                rows.append(
                    {
                        "구": district,
                        "검색어": query,
                        "상호명": name,
                        "카테고리": item.get("category", ""),
                        "지번주소": address,
                        "도로명주소": item.get("roadAddress", ""),
                        "전화번호": item.get("telephone", ""),
                        "링크": item.get("link", ""),
                    }
                )
            print(f"[{query}] {len(items)}건 조회 (누적 {len(rows)}건)")
            time.sleep(REQUEST_INTERVAL_SEC)
    return rows


def save_to_csv(rows, path):
    fieldnames = ["구", "검색어", "상호명", "카테고리", "지번주소", "도로명주소", "전화번호", "링크"]
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def parse_args():
    parser = argparse.ArgumentParser(description="광주광역시 구별 맛집 크롤러 (네이버 지역 검색 API)")
    parser.add_argument(
        "--districts",
        nargs="+",
        default=GWANGJU_DISTRICTS,
        help=f"대상 구 목록 (기본값: {', '.join(GWANGJU_DISTRICTS)})",
    )
    parser.add_argument(
        "--categories",
        nargs="+",
        default=FOOD_CATEGORIES,
        help="구와 조합할 검색 키워드 목록",
    )
    parser.add_argument(
        "--output",
        default="gwangju_restaurants.csv",
        help="결과를 저장할 CSV 경로 (기본값: gwangju_restaurants.csv)",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    client_id, client_secret = load_credentials()
    rows = collect_restaurants(args.districts, args.categories, client_id, client_secret)
    save_to_csv(rows, args.output)
    print(f"완료: 총 {len(rows)}건을 {args.output} 에 저장했습니다.")


if __name__ == "__main__":
    main()
