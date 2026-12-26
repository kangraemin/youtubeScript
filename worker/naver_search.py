import logging
import os
import html
import re
from difflib import SequenceMatcher
import threading
import time

import requests

logger = logging.getLogger(__name__)

REGION_MAP = {
    "서울": "서울",
    "경기": "경기",
    "인천": "인천",
    "부산": "부산",
    "대구": "대구",
    "대전": "대전",
    "광주": "광주",
    "울산": "울산",
    "세종": "세종",
    "강원": "강원",
    # 도(道) 풀네임은 짧은 키가 substring으로 매칭되지 않아 별도로 추가
    "충청북도": "충북",
    "충북": "충북",
    "충청남도": "충남",
    "충남": "충남",
    "전라북도": "전북",
    "전북": "전북",
    "전라남도": "전남",
    "전남": "전남",
    "경상북도": "경북",
    "경북": "경북",
    "경상남도": "경남",
    "경남": "경남",
    "제주": "제주",
}

# 주소-힌트 매칭용 지역 키워드. 광역 + 구/군/시 단위.
REGION_KEYWORDS = [
    "서울", "경기", "인천", "부산", "대구", "대전",
    "광주", "울산", "세종", "강원",
    "충북", "충남", "전북", "전남", "경북", "경남", "제주",
    # 서울 구
    "강남구", "서초구", "송파구", "마포구", "용산구", "성동구", "광진구",
    "종로구", "강서구", "양천구", "영등포구", "구로구", "금천구",
    "동작구", "관악구", "성북구", "도봉구", "노원구", "강북구", "은평구",
    "서대문구", "동대문구", "중랑구", "강동구",
    # 경기/인천 주요
    "수원", "성남", "고양", "용인", "부천", "안산", "안양",
    "의정부", "시흥", "파주", "광명", "하남", "남양주", "화성", "평택",
    # 부산
    "기장", "해운대", "수영", "사하", "사상", "동래", "금정", "영도", "연제",
    # 충청
    "청원", "흥덕", "청주", "유성", "대덕", "완산", "덕진",
    "아산", "천안", "공주", "논산",
    # 호남
    "광양", "여수", "순천", "목포", "군산", "전주",
    # 제주
    "제주시", "서귀포", "우도", "애월", "조천", "함덕",
]

API_URL = "https://openapi.naver.com/v1/search/local.json"


