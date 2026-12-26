#!/usr/bin/env python3
"""폐업 가게 판정 + 월 1회 재점검.

확인한 사실 (2026-10-19 실측)
- m.place.naver.com/restaurant/<place_id>/home HTML의 window.__APOLLO_STATE__에
  PlaceDetailBase:<id>(이름·카테고리·주소·좌표)와 businessStatusDescription.status("영업 전" 등)가 들어 있다.
- 예전에 쓰던 map.naver.com/v5/api/place/summary/<id>는 301만 돌려준다(고장).
- 없는 place_id도 200을 돌려준다. 그래서 PlaceDetailBase가 없으면 "없는 가게"로 본다.
- 공식 지역검색 API는 place_id와 영업 상태를 주지 않는다.

Usage:
    python worker/closure_check.py --place 1556905994
    python worker/closure_check.py --recheck-all [--limit 500]
"""
import argparse
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from typing import Literal

import requests
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env.local"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

logger = logging.getLogger(__name__)

PLACE_URL = "https://m.place.naver.com/restaurant/{place_id}/home"
UA = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148"}
_STATE = re.compile(r"window\.__APOLLO_STATE__\s*=\s*")
_CLOSED = re.compile(r"폐업|영업\s*종료|휴업")


def fetch_place(place_id: str) -> dict | None:
    """place_id → {naver_place_id, name, category, address, lat, lng, status}. 페이지를 못 읽으면 None.

    status: "open" / "closed" / "unknown". 가게 정보가 아예 없으면 status="closed"로 돌려준다(없는 가게).
    """
    try:
        r = requests.get(PLACE_URL.format(place_id=place_id), headers=UA, timeout=10)
    except requests.RequestException as e:
        logger.warning("place page failed %s: %s", place_id, e)
        return None
    if r.status_code == 404:
        return {"naver_place_id": str(place_id), "status": "closed"}
    if r.status_code != 200:
        return None
    r.encoding = "utf-8"
    m = _STATE.search(r.text)
    if not m:
        return None
    try:
        state, _ = json.JSONDecoder().raw_decode(r.text, m.end())
    except json.JSONDecodeError:
        return None

    base = state.get(f"PlaceDetailBase:{place_id}")
    if not base:
        return {"naver_place_id": str(place_id), "status": "closed"}

    status = "open"
    for v in state.values():
        if isinstance(v, dict) and v.get("__typename") == "BusinessStatusDescription":
            text = f"{v.get('status') or ''} {v.get('description') or ''}"
            if _CLOSED.search(text):
                status = "closed"
            break
    if _CLOSED.search(base.get("name") or ""):
        status = "closed"

    coord = base.get("coordinate") or {}
    try:
        lat, lng = float(coord.get("y")), float(coord.get("x"))
    except (TypeError, ValueError):
        lat = lng = None
    return {
        "naver_place_id": str(place_id),
        "name": base.get("name"),
        "category": base.get("category"),
        "address": base.get("roadAddress") or base.get("address"),
        "lat": lat,
        "lng": lng,
        "status": status,
    }


def get_place_status(place_id: str) -> Literal["open", "closed", "unknown"]:
    info = fetch_place(place_id)
    return info["status"] if info else "unknown"


