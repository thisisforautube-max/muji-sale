# 🛍️ 무인양품 세일 PWA

무인양품(MUJI) 한국 공식 온라인스토어(`mujikorea.co.kr`)의 **세일(가격인하·일부 컬러 할인) 상품 중 재고가 실제로 있는 것**을 매일 **10:00 · 19:00(한국시간)** 자동으로 모아서, 안드로이드 폰 홈 화면에 앱처럼 설치해 보는 웹앱(PWA)입니다.

- 수집 범위(성인·생활 전체, **키즈·베이비 제외** — 베이비는 `디그샷 베이비` 앱에 있음)
  - 의복: 남성 · 여성 · 패션잡화
  - 생활: 주방용품 · 여행용품 · 패브릭(침구·리빙 패브릭) · 수납/정리 · 가구 · 생활용품 · 가전/디지털 · 문구 · 반려동물
  - 식품: 간편조리 · 스낵 / 뷰티: 스킨케어 · 바디&헤어 · 구강케어 · 뷰티소품 · 프래그런스
- 실재고 할인만: 옵션(컬러·사이즈) 단위로 재고가 있고 **판매가(+옵션 조정가) < 정가**인 것. 품절 옵션은 사이즈 칩에서도 뺍니다.
- MUJI 특유의 '컬러·사이즈별 product_id' 상품(침구·슬리퍼·스니커 등)은 같은 모델·같은 가격이면 **카드 한 장으로 묶어** 사이즈 칩·색상으로 보여 줍니다. (디자인명이 다른 상품은 묶지 않음)
- **후기·별점은 카드에 넣지 않습니다.**

## 화면

- 상단 고정 헤더: 제목(누르면 **필터·정렬 초기화 + 맨 위로**), 최종 갱신 시각, 새로고침
- 필터: **성별**(전체·남성·공용·여성) · **카테고리**(전체·의류·잡화·침구·패브릭·주방용품·생활용품·수납/정리·가구·문구·가전/디지털·반려동물·여행용품·식품·뷰티, 실제 수집분만) · **할인율**(전체·20%↑·30%↑·40%↑·50%↑) · **검색**(상품명·카테고리·색상)
- 정렬 드롭박스: **`최근 할인순`(기본)** · `할인 시작 오래된순` · `할인율 높은순` · `할인율 낮은순` · `가격 낮은순` · `가격 높은순`
  - 최근 할인순 = `sale_date`(아래 설명) 최신순, 동률은 할인율 높은순 → 가격 낮은순
- 맨 위 **`📌 *특이사항`**: 전일 최종 스냅샷(`prev_day_snapshot.json`) 대비 **신규 할인 / 추가 인하 / 품절(내려감)**
  - 변동이 없어도 `📌 *특이사항 · 변동 없음` 한 줄은 항상 표시
  - 품절(내려감)은 기본 접힘 토글 `📦 품절 (내려감) · N건` 뒤에 사유별로 표시 — `sale_ended`(이전가격 → 현재가격 · 할인 종료) · `size_out`(재고 있음, 다른 사이즈·컬러) · `sold_out`(품절) · `unknown`
- 카드: 사진 · `성별 · 카테고리 · 세부` · 상품명 · `YY.MM.DD부터 할인` · 판매가 · ~~정가~~ · 할인율 · `-절약액` · 재고 있는 사이즈 칩 · 색상
- 사진 위에 할인 배지를 겹치지 않습니다. 할인율은 가격 줄에 표기.
- 다크 모드 대응(`<meta name="color-scheme" content="light dark">`), 삼성 인터넷 정사각형 칩 버그를 피하는 직사각형 사이즈 칩.

## 할인 시작일 (`sale_date`)

MUJI API에는 할인 시작일이 없습니다. 그래서 수집기가 상품(카드)마다

- `first_seen`: 이 상품이 세일 목록에 처음 들어온 날 (YYYY-MM-DD)
- `last_drop_at`: 판매가가 마지막으로 내려간 시각 (YYYY-MM-DD HH:MM)
- `sale_date = max(last_drop_at, first_seen)`

을 `data.json`에 보존합니다(이전 `data.json`이 있으면 이어받음). 세일 목록에서 빠졌다가 다시 들어오면 새로 시작한 것으로 봅니다. 과거 이력이 없는 첫 수집은 모두 수집일이 기준입니다.

## 파일

- `scrape.py` — 수집기 (mujikorea.co.kr BFF API `products/search/list` → `data.json`, `prev_day_snapshot.json`, `thumbs/`)
- `index.html` · `manifest.json` · `sw.js`(캐시 `muji-sale-pwa-v1`) · `icon-192.png` · `icon-512.png` · `apple-touch-icon.png`
- `.github/workflows/update.yml` — 하루 2회(10:00 · 19:00 KST) 수집 → 커밋 → Pages 배포 (19:00은 `--finalize-day`)
- `.github/workflows/deploy-ui.yml` — 화면 파일(`index.html`·`manifest.json`·`sw.js`·아이콘)만 바뀌면 ~20초 빠른 배포
- `data.json` — 현재 세일 카드 + 특이사항 / `prev_day_snapshot.json` — 전일 최종 스냅샷 / `thumbs/` — 160px JPEG 썸네일

## 실행

```bash
pip install -r requirements.txt
python3 scrape.py                 # data.json만 갱신
python3 scrape.py --finalize-day  # data.json + prev_day_snapshot.json 갱신
```

## 배포 (GitHub Pages)

주소: https://thisisforautube-max.github.io/muji-sale/ (저장소 `thisisforautube-max/muji-sale`)

1. GitHub에서 빈 Public 저장소 `muji-sale` 만들기
2. 웹 편집기로 `.github/workflows/update.yml` · `.github/workflows/deploy-ui.yml` 추가 (파일 이름 칸에 `.github/workflows/update.yml` 전체를 입력)
3. Settings → Pages → Source: **GitHub Actions**
4. Actions 탭 → `🛍️ 무인양품 세일 자동 갱신` → Run workflow (또는 다음 정기 실행까지 대기)

> Pickle GitHub App에는 저장소 생성·`workflows`·Pages API 권한이 없어 1~3은 사용자가 GitHub 웹에서 해야 합니다.
