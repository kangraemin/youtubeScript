"""카카오 지도 장소 검색. 네이버 지역검색 하나만 믿으면 멀쩡한 가게를 폐업으로 보거나 다른 지점에 잇는다(2026-12-27).

키는 .env.local의 KAKAO_REST_KEY, 없으면 ~/.claude/.env의 AREA_KAKAO_REST_KEY를 쓴다.
"""
import logging
import math
import os
import time

import requests

logger = logging.getLogger(__name__)
URL = "https://dapi.kakao.com/v2/local/search/keyword.json"


def _key() -> str | None:
    for k in ("KAKAO_REST_KEY", "AREA_KAKAO_REST_KEY"):
        if os.environ.get(k):
            return os.environ[k]
    try:
        with open(os.path.expanduser("~/.claude/.env"), encoding="utf-8") as f:
            for line in f:
                if line.startswith("AREA_KAKAO_REST_KEY="):
                    return line.split("=", 1)[1].strip().strip("\"'") or None
    except OSError:
        pass
    return None


def km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    a, b, c, d = map(math.radians, (lat1, lng1, lat2, lng2))
    h = math.sin((c - a) / 2) ** 2 + math.cos(a) * math.cos(c) * math.sin((d - b) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def search_near(name: str, lat: float, lng: float, radius_m: int = 300) -> list[dict] | None:
    """좌표 주변에서 이름으로 찾은 음식점·카페. 가까운 순. 키가 없거나 호출이 실패하면 None(모름)."""
    key = _key()
    if not key:
        return None
    for attempt in range(3):
        try:
            r = requests.get(URL, headers={"Authorization": f"KakaoAK {key}"}, timeout=10,
                             params={"query": name[:100], "x": lng, "y": lat, "radius": radius_m, "sort": "distance"})
            r.raise_for_status()
            return [{"name": d["place_name"], "address": d["road_address_name"] or d["address_name"],
                     "lat": float(d["y"]), "lng": float(d["x"])}
                    for d in r.json()["documents"] if d["category_name"].startswith(("음식점", "가정,생활"))]
        except (requests.RequestException, KeyError, ValueError) as e:
            if attempt == 2:
                logger.warning("Kakao search failed for '%s': %s", name, e)
            time.sleep(1 + attempt)
    return None