def _squash(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def _is_overseas(address: str, region: str | None = None) -> bool:
    """일본 등 해외 가게. 네이버·카카오에 안 나오는 게 당연하므로 폐업으로 보면 안 된다."""
    return region == "일본" or bool(re.search(r"〒|^일본|[\u3041-\u3096\u30a1-\u30fa]", address or ""))


def _same_store(name: str, address: str, lat, lng, item: dict) -> bool:
    """검색 결과가 같은 가게인지. 주소 글자가 같거나, 이름이 비슷하고 300m 안이면 같다.

    주소 글자만 비교하면 "서울"/"서울특별시", 층 표기, 새 도로명 차이로 영업 중인 가게가 폐업이 된다(2026-12: 437곳 중 395곳 오판).
    """
    from kakao_map import km
    from naver_search import name_close

    found = item.get("roadAddress") or item.get("address") or ""
    if found and _squash(found) == _squash(address):
        return True
    if lat is None or lng is None or not name_close(name, item.get("title") or ""):
        return False
    try:
        return km(lat, lng, int(item["mapy"]) / 1e7, int(item["mapx"]) / 1e7) <= 0.3
    except (KeyError, ValueError, TypeError):
        return False


def _status_by_search(name: str, address: str, search, lat=None, lng=None, near=None) -> str:
    """place_id 없는 가게: 네이버와 카카오 둘 다에 없을 때만 closed.

    네이버는 "주소 앞 두 단어 + 이름"과 "이름"으로 두 번 찾는다. 검색이 다 비거나(API 오류일 수도)
    카카오를 못 물어봤거나 좌표가 없으면 unknown으로 두고 닫지 않는다.
    """
    from kakao_map import search_near
    from naver_search import name_close

    prefix = " ".join(address.split()[:2])
    seen_any = False
    for query in (f"{prefix} {name}".strip(), name):
        items = search(query)
        seen_any = seen_any or bool(items)
        if any(_same_store(name, address, lat, lng, it) for it in items):
            return "open"
    if not seen_any or lat is None or lng is None:
        return "unknown"
    hits = (near or search_near)(name, lat, lng)
    if hits is None:
        return "unknown"
    return "open" if any(name_close(name, h["name"]) for h in hits) else "closed"


# 한 번에 이보다 많이 닫히면 가게가 아니라 검사가 고장 난 것이다 → 아무것도 닫지 않는다
MAX_CLOSE_MIN, MAX_CLOSE_RATE = 20, 0.03


def too_many_closed(closed: int, checked: int) -> bool:
    return closed > max(MAX_CLOSE_MIN, checked * MAX_CLOSE_RATE)


def recheck_all(limit: int = 0) -> dict:
    """저장된 보이는 국내 가게를 다시 확인해 폐업이면 is_visible=false, closed_at=지금으로 둔다.

    place_id가 있으면 플레이스 페이지로, 없으면 네이버·카카오 검색으로 본다. 닫기는 끝까지 확인한 뒤 한꺼번에 한다.
    """
    from d1_client import get_d1, now_iso
    from naver_search import _search_candidates

    db = get_d1()
    q = (db.table("restaurants").select("id,name,address,region,lat,lng,naver_place_id")
         .eq("is_visible", True).order("closed_checked_at", desc=False, nullsfirst=True))
    rows = (q.limit(limit) if limit else q).execute().data or []
    now = now_iso()
    stats = {"checked": 0, "closed": 0, "unknown": 0, "overseas": 0}
    closing = []
    for row in rows:
        address = row.get("address") or ""
        if _is_overseas(address, row.get("region")):
            stats["overseas"] += 1
            continue
        if row.get("naver_place_id"):
            status = get_place_status(row["naver_place_id"])
        else:
            status = _status_by_search(row["name"], address, _search_candidates, row.get("lat"), row.get("lng"))
        stats["checked"] += 1
        if status == "closed":
            closing.append(row)
            continue
        if status == "unknown":
            stats["unknown"] += 1
        db.table("restaurants").update({"closed_checked_at": now}).eq("id", row["id"]).execute()
        time.sleep(0.3)
    if too_many_closed(len(closing), stats["checked"]):
        stats["stopped"] = len(closing)
        logger.error("폐업 후보 %d곳/%d곳은 너무 많아 아무것도 닫지 않음: %s", len(closing), stats["checked"],
                     ", ".join(f"{r['id']} {r['name']}" for r in closing[:30]))
        return stats
    for row in closing:
        # 지도·목록에서는 빼고, 먹맵 상세 주소는 404 대신 폐업 안내를 보여 준다(closed_at)
        db.table("restaurants").update({"closed_checked_at": now, "is_visible": False, "closed_at": now}
                                       ).eq("id", row["id"]).execute()
        stats["closed"] += 1
        logger.info("폐업 처리: %s (%s)", row["name"], row.get("address"))
    return stats


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    p = argparse.ArgumentParser(description="네이버 플레이스 폐업 판정")
    p.add_argument("--place", help="place_id 하나 확인")
    p.add_argument("--recheck-all", action="store_true", help="저장된 가게 전체 재점검(월 1회)")
    p.add_argument("--limit", type=int, default=0)
    args = p.parse_args()
    if args.place:
        print(json.dumps(fetch_place(args.place), ensure_ascii=False))
    elif args.recheck_all:
        stats = recheck_all(args.limit)
        print(json.dumps(stats, ensure_ascii=False))
        if "stopped" in stats:
            sys.exit(1)
    else:
        p.print_help()


if __name__ == "__main__":
    main()
