"""엉뚱한 가게에 잇기·멀쩡한 가게 폐업 처리 재발 방지(2026-12-27: 포석정 신촌점 영상이 고속터미널점에, 437곳 중 395곳 폐업 오판)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "worker"))

import closure_check as cc  # noqa: E402
import description_parser as dp  # noqa: E402
import naver_search as ns  # noqa: E402


def item(title, addr, lat, lng, cat="음식점>한식"):
    return {"title": title, "roadAddress": addr, "category": cat, "mapy": str(int(lat * 1e7)), "mapx": str(int(lng * 1e7))}


TERMINAL = item("포석정", "서울특별시 서초구 신반포로 194", 37.5047, 127.0050)
SINCHON = item("포석정", "서울특별시 서대문구 연세로11길 25", 37.5588, 126.9354)


def search_with(monkeypatch, by_query):
    calls = []
    monkeypatch.setattr(ns, "_search_candidates", lambda q: calls.append(q) or [dict(i) for i in by_query.get(q, [])])
    return calls


def test_low_first_query_does_not_stop_search(monkeypatch):
    search_with(monkeypatch, {"서울 서대문구 포석정": [TERMINAL], "포석정": [TERMINAL, SINCHON]})
    r = ns.search_restaurant("포석정", "서울 서대문구")
    assert (r["confidence"], r["address"]) == ("high", SINCHON["roadAddress"])


def test_only_wrong_branch_stays_low(monkeypatch):
    search_with(monkeypatch, {"서울 서대문구 포석정": [TERMINAL], "포석정": [TERMINAL]})
    assert ns.search_restaurant("포석정", "서울 서대문구")["confidence"] == "low"


def test_map_link_point_drops_far_branch(monkeypatch):
    search_with(monkeypatch, {"서울 포석정": [TERMINAL, SINCHON]})
    assert ns.search_restaurant("포석정", "서울", (37.5588, 126.9354))["address"] == SINCHON["roadAddress"]
    search_with(monkeypatch, {"서울 포석정": [TERMINAL]})
    assert ns.search_restaurant("포석정", "서울", (37.5588, 126.9354)) is None


def test_overseas_hint_never_searched(monkeypatch):
    calls = search_with(monkeypatch, {"잉걸": [TERMINAL]})
    assert ns.search_restaurant("잉걸", "미국 워싱턴 D.C.") is None
    assert calls == []


def test_overseas_hint_words():
    for h in ("도쿄 미나토구 신바시 2-15-12", "일본 가가와현 다카마쓰시", "후쿠오카 하카타역", "오사카성 근처", "京都市 ラーメン通り"):
        assert ns.is_overseas_hint(h), h
    for h in ("", None, "서울 용산구 이태원 인도 식당", "파리바게뜨 옆", "경기 남양주시 별내동, 파리바게뜨 근처", "안산 단원구 원곡동 중국 식당 거리",
              "부산 일본인학교 옆", "ソウル市麻浦区 望遠洞", "종로・을지로"):
        assert not ns.is_overseas_hint(h), h


def test_open_when_address_written_differently():
    search = lambda q: [item("진미식당", "서울 마포구 마포대로 186-6 1층", 37.5480, 126.9560)]  # noqa: E731
    assert cc._status_by_search("진미식당", "서울특별시 마포구 마포대로 186-6", search, 37.5481, 126.9561, lambda *a: []) == "open"


def test_kakao_can_keep_store_open():
    near = lambda *a: [{"name": "진미식당"}]  # noqa: E731
    assert cc._status_by_search("진미식당", "서울 마포구 1", lambda q: [TERMINAL], 37.5, 126.9, near) == "open"


def test_closed_only_when_both_maps_miss():
    args = ("진미식당", "서울 마포구 1", lambda q: [TERMINAL])
    assert cc._status_by_search(*args, 37.5, 126.9, lambda *a: []) == "closed"
    assert cc._status_by_search(*args, 37.5, 126.9, lambda *a: None) == "unknown"  # 카카오 고장
    assert cc._status_by_search(*args, None, None, lambda *a: []) == "unknown"  # 좌표 없음
    assert cc._status_by_search("진미식당", "서울 마포구 1", lambda q: [], 37.5, 126.9, lambda *a: []) == "unknown"


def test_overseas_store_is_not_checked():
    assert cc._is_overseas("〒760-0012 가가와현 다카마쓰시")
    assert cc._is_overseas("홍콩", "일본")
    assert not cc._is_overseas("서울특별시 중구 명동10길 19-10", "서울")


class FakeDB:
    def __init__(self, rows):
        self.rows, self.writes = rows, []

    def table(self, _): return self
    def select(self, _): self.upd = None; return self
    def order(self, *a, **k): return self
    def limit(self, _): return self
    def update(self, u): self.upd = u; return self

    def eq(self, k, v):
        self.key = v
        return self

    def execute(self):
        if self.upd is not None:
            self.writes.append((self.key, self.upd))
        return type("R", (), {"data": self.rows})()


def run_recheck(monkeypatch, n, closed_ids):
    import d1_client
    rows = [{"id": i, "name": str(i), "address": "서울 중구 1", "region": "서울", "lat": 1, "lng": 1, "naver_place_id": None} for i in range(n)]
    rows.append({"id": 9999, "name": "켄짱", "address": "〒760-0012", "region": "일본", "lat": 1, "lng": 1, "naver_place_id": None})
    db = FakeDB(rows)
    monkeypatch.setattr(d1_client, "get_d1", lambda: db)
    monkeypatch.setattr(cc.time, "sleep", lambda _: None)
    monkeypatch.setattr(cc, "_status_by_search", lambda name, *a: "closed" if int(name) in closed_ids else "open")
    return db, cc.recheck_all()


def test_mass_closing_is_stopped(monkeypatch):
    db, stats = run_recheck(monkeypatch, 100, set(range(40)))
    assert stats["stopped"] == 40 and stats["closed"] == 0 and stats["overseas"] == 1
    assert not any("closed_at" in u for _, u in db.writes)
    assert 9999 not in [k for k, _ in db.writes]


def test_few_closings_are_written(monkeypatch):
    db, stats = run_recheck(monkeypatch, 100, {3, 4})
    assert stats["closed"] == 2 and "stopped" not in stats
    assert sorted(k for k, u in db.writes if u.get("closed_at")) == [3, 4]


def test_google_map_link_point():
    u = "https://www.google.com/maps/place/%ED%8F%AC%EC%84%9D%EC%A0%95/@37.55,126.93,17z/data=!3m1!4b1!4m6!3m5!1s0x0:0x1!8m2!3d37.5588374!4d126.9354124"
    assert dp._google_point(u) == {"name": "포석정", "lat": 37.5588374, "lng": 126.9354124}
    assert dp._google_point("https://www.google.com/maps/@37.5,126.9,17z") is None
