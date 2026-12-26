#!/usr/bin/env python3
"""무인양품(MUJI) 한국 공식 온라인스토어 전체 세일 → PWA data.json

수집 범위
---------
- mujikorea.co.kr(공식 온라인스토어) BFF 상품 목록 API를 카테고리(중분류)별로 전수 조회
  · 의복: 남성(5) · 여성(6) · 패션잡화(8)
  · 생활: 주방용품(22) · 여행용품(208) · 패브릭(23: 침구·리빙 패브릭) · 수납/정리(24) · 가구(25)
          생활용품(26) · 가전/디지털(27) · 문구(28) · 반려동물(168)
  · 식품: 간편조리(9) · 스낵(10)
  · 뷰티: 스킨케어(179) · 바디&헤어(213) · 구강케어(219) · 뷰티소품(222) · 프래그런스(205)
  · 아동(7: 키즈 44 · 베이비 45)은 '디그샷 베이비' 앱에 있으므로 제외
- 실재고 할인 상품만: 옵션(컬러·사이즈) 단위로 재고가 있고 (판매가 + 옵션 조정가) < 정가인 것
  · MUJI는 '가격인하'(정가 > 판매가) 외에 '일부 컬러 할인'(특정 컬러/사이즈 옵션에 음수 adjust_price)도
    할인으로 취급한다. 옵션 실판매가 = sell_price + adjust_price.
  · 품절(재고 0·SOLDOUT) 옵션은 사이즈 칩에서도 뺀다.
- 동일 모델(같은 이름·같은 정가·같은 판매가)이 여러 product_id(컬러·사이즈별 상품)로 나뉜 경우
  (침구·슬리퍼·스니커 등 MUJI 특유의 판매 구조)는 카드 하나로 묶고,
  이름 접미사(' · ○○')가 컬러/사이즈가 아닌 다른 디자인명(카드·테이프 등)이면 묶지 않는다.
- 카드 글꼴: 후기·별점은 넣지 않는다.

가격·할인 날짜
--------------
- MUJI API에는 할인 시작일이 없다 → first_seen(이 상품이 세일 목록에 처음 들어온 날)과
  last_drop_at(가격이 마지막으로 내려간 시각)을 data.json에 영구 보존하며,
  sale_date = max(last_drop_at, first_seen). (동률 정렬은 프런트에서 할인율 높은순 → 가격 낮은순)

특이사항
--------
- 전일 최종 스냅샷(prev_day_snapshot.json) 대비 신규(new) / 추가 인하(drops) / 품절·내려감(gone)
- 내려간 상품은 이번 수집에서 받은 전체 카탈로그로 현재 상태를 확인해 사유를 정한다:
  · sold_out   : 카탈로그에 없거나 재고 있는 옵션 없음
  · sale_ended : 재고는 있는데 지금 최저 판매가가 이전 세일가보다 비쌈 (이전가격 → 현재가격)
  · size_out   : 재고 있음 + 현재가 <= 이전가 (다른 사이즈·컬러만 남음)
  · unknown    : 확인 불가

실행
----
    python3 scrape.py                 # 10:00 KST: data.json만 갱신 (전일 최종 스냅샷 유지)
    python3 scrape.py --finalize-day  # 19:00 KST: data.json 갱신 + prev_day_snapshot.json 갱신
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import requests
from PIL import Image

# ---------------------------------------------------------------------------
# 상수
# ---------------------------------------------------------------------------
OUT_DIR = Path(__file__).resolve().parent
THUMB_DIR = OUT_DIR / "thumbs"
CACHE_DIR = OUT_DIR / ".cache"
CACHE_TTL = 1800  # 30분 내 응답은 재사용 (로컬 재실행·중단 복구용)

BASE = "https://mujikorea.co.kr"
SEARCH_PATH = "/api/bff/api/products/search/list"
PRODUCT_URL = "https://mujikorea.co.kr/products/view/{pid}"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": UA,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ko-KR,ko;q=0.9",
    "Referer": "https://mujikorea.co.kr/",
}

KST = ZoneInfo("Asia/Seoul")
PAGE_SIZE = 100
THUMB_SIZE = 160
THUMB_QUALITY = 74

# 성인·생활 전체 범위의 중분류(level 2) 카테고리 id — 아동(7) 제외
GROUPS: List[int] = [
    5,    # 의복 › 남성
    6,    # 의복 › 여성
    8,    # 의복 › 패션잡화
    22,   # 생활 › 주방용품
    208,  # 생활 › 여행용품
    23,   # 생활 › 패브릭 (침구 / 리빙 패브릭)
    24,   # 생활 › 수납/정리
    25,   # 생활 › 가구
    26,   # 생활 › 생활용품
    27,   # 생활 › 가전/디지털
    28,   # 생활 › 문구
    168,  # 생활 › 반려동물
    9,    # 식품 › 간편조리
    10,   # 식품 › 스낵
    179,  # 뷰티 › 스킨케어
    213,  # 뷰티 › 바디&헤어
    219,  # 뷰티 › 구강케어
    222,  # 뷰티 › 뷰티소품
    205,  # 뷰티 › 프래그런스
]

# 중분류 → 앱의 '구분'(카테고리 드롭박스) + 성별
CAT_BY_GROUP = {
    5: "의류", 6: "의류", 8: "잡화",
    22: "주방용품", 208: "여행용품", 24: "수납/정리", 25: "가구", 26: "생활용품",
    27: "가전/디지털", 28: "문구", 168: "반려동물",
    9: "식품", 10: "식품",
    179: "뷰티", 213: "뷰티", 219: "뷰티", 222: "뷰티", 205: "뷰티",
}
GENDER_BY_GROUP = {5: "MEN", 6: "WOMEN", 8: "UNISEX"}

# 카테고리 표시 순서
CAT_ORDER = [
    "의류", "잡화", "침구", "패브릭", "주방용품", "생활용품", "수납/정리", "가구",
    "문구", "가전/디지털", "반려동물", "여행용품", "식품", "뷰티",
]

# 옵션 사이즈가 의미 없는 자리표시자
SIZE_PLACEHOLDER = re.compile(r"^(free|xxx|one\s*size|onesize|none|n/?a|기타|-|\.)$", re.I)
COLOR_PLACEHOLDER = {"기타", "none", "n/a", "-"}

SIZE_LETTER_ORDER = ["3XS", "XXS", "XS", "S", "M", "L", "XL", "XXL", "2XL", "3XL", "4XL", "5XL"]
SIZE_BED_ORDER = ["SS", "S", "SD", "D", "Q", "K", "KK"]

_tls = threading.local()
_print_lock = threading.Lock()


def log(*a: Any, **kw: Any) -> None:
    with _print_lock:
        print(*a, flush=True, **kw)


# ---------------------------------------------------------------------------
# 캐시 · 네트워크
# ---------------------------------------------------------------------------
def _cache_path(key: str) -> Path:
    h = hashlib.sha1(key.encode("utf-8")).hexdigest()[:24]
    return CACHE_DIR / f"{h}.json"


def _cache_get(key: str) -> Optional[Dict[str, Any]]:
    p = _cache_path(key)
    try:
        if p.exists() and time.time() - p.stat().st_mtime < CACHE_TTL:
            return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        pass
    return None


def _cache_put(key: str, data: Dict[str, Any]) -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        _cache_path(key).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


class RateLimiter:
    def __init__(self, interval: float) -> None:
        self.interval = interval
        self.lock = threading.Lock()
        self.last = 0.0

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            d = self.last + self.interval - now
            if d > 0:
                time.sleep(d)
            self.last = time.monotonic()


def get_session() -> requests.Session:
    s = getattr(_tls, "session", None)
    if s is None:
        s = requests.Session()
        s.headers.update(HEADERS)
        _tls.session = s
    return s


def fetch_json(url: str, limiter: RateLimiter, tries: int = 4, timeout: int = 35) -> Optional[Dict[str, Any]]:
    cached = _cache_get(url)
    if cached is not None:
        return cached
    last = ""
    for attempt in range(tries):
        limiter.wait()
        try:
            r = get_session().get(url, timeout=timeout)
            if r.status_code == 200:
                try:
                    data = r.json()
                    _cache_put(url, data)
                    return data
                except ValueError:
                    last = "not json"
            elif r.status_code in (403, 429, 503):
                last = f"HTTP {r.status_code}"
                time.sleep(4.0 + attempt * 6.0)
                continue
            else:
                last = f"HTTP {r.status_code}"
        except Exception as e:  # noqa: BLE001
            last = repr(e)[:120]
        time.sleep(1.0 + attempt * 1.5)
    log(f"  [fetch fail] {url} ({last})", file=sys.stderr)
    return None


def fetch_bytes(url: str, limiter: RateLimiter, tries: int = 3, timeout: int = 30) -> Optional[bytes]:
    cached = _cache_get("IMG:" + url)
    if cached is not None and cached.get("b64"):
        try:
            import base64
            return base64.b64decode(cached["b64"])
        except Exception:  # noqa: BLE001
            pass
    for attempt in range(tries):
        limiter.wait()
        try:
            r = get_session().get(url, timeout=timeout, headers={"User-Agent": UA, "Accept": "image/*,*/*;q=0.8"})
            if r.status_code == 200 and len(r.content) > 300:
                return r.content
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.8 + attempt * 1.2)
    return None


# ---------------------------------------------------------------------------
# 상품 목록 API
# ---------------------------------------------------------------------------
def list_url(cid: int, page: int, size: int = PAGE_SIZE) -> str:
    return f"{BASE}{SEARCH_PATH}?category_id={cid}&page={page}&display_size={size}"


def discover_leaves(limiter: RateLimiter) -> List[Dict[str, Any]]:
    """중분류 19곳 → 소분류(level 3) 목록을 API categoryInfo로 확인. 없으면 중분류 자체가 잎."""
    leaves: List[Dict[str, Any]] = []
    for gid in GROUPS:
        d = fetch_json(list_url(gid, 1, 1), limiter)
        ci = ((d or {}).get("data") or {}).get("categoryInfo") or {}
        gname = str(ci.get("name") or gid).strip()
        root_names = [n.get("name") for n in (ci.get("navigation") or []) if isinstance(n, dict) and n.get("name")]
        root = root_names[0] if root_names else ""
        kids = [c for c in (ci.get("children") or []) if isinstance(c, dict) and c.get("category_id")]
        if kids:
            for c in kids:
                leaves.append({
                    "leaf_id": int(c["category_id"]), "leaf": str(c.get("name") or "").strip(),
                    "gid": gid, "group": gname, "root": root,
                })
        else:
            leaves.append({"leaf_id": gid, "leaf": gname, "gid": gid, "group": gname, "root": root})
        time.sleep(0.1)
    return leaves


def fetch_leaf_rows(leaf: Dict[str, Any], limiter: RateLimiter) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    page = 1
    last = 1
    while page <= last and page <= 40:
        d = fetch_json(list_url(leaf["leaf_id"], page, PAGE_SIZE), limiter)
        if not d or not d.get("success"):
            break
        data = d.get("data") or {}
        rows.extend(data.get("rows") or [])
        last = int((data.get("paginate") or {}).get("last_page") or 1)
        page += 1
    return rows


def fetch_catalog(limiter: RateLimiter) -> Tuple[Dict[int, Dict[str, Any]], List[Dict[str, Any]]]:
    """전체 카탈로그(성인·생활 범위) — pid → {row, gid, group, leaf, root}"""
    leaves = discover_leaves(limiter)
    log(f"   중분류 {len(GROUPS)}곳 · 소분류 {len(leaves)}곳")

    def work(leaf: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        try:
            return leaf, fetch_leaf_rows(leaf, limiter)
        except Exception as e:  # noqa: BLE001
            log(f"  [leaf err] {leaf.get('leaf')} {e}", file=sys.stderr)
            return leaf, []

    catalog: Dict[int, Dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=2) as ex:
        for leaf, rows in ex.map(work, leaves):
            for r in rows:
                pid = r.get("product_id")
                if pid is None:
                    continue
                pid = int(pid)
                if pid not in catalog:
                    catalog[pid] = {
                        "row": r, "gid": leaf["gid"], "group": leaf["group"],
                        "leaf": leaf["leaf"], "root": leaf["root"],
                    }
    log(f"   카탈로그 상품 {len(catalog)}개")
    return catalog, leaves


# ---------------------------------------------------------------------------
# 옵션 · 가격 파싱
# ---------------------------------------------------------------------------
def money(v: Any) -> int:
    if v is None:
        return 0
    if isinstance(v, (int, float)):
        return int(v)
    try:
        return int(float(str(v).replace(",", "").strip() or 0))
    except Exception:  # noqa: BLE001
        return 0


def norm_size(s: Any) -> str:
    t = re.sub(r"\s+", " ", str(s or "").strip())
    if not t or SIZE_PLACEHOLDER.match(t):
        return ""
    return t


def clean_color(c: Any) -> str:
    t = str(c or "").strip()
    if not t or t.lower() in COLOR_PLACEHOLDER:
        return ""
    return t


def row_variants(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    """옵션(컬러·사이즈) 단위 목록: color, size, on(재고 있음), adj(조정가), img"""
    out: List[Dict[str, Any]] = []
    opts = row.get("options") or {}
    if not isinstance(opts, dict):
        return out
    for key, v in opts.items():
        if not isinstance(v, dict):
            continue
        if isinstance(v.get("sizes"), list):  # 컬러 → 사이즈 구조
            color = clean_color(v.get("color_name") or key)
            imgs = v.get("images") or []
            img = (imgs[0] if imgs else "") or v.get("image_chip") or ""
            for s in v["sizes"]:
                if not isinstance(s, dict):
                    continue
                stock = money(s.get("stock"))
                state = str(s.get("sale_state") or "").upper()
                disp = str(s.get("is_display", 1))
                on = stock > 0 and state not in ("SOLDOUT", "OFF", "SOLD_OUT") and disp != "0"
                out.append({
                    "color": color, "size": norm_size(s.get("size")), "on": on,
                    "adj": money(s.get("adjust_price")), "img": img,
                    "barcode": str(s.get("option_barcode") or ""),
                })
        elif ("stock" in v) or ("option" in v) or ("sale_state" in v):  # 단일 옵션 구조(식품·가구 등)
            stock = money(v.get("stock"))
            state = str(v.get("sale_state") or "").upper()
            size = norm_size(v.get("option"))
            if not size and stock <= 0 and not state:
                continue  # 위치만 잡는 빈 옵션
            imgs = v.get("images") or []
            on = stock > 0 and state not in ("SOLDOUT", "OFF", "SOLD_OUT") and str(v.get("is_display", 1)) != "0"
            out.append({
                "color": "", "size": size, "on": on,
                "adj": money(v.get("adjust_price")),
                "img": (imgs[0] if imgs else "") or v.get("image_chip") or "",
                "barcode": str(v.get("option_barcode") or ""),
            })
    return out


def size_sort_key(name: str) -> Tuple[int, float, str]:
    raw = str(name or "").strip()
    n = re.sub(r"\s+", "", raw).upper()
    if n in SIZE_LETTER_ORDER:
        return (0, float(SIZE_LETTER_ORDER.index(n)), "")
    if n in SIZE_BED_ORDER:
        return (1, float(SIZE_BED_ORDER.index(n)), "")
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(MM|CM|IN|INCH|인치)?$", raw, re.I)
    if m:
        unit = (m.group(2) or "").upper()
        return (2, float(m.group(1)), unit)
    return (3, 0.0, n)


# ---------------------------------------------------------------------------
# 세일 카드 만들기
# ---------------------------------------------------------------------------
_SUFFIX_SPLIT = re.compile(r"\s*[·・∙ㆍ]\s*")


def split_name_suffix(name: str) -> Tuple[str, List[str]]:
    parts = [p.strip() for p in _SUFFIX_SPLIT.split(str(name or "").strip())]
    parts = [p for p in parts if p]
    if not parts:
        return str(name or "").strip(), []
    return parts[0], parts[1:]


def _norm_txt(s: str) -> str:
    return re.sub(r"\s+", "", str(s or "")).lower()


def suffix_is_variant(name: str, colors: List[str], sizes: List[str]) -> bool:
    """이름의 ' · ○○' 접미사가 컬러/사이즈(변형) 표기인지.

    접미사가 없으면 True(같은 이름끼리만 묶이므로 안전).
    '스몰 카드 · 기프트', '데코레이션 테이프 · 도트'처럼 디자인·종류명이면 False → 묶지 않는다.
    """
    base, suffix = split_name_suffix(name)
    if not suffix:
        return True
    colset = {_norm_txt(c) for c in colors if c}
    szset = {_norm_txt(s) for s in sizes if s}
    for p in suffix:
        k = _norm_txt(p)
        if not k:
            continue
        if k in colset or k in szset:
            return True
        if re.search(r"\d", k) and re.search(r"(mm|cm|인치|호)", k):
            return True
        for c in colset:
            if c and (c in k or k in c):
                return True
        for s in szset:
            if len(s) <= 2 and s == k:
                return True
    return False


KID_WORDS = ("키즈", "베이비", "아동", "KIDS", "BABY")


def is_kids_name(name: str) -> bool:
    up = str(name or "").upper()
    return any(w in up for w in ("키즈", "베이비", "KIDS", "BABY")) or "아동" in up


def present_cat(info: Dict[str, Any]) -> Tuple[str, str]:
    """(구분, 세부) — 예: (의류, 니트), (침구, 침구), (생활용품, 욕실용품)"""
    gid = int(info["gid"])
    leaf = info.get("leaf") or ""
    if gid in (5, 6, 8):
        return CAT_BY_GROUP[gid], leaf
    if gid == 23:  # 패브릭 → 침구 / 패브릭
        return ("침구" if leaf == "침구" else "패브릭"), leaf
    return CAT_BY_GROUP.get(gid, info.get("group") or "기타"), leaf


def build_cards(catalog: Dict[int, Dict[str, Any]]) -> List[Dict[str, Any]]:
    """카탈로그 → 세일 카드 목록 (모델·가격 단위로 묶음)"""
    tier_items: List[Dict[str, Any]] = []

    for pid, info in catalog.items():
        row = info["row"]
        name = re.sub(r"\s+", " ", str(row.get("product_name") or "").strip())
        if not name:
            continue
        if is_kids_name(name):
            continue
        retail = money(row.get("retail_price"))
        sell = money(row.get("sell_price")) or money(row.get("last_price"))
        if retail <= 0 or sell <= 0:
            continue
        var = row_variants(row)
        disc = [v for v in var if v["on"] and sell + v["adj"] < retail]
        if not disc:
            continue
        # 아동·베이비 사이즈만 남은 상품(성인 카테고리에 섞여 들어온 것)은 제외
        sizes_all = [v["size"] for v in disc if v["size"]]
        if sizes_all and all(re.match(r"^(KIDS|BABY)\b", s.upper()) for s in sizes_all):
            continue

        cat, sub = present_cat(info)
        gender = GENDER_BY_GROUP.get(int(info["gid"]), "")
        flags = [str(f.get("name") or "") for f in (row.get("flag_list") or []) if isinstance(f, dict) and f.get("name")]

        # 같은 상품 안에서 옵션 가격이 다르면(사이즈별 추가 할인 등) 가격 단위로 나눈다
        tiers: Dict[int, List[Dict[str, Any]]] = {}
        for v in disc:
            tiers.setdefault(sell + v["adj"], []).append(v)

        for price, opts in tiers.items():
            sizes = sorted({v["size"] for v in opts if v["size"]}, key=size_sort_key)
            colors = sorted({v["color"] for v in opts if v["color"]})
            img = ""
            barcode = ""
            for v in opts:
                if v.get("img") and not img:
                    img = v["img"]
                if v.get("barcode") and not barcode:
                    barcode = v["barcode"]
            if not img:
                for v in var:
                    if v.get("img"):
                        img = v["img"]
                        break
            if not img and barcode:
                img = f"https://product.mujikorea.co.kr/images/products/{barcode}/{barcode}_1260.jpg"
            tier_items.append({
                "pid": pid, "name": name, "cat": cat, "sub": sub, "gender": gender,
                "price": price, "old": retail, "sizes": sizes, "colors": colors,
                "img": img, "flags": flags,
                "n_tiers": len(tiers),
            })

    # 같은 모델 판정: 접미사가 컬러/사이즈 표기면 접미사를 뗀 기본명을 모델명으로
    families: Dict[Tuple[Any, ...], List[Dict[str, Any]]] = {}
    for it in tier_items:
        base, _ = split_name_suffix(it["name"])
        var_ok = suffix_is_variant(it["name"], it["colors"], it["sizes"])
        model = base if var_ok else it["name"]
        key = (model, it["cat"], it["sub"], it["gender"], it["old"])
        it["_model"] = model
        families.setdefault(key, []).append(it)

    cards: List[Dict[str, Any]] = []
    for key, items in families.items():
        model, cat, sub, gender, retail = key
        prices = sorted({it["price"] for it in items})
        if len(prices) == 1:
            # 한 가격으로 묶이는 모델 → 카드 1장 (여러 product_id 색상·사이즈를 합침)
            by_pid = sorted(items, key=lambda x: x["pid"])
            sizes = sorted({s for it in items for s in it["sizes"]}, key=size_sort_key)
            colors: List[str] = []
            for it in by_pid:
                for c in it["colors"]:
                    if c not in colors:
                        colors.append(c)
            pids = []
            for it in by_pid:
                if it["pid"] not in pids:
                    pids.append(it["pid"])
            img = next((it["img"] for it in by_pid if it["img"]), "")
            flags: List[str] = []
            for it in by_pid:
                for f in it["flags"]:
                    if f not in flags:
                        flags.append(f)
            single_pid = len(pids) == 1
            single_tier = all(it["n_tiers"] == 1 for it in items)
            if single_pid:
                cid = f"muji-{pids[0]}" if single_tier else f"muji-{pids[0]}@{prices[0]}"
            else:
                cid = "g-" + hashlib.sha1(f"{model}|{cat}|{sub}|{retail}".encode("utf-8")).hexdigest()[:10]
            cards.append({
                "id": cid, "pids": pids,
                "name": model if not single_pid else by_pid[0]["name"],
                "cat": cat, "sub": sub, "gender": gender,
                "price": prices[0], "old": retail,
                "sizes": sizes, "colors": colors, "img": img, "flags": flags,
                "url": PRODUCT_URL.format(pid=pids[0]),
            })
        else:
            # 같은 모델·정가에 가격대가 여럿(시즌·배치 차이 등) → product_id별로 따로
            per_pid: Dict[int, List[Dict[str, Any]]] = {}
            for it in items:
                per_pid.setdefault(it["pid"], []).append(it)
            for pid, tiers in per_pid.items():
                for it in tiers:
                    cid = f"muji-{pid}" if it["n_tiers"] == 1 else f"muji-{pid}@{it['price']}"
                    cards.append({
                        "id": cid, "pids": [pid], "name": it["name"],
                        "cat": cat, "sub": sub, "gender": gender,
                        "price": it["price"], "old": retail,
                        "sizes": it["sizes"], "colors": it["colors"], "img": it["img"],
                        "flags": it["flags"], "url": PRODUCT_URL.format(pid=pid),
                    })

    # 중복 id 방지(같은 pid가 두 카테고리에 들어온 경우 등)
    seen: Dict[str, int] = {}
    for c in cards:
        if c["id"] in seen:
            seen[c["id"]] += 1
            c["id"] = f"{c['id']}-{seen[c['id']]}"
        else:
            seen[c["id"]] = 1

    for c in cards:
        old = int(c["old"])
        price = int(c["price"])
        saving = old - price
        c["saving"] = saving
        c["discount"] = round(saving / old * 100.0, 1) if old > 0 else 0.0
        c["thumb"] = f"thumbs/{c['id']}.jpg"
    return cards


# ---------------------------------------------------------------------------
# 내려간(gone) 상품의 현재 상태 확인 — 이번 수집 카탈로그로
# ---------------------------------------------------------------------------
def check_gone_status(snap: Dict[str, Any], catalog: Dict[int, Dict[str, Any]]) -> Dict[str, Any]:
    prev_price = snap.get("price")
    prev_price = int(prev_price) if prev_price is not None else None
    out: Dict[str, Any] = {
        "reason": "unknown", "prev_price": prev_price, "current_price": None,
        "in_stock": None, "current_sizes": [],
    }
    pids = [int(p) for p in (snap.get("pids") or []) if str(p).isdigit()]
    if not pids:
        pid_s = str(snap.get("id") or "")
        m = re.search(r"muji-(\d+)", pid_s)
        if m:
            pids = [int(m.group(1))]
    found = [catalog[p] for p in pids if p in catalog]
    if not found:
        out["reason"] = "sold_out"
        out["in_stock"] = False
        return out

    prices: List[int] = []
    sizes: List[str] = []
    for info in found:
        row = info["row"]
        retail = money(row.get("retail_price"))
        sell = money(row.get("sell_price")) or money(row.get("last_price"))
        if retail <= 0 or sell <= 0:
            continue
        for v in row_variants(row):
            if not v["on"]:
                continue
            eff = sell + v["adj"]
            prices.append(eff if eff > 0 else sell)
            if v["size"] and v["size"] not in sizes:
                sizes.append(v["size"])
    if not prices:
        out["reason"] = "sold_out"
        out["in_stock"] = False
        return out

    cur = min(prices)
    out["current_price"] = cur
    out["in_stock"] = True
    out["current_sizes"] = sorted(sizes, key=size_sort_key)
    if prev_price is not None and cur > prev_price:
        out["reason"] = "sale_ended"
    else:
        out["reason"] = "size_out"
    return out


# ---------------------------------------------------------------------------
# 썸네일
# ---------------------------------------------------------------------------
def make_thumb_bytes(raw: bytes) -> Optional[bytes]:
    try:
        im = Image.open(io.BytesIO(raw)).convert("RGB")
        im.thumbnail((THUMB_SIZE, THUMB_SIZE), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=THUMB_QUALITY, optimize=True)
        return buf.getvalue()
    except Exception:  # noqa: BLE001
        return None


def ensure_thumbs(items: List[Dict[str, Any]], limiter: RateLimiter) -> None:
    THUMB_DIR.mkdir(parents=True, exist_ok=True)
    todo: List[Tuple[str, str]] = []
    for it in items:
        thumb = str(it.get("thumb") or "")
        name = Path(thumb).name if thumb else ""
        if not name or not it.get("img"):
            continue
        if (THUMB_DIR / name).exists():
            continue
        todo.append((name, it["img"]))
    if not todo:
        return

    def work(item: Tuple[str, str]) -> None:
        name, img = item
        raw = fetch_bytes(img, limiter)
        if not raw:
            return
        jpg = make_thumb_bytes(raw)
        if jpg:
            (THUMB_DIR / name).write_bytes(jpg)

    with ThreadPoolExecutor(max_workers=4) as ex:
        list(ex.map(work, todo))
    log(f"   thumbs saved: {len(todo)}")


def prune_thumbs(keep_thumbs: List[str]) -> None:
    keep = {Path(t).name for t in keep_thumbs if t}
    if not THUMB_DIR.exists():
        return
    for f in THUMB_DIR.glob("*.jpg"):
        if f.name not in keep:
            try:
                f.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------------------
# 스냅샷 / 특이사항
# ---------------------------------------------------------------------------
def snapshot_map(snap: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    if not snap:
        return {}
    prods = snap.get("products")
    if isinstance(prods, list):
        return {str(p.get("id")): p for p in prods if p.get("id")}
    if isinstance(prods, dict):
        return prods
    return {}


def prev_label(snap: Optional[Dict[str, Any]]) -> str:
    if not snap:
        return ""
    return snap.get("label") or snap.get("captured_at") or ""


def make_snapshot(products: List[Dict[str, Any]], now: datetime, final: bool = False) -> Dict[str, Any]:
    label = f"{now.month}/{now.day} {now:%H:%M} " + ("최종" if final else "기준")
    return {
        "captured_at": f"{now:%Y-%m-%d %H:%M} KST",
        "captured_at_iso": now.isoformat(timespec="seconds"),
        "label": label,
        "count": len(products),
        "products": {
            p["id"]: {
                "id": p["id"], "pids": p.get("pids") or [], "name": p["name"],
                "cat": p["cat"], "sub": p["sub"], "gender": p["gender"],
                "price": p["price"], "old": p["old"], "discount": p["discount"],
                "sizes": p.get("sizes") or [], "colors": p.get("colors") or [],
                "thumb": p.get("thumb") or "", "img": p.get("img") or "", "url": p["url"],
            }
            for p in products
        },
    }


def slim_special(p: Dict[str, Any], extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    out = {
        "id": p["id"], "pids": p.get("pids") or [], "name": p["name"],
        "cat": p["cat"], "sub": p["sub"], "gender": p["gender"],
        "price": p["price"], "old": p.get("old"), "discount": p.get("discount"),
        "saving": p.get("saving"),
        "sizes": p.get("sizes") or [], "colors": p.get("colors") or [],
        "thumb": p.get("thumb"), "img": p.get("img"), "url": p["url"],
        "sale_date": p.get("sale_date"),
    }
    if extra:
        out.update(extra)
    return out


# ---------------------------------------------------------------------------
# 메인
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# 특이사항 '추가됨' 시각 (specials_updated_at)
# ---------------------------------------------------------------------------
SPECIAL_ADDED_CATS = ("new", "drops", "ups", "rises", "coupons")


def specials_added_keys(specials: Optional[Dict[str, Any]]) -> set:
    """'추가' 성격의 특이사항(신규·인하·인상·쿠폰) 항목 식별 키 집합. 품절(gone)은 제외."""
    keys = set()
    if not isinstance(specials, dict):
        return keys
    for cat in SPECIAL_ADDED_CATS:
        items = specials.get(cat)
        if not isinstance(items, list):
            continue
        for it in items:
            if not isinstance(it, dict):
                continue
            ident = None
            for f in ("code", "id", "asin", "no", "goodsNo", "name"):
                if it.get(f) not in (None, ""):
                    ident = str(it.get(f))
                    break
            if ident is not None:
                keys.add(f"{cat}:{ident}")
    return keys


def specials_updated_at_for(
    specials: Dict[str, Any],
    old_data: Optional[Dict[str, Any]],
    prev_label_now: str,
    now: datetime,
) -> str:
    """특이사항 상단 '추가됨' 한 줄에 쓸 시각 (KST 'YYYY-MM-DD HH:MM KST').

    - 직전 data.json과 같은 전일 스냅샷 주기(prev_label 동일)에서 추가 특이사항 키가
      새로 생기지 않았으면 직전 specials_updated_at을 유지한다.
    - 새 항목(신규·추가 인하·인상·쿠폰)이 하나라도 새로 생기면 지금 수집 시각으로 갱신한다.
    - 추가 특이사항이 없으면 빈 문자열(화면에서 줄을 그리지 않음).
    """
    cur = specials_added_keys(specials)
    if not cur:
        return ""
    old = old_data if isinstance(old_data, dict) else {}
    same_cycle = str(old.get("prev_label") or "") == str(prev_label_now or "")
    old_keys = specials_added_keys(old.get("specials")) if same_cycle else set()
    prev_stamp = str(old.get("specials_updated_at") or "").strip() if same_cycle else ""
    stamp = now.astimezone(KST).strftime("%Y-%m-%d %H:%M KST")
    if cur - old_keys:
        return stamp
    return prev_stamp or stamp


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="무인양품(MUJI) 세일 PWA 데이터 수집")
    ap.add_argument("--finalize-day", action="store_true",
                    help="19:00 KST 최종 실행: prev_day_snapshot.json을 이번 수집본으로 갱신")
    args = ap.parse_args(argv)

    now = datetime.now(KST)
    today = now.strftime("%Y-%m-%d")
    now_str = now.strftime("%Y-%m-%d %H:%M")
    log(f"[muji-sale-pwa] collect start {now:%Y-%m-%d %H:%M:%S} KST (finalize={args.finalize_day})")

    # 1) 이전 data.json (first_seen / last_drop_at 보존용) · 전일 최종 스냅샷
    prev_data: Dict[str, Any] = {}
    old_data: Optional[Dict[str, Any]] = None
    data_path = OUT_DIR / "data.json"
    if data_path.exists():
        try:
            old_data = json.loads(data_path.read_text(encoding="utf-8"))
            prev_data = {str(p.get("id")): p for p in (old_data.get("products") or [])
                         if p.get("id")}
        except Exception as e:  # noqa: BLE001
            log(f"data.json 읽기 실패: {e}", file=sys.stderr)

    snap_path = OUT_DIR / "prev_day_snapshot.json"
    prev_snap = None
    if snap_path.exists():
        try:
            prev_snap = json.loads(snap_path.read_text(encoding="utf-8"))
        except Exception as e:  # noqa: BLE001
            log(f"prev_day_snapshot.json 읽기 실패: {e}", file=sys.stderr)
    prev_map = snapshot_map(prev_snap)
    p_label = prev_label(prev_snap)

    # 2) 카탈로그 전수 수집
    limiter = RateLimiter(0.2)
    log("1) 무인양품 카탈로그 수집 (성인 의류·잡화·생활·침구·식품·뷰티, 키즈/베이비 제외)")
    catalog, leaves = fetch_catalog(limiter)

    # 3) 세일 카드
    log("2) 실재고 할인 카드 구성")
    cards = build_cards(catalog)
    log(f"   세일 카드 {len(cards)}장 (원본 상품 {len(catalog)}개 중)")

    # 4) first_seen / last_drop_at / sale_date
    for c in cards:
        prev = prev_data.get(c["id"])
        if prev:
            first_seen = str(prev.get("first_seen") or prev.get("sale_date") or today)[:10]
            last_drop = str(prev.get("last_drop_at") or first_seen)
            try:
                prev_price = int(prev.get("price"))
            except Exception:  # noqa: BLE001
                prev_price = None
            if prev_price is not None and int(c["price"]) < prev_price:
                last_drop = now_str
        else:
            first_seen = today
            last_drop = now_str
        c["first_seen"] = first_seen
        c["last_drop_at"] = last_drop
        c["sale_date"] = max(last_drop, first_seen + " 00:00")

    # 5) 정리 정렬 (할인율 높은순 → 가격 낮은순 → id)
    cards.sort(key=lambda p: (-(p.get("discount") or 0), p["price"], p["id"]))

    # 6) 특이사항 (전일 최종 스냅샷 대비)
    cur_ids = {c["id"] for c in cards}
    sp_new: List[Dict[str, Any]] = []
    sp_drops: List[Dict[str, Any]] = []
    sp_gone: List[Dict[str, Any]] = []
    if prev_snap is not None:
        for c in cards:
            prev = prev_map.get(c["id"])
            if not prev:
                sp_new.append(slim_special(c))
            else:
                try:
                    prev_price = int(prev.get("price"))
                except Exception:  # noqa: BLE001
                    prev_price = None
                if prev_price is not None and c["price"] < prev_price:
                    sp_drops.append(slim_special(c, {
                        "old_price": prev_price,
                        "old_discount": prev.get("discount"),
                    }))
        for cid, g in prev_map.items():
            if cid in cur_ids:
                continue
            item = {
                "id": cid, "pids": g.get("pids") or [], "name": g.get("name") or "",
                "cat": g.get("cat") or "", "sub": g.get("sub") or "", "gender": g.get("gender") or "",
                "price": g.get("price"), "old": g.get("old"), "discount": g.get("discount"),
                "sizes": g.get("sizes") or [], "colors": g.get("colors") or [],
                "thumb": g.get("thumb") or f"thumbs/{cid}.jpg", "img": g.get("img") or "",
                "url": g.get("url") or "",
            }
            item.update(check_gone_status(g, catalog))
            sp_gone.append(item)
        rc: Dict[str, int] = {}
        for g in sp_gone:
            rc[g.get("reason") or "unknown"] = rc.get(g.get("reason") or "unknown", 0) + 1
        log(f"   특이사항: 신규 {len(sp_new)} · 추가 인하 {len(sp_drops)} · 내려감 {len(sp_gone)} {rc}")
        sp_new.sort(key=lambda x: (-(x.get("discount") or 0), x.get("price") or 0))
        sp_drops.sort(key=lambda x: (-(x.get("discount") or 0), x.get("price") or 0))
        sp_gone.sort(key=lambda x: (x.get("name") or ""))

    # 7) 썸네일
    log("3) 썸네일 확인")
    ensure_thumbs(cards + sp_gone, limiter)
    for c in cards:
        if not (THUMB_DIR / Path(c["thumb"]).name).exists():
            c["thumb"] = ""
    for g in sp_gone:
        if not Path(str(g.get("thumb") or "")).name or not (THUMB_DIR / Path(g["thumb"]).name).exists():
            g["thumb"] = ""

    # 8) data.json 저장
    by_cat: Dict[str, int] = {}
    for c in cards:
        by_cat[c["cat"]] = by_cat.get(c["cat"], 0) + 1
    counts = {
        "total": len(cards),
        "men": sum(1 for c in cards if c["gender"] == "MEN"),
        "unisex": sum(1 for c in cards if c["gender"] == "UNISEX"),
        "women": sum(1 for c in cards if c["gender"] == "WOMEN"),
        "by_cat": {k: by_cat[k] for k in sorted(by_cat, key=lambda x: CAT_ORDER.index(x) if x in CAT_ORDER else 99)},
    }
    payload = {
        "generated_at": f"{now:%Y-%m-%d %H:%M} KST",
        "generated_at_iso": now.isoformat(timespec="seconds"),
        "prev_label": p_label,
        "count": len(cards),
        "counts": counts,
        "specials_updated_at": specials_updated_at_for(
            {"new": sp_new, "drops": sp_drops, "gone": sp_gone}, old_data, p_label, now),
        "products": cards,
        "specials": {"new": sp_new, "drops": sp_drops, "gone": sp_gone},
    }
    data_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"data.json 저장: {counts}")

    # 9) 전일 최종 스냅샷
    if args.finalize_day or prev_snap is None:
        snap = make_snapshot(cards, now, final=args.finalize_day)
        snap_path.write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
        log(f"prev_day_snapshot.json 갱신: {snap['captured_at']} ({snap['count']}개)")
    else:
        log(f"prev_day_snapshot.json 유지: {p_label} (최종 실행 --finalize-day에서 갱신)")

    # 10) 썸네일 정리
    keep = [c["thumb"] for c in cards if c.get("thumb")] + [g["thumb"] for g in sp_gone if g.get("thumb")]
    prune_thumbs(keep)

    log(f"[muji-sale-pwa] done — {len(cards)}개")
    return 0


if __name__ == "__main__":
    sys.exit(main())