def _strip_html(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", text))


def _extract_region(address: str) -> str | None:
    """주소 맨 앞 행정구역만 본다. 뒤쪽까지 찾으면 '경기전길'이 경기, '새서울쇼핑'이 서울이 된다.
    전남광주(통합특별시)는 구면 광주, 시·군이면 전남이다."""
    words = address.split()
    if not words:
        return None
    if words[0].startswith("전남광주"):
        return "광주" if len(words) > 1 and words[1].endswith("구") else "전남"
    for keyword, region in REGION_MAP.items():
        if words[0].startswith(keyword):
            return region
    return None


def _hint_regions(hint: str | None) -> list[str]:
    """address_hint 문자열에서 REGION_KEYWORDS와 매칭되는 단어들을 뽑는다."""
    if not hint:
        return []
    return [kw for kw in REGION_KEYWORDS if kw in hint]


# 파이프라인이 영상 여러 개를 동시에 처리하면 초당 호출 한도를 넘어 429가 난다(2026-10-20) — 호출 간격을 둔다
_GAP = 0.15
_gate = threading.Lock()
_last = 0.0


def _throttle():
    global _last
    with _gate:
        wait = _last + _GAP - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last = time.monotonic()


def _search_candidates(query: str) -> list[dict]:
    """네이버 Local Search에서 후보 5개를 받는다."""
    headers = {
        "X-Naver-Client-Id": os.environ["NAVER_SEARCH_CLIENT_ID"],
        "X-Naver-Client-Secret": os.environ["NAVER_SEARCH_CLIENT_SECRET"],
    }
    try:
        for attempt in range(4):
            _throttle()
            resp = requests.get(
                API_URL, headers=headers,
                params={"query": query, "display": 5}, timeout=10,
            )
            if resp.status_code != 429 or attempt == 3:
                break
            time.sleep(1 + attempt)
        resp.raise_for_status()
        return resp.json().get("items", [])
    except Exception as e:
        logger.warning("Naver search failed for '%s': %s", query, e)
        return []


def _admin_stems(address: str) -> list[str]:
    """주소의 시·군·구·읍·면 이름에서 끝 글자를 뗀 줄기(2자 이상). "충청북도 단양군 가곡면" → ["단양", "가곡"]."""
    stems = []
    for w in address.split():
        m = re.fullmatch(r"([가-힣]{2,})(시|군|구|읍|면)", w)
        if m and "특별" not in m.group(1) and "광역" not in m.group(1):
            stems.append(m.group(1))
    return stems


def _region_score(addr: str, regions: list[str], hint: str) -> int:
    """hint 지역 키워드 수 + 주소의 시·군·구 이름이 hint에 나온 수."""
    score = sum(1 for kw in regions if kw in addr)
    if hint:
        score += sum(1 for st in _admin_stems(addr) if st in hint and st not in regions)
    return score


# 네이버 지역 검색은 같은 이름의 옷가게·학원도 준다(바찌 송파점이 셔츠 가게, 2026-11-03) — 음식과 무관한 업종은 후보에서 뺀다
NON_FOOD_CATEGORIES = (
    "쇼핑", "패션", "의류", "잡화", "미용", "네일", "병원", "의원", "약국", "부동산", "학원", "교육",
    "숙박", "호텔", "모텔", "자동차", "가구", "인테리어", "금융", "은행", "헬스", "종교", "교회",
)


def _is_non_food(item: dict) -> bool:
    cat = item.get("category") or ""
    return any(k in cat for k in NON_FOOD_CATEGORIES)


def _pick_best(items: list[dict], regions: list[str], hint: str = "") -> tuple[dict | None, int]:
    """후보 중 hint 지역이 주소에 많이 들어간 것을 고른다. (후보, 지역 점수)를 돌려준다.

    hint에 지역 단서가 없으면 첫 결과(점수 0).
    지역 단서가 있는데 모든 후보가 불일치면 (None, 0) (false positive 방지).
    REGION_KEYWORDS에 없는 시·군(고흥·단양 등)은 주소의 행정구역 이름이 hint에 있는지로 맞춘다.
    """
    items = [it for it in items if not _is_non_food(it)]
    if not items:
        return None, 0
    scored = []
    for it in items:
        addr = it.get("roadAddress") or it.get("address", "")
        scored.append((_region_score(addr, regions, hint or ""), it))
    scored.sort(key=lambda x: -x[0])
    top_score, top_item = scored[0]
    if top_score > 0:
        return top_item, top_score
    return (items[0], 0) if not regions else (None, 0)


def _norm_name(s: str) -> str:
    words = _strip_html(s or "").split()
    # 띄어 쓴 마지막 단어가 "○○점"이면 지점명으로 보고 뗀다(붙여 쓴 이름은 건드리지 않는다)
    if len(words) > 1 and words[-1].endswith("점"):
        words = words[:-1]
    return re.sub(r"[^가-힣A-Za-z0-9]", "", "".join(words)).lower()


def name_similar(a: str, b: str) -> bool:
    """공백·지점명("○○점")·문장부호를 지운 뒤 한쪽이 다른 쪽을 포함하면 같은 가게로 본다."""
    x, y = _norm_name(a), _norm_name(b)
    if not x or not y:
        return False
    return x in y or y in x


def name_close(a: str, b: str, threshold: float = 0.8) -> bool:
    """name_similar이거나, 글자 순서 기준 닮은 정도(difflib ratio)가 threshold 이상이면 같은 가게로 본다.

    자막 받아쓰기 오타(칙냉면/칡냉면)·"앤" 같은 한두 글자 차이를 살린다.
    """
    if name_similar(a, b):
        return True
    x, y = _norm_name(a), _norm_name(b)
    if len(x) < 3 or len(y) < 3:
        return False
    return SequenceMatcher(None, x, y).ratio() >= threshold


def _hint_has_street(hint: str, address: str) -> bool:
    """힌트에 도로명+번지("서애로1길 6-4")가 그대로 있으면 True."""
    m = re.search(r"([가-힣0-9]+(?:로|길)(?:\d+(?:번)?길)?)\s+(\d+(?:-\d+)?)", address or "")
    return bool(m and hint and f"{m.group(1)} {m.group(2)}" in hint)


def _hint_street(hint: str) -> str | None:
    m = re.search(r"([가-힣0-9]+(?:로|길))\s*(?:\d+번?길)?", hint or "")
    return m.group(1) if m else None


_METRO = {"서울", "부산", "대구", "인천", "광주", "대전", "울산", "세종", "제주"}


def _hint_districts(hint: str) -> list[str]:
    """힌트의 시·군·구 이름("강남구", "고흥군"). 광역시 이름("서울시"·"대구")은 뺀다."""
    out = []
    for w in re.findall(r"[가-힣]{2,}", hint or ""):
        m = re.fullmatch(r"([가-힣]{1,4})(구|시|군)", w)
        if m and w not in _METRO and m.group(1) not in _METRO and "특별" not in w and "광역" not in w:
            out.append(w)
    return out


def _branch(s: str) -> str | None:
    """띄어 쓴 마지막 단어의 지점명("하비오점" → "하비오"). 없으면 None."""
    words = _strip_html(s or "").split()
    if len(words) > 1 and words[-1].endswith("점") and len(words[-1]) > 1:
        return words[-1][:-1]
    return None


def _confident(name: str, found: str, address: str, regions: list[str], hint: str, region_score: int) -> bool:
    """확신 high 판정.

    - 힌트에 도로명+번지가 그대로 있으면 high
    - 이름이 포함 관계(name_similar)고 지역이 하나라도 맞으면 high
    - 이름이 철자만 다른 정도(name_close)면 더 엄격히: 힌트 지역 키워드가 주소에 전부 있고,
      힌트에 도로명이 있으면 주소의 도로명과도 같아야 high
    """
    if _hint_has_street(hint, address):
        return True
    if region_score < 1:
        return False
    # "서울"만 맞고 구가 다르면 같은 이름의 다른 지점이다(나이쏘이 강남점 영상에 하비오점이 붙던 것)
    districts = _hint_districts(hint)
    if districts and not any(d in address for d in districts):
        return False
    # 지점명이 둘 다 있는데 다르면 다른 지점이다
    a, b = _branch(name), _branch(found)
    if a and b and a != b:
        return False
    if name_similar(name, found):
        return True
    if not name_close(name, found):
        return False
    if any(kw not in address for kw in regions):
        return False
    street = _hint_street(hint)
    return not street or street in address


# 해외 단서. 국내 지도에서 찾으면 이름만 같은 엉뚱한 국내 가게에 붙는다(워싱턴 잉걸 → 서울, 후쿠오카 마코토 → 강남)
# 첫 단어가 나라·도시 이름일 때만 해외로 본다. 아무 데나 찾으면 "이태원 인도 식당"·"파리바게뜨 옆"이 해외가 된다
_OVERSEAS_WORDS = frozenset(
    "일본 도쿄 오사카 오사카성 교토 후쿠오카 나고야 삿포로 고베 히로시마 오키나와 홋카이도 도쿠시마 마쓰야마 다카마쓰 요코하마 나라현"
    " 미국 뉴욕 워싱턴 로스앤젤레스 LA 하와이 캐나다 호주 시드니 영국 런던 프랑스 독일 이탈리아 스페인 튀르키예 터키 이스탄불"
    " 중국 상하이 베이징 홍콩 마카오 대만 타이베이 타이난 가오슝 태국 방콕 치앙마이 베트남 하노이 호치민 다낭 필리핀 마닐라"
    " 말레이시아 쿠알라룸푸르 싱가포르 인도네시아 인도 뉴델리 몽골 울란바토르 우즈베키스탄 타슈켄트 카자흐스탄".split())


def is_overseas_hint(hint: str | None) -> bool:
    """위치 단서가 해외인지. 첫 단어가 해외 나라·도시거나 일본어 가나가 있으면 해외(일본어로 적은 서울·부산은 국내)."""
    hint = (hint or "").strip()
    if not hint or _extract_region(hint):
        return False
    word = re.split(r"[\s,/(]+", hint)[0]
    if word in _OVERSEAS_WORDS or re.sub(r"(시|현|주)$", "", word) in _OVERSEAS_WORDS:
        return True
    return bool(re.search(r"[\u3041-\u3096\u30a1-\u30fa]", hint)) and not re.search(r"ソウル|プサン|釜山|韓国", hint)


NEAR_KM = 1.0  # 유튜버가 단 지도 링크에서 이보다 멀면 다른 지점이다


def search_restaurant(name: str, address_hint: str = "", near: tuple[float, float] | None = None) -> dict | None:
    """`{hint} {name}` → `{name}` → `{name} 맛집` 순으로 찾아 확신 있는(high) 결과를 돌려준다.

    앞 단계가 low면 멈추지 않고 다음 단계를 더 본다. 끝까지 high가 없으면 처음 나온 low를 준다(숨김·검수용).
    near는 영상 설명란 지도 링크의 (위도, 경도). 있으면 1km 밖 결과는 버린다.
    해외 단서면 찾지 않는다.

    Returns dict(name, confidence, address, lat, lng, region, naver_place_id) or None.
    """
    from kakao_map import km

    if is_overseas_hint(address_hint):
        return None
    regions = _hint_regions(address_hint)
    queries = [f"{address_hint} {name}"] if address_hint else []
    queries += [name, f"{name} 맛집"]

    first_low = None
    for query in queries:
        items = []
        for it in _search_candidates(query):
            try:
                it["_lat"], it["_lng"] = int(it["mapy"]) / 10_000_000, int(it["mapx"]) / 10_000_000
            except (ValueError, KeyError, TypeError):
                it["_lat"] = it["_lng"] = None
            if near and (it["_lat"] is None or km(*near, it["_lat"], it["_lng"]) > NEAR_KM):
                continue
            items.append(it)
        item, region_score = _pick_best(items, regions, address_hint)
        if not item:
            continue
        address = item.get("roadAddress") or item.get("address", "")
        found_name = _strip_html(item.get("title", name))
        # 지역 힌트가 주소와 맞고 이름도 비슷해야 high. 나머지는 관리자 검수(is_visible=false)로 보낸다
        high = _confident(name, found_name, address, regions, address_hint, region_score)
        loc = {
            "name": found_name,
            "confidence": "high" if high else "low",
            "address": address,
            "lat": item["_lat"],
            "lng": item["_lng"],
            "region": _extract_region(address),
            "naver_place_id": None,
        }
        if high:
            return loc
        first_low = first_low or loc
    return first_low
