# travel-data-collector v28

Performance fix over v27:
- matcher normalization functions are memoized
- `--matched-place-enrich` and `--quality-report` skip duplicate full diagnostic ranking passes
- existing v27 caches remain compatible

# travel-data-collector v27

## v27 변경점

v23의 **Naver Hotels DETAIL 기반 주소 수집** 구조를 유지하면서, 요청/페이지 사이의 고정 대기를 `MIN/MAX` 범위 랜덤 대기로 변경했습니다.

이 랜덤 대기는 사이트 보안검사를 우회하기 위한 기능이 아니라, 수집기의 요청 간격을 고정 패턴으로 두지 않고 부하를 분산하며 개발 환경에서 안정적으로 운용하기 위한 설정입니다. 보안검사 화면이 감지되면 기존처럼 즉시 중단하고 이미 성공한 캐시는 보존합니다.

`HEADLESS` 기본값은 현재 개발 단계에 맞춰 **false**입니다.

```env
HEADLESS=false
```

즉 Playwright Chromium 창이 화면에 보입니다. 나중에 GUI 없는 Docker/서버 환경에서 실행할 때만 `HEADLESS=true`로 바꾸면 됩니다.

## 현재 주소 수집 구조

```text
Naver Hotels 검색 cache
  -> provider_id / 이름 / 평점 / 좌표
  -> Naver Hotels DETAIL
  -> 주소 수집
  -> hotel-detail-address-cache.json
  -> accommodation_business와 로컬 매칭

Naver Place
  -> 방문자 리뷰 / 블로그 리뷰 / 리뷰 키워드 등
  -> full enrichment가 필요할 때만 선택적으로 사용
```

`--address-only`에서는 `m.place.naver.com`을 열지 않습니다.

## 랜덤 딜레이 설정

고정값 대신 다음 범위에서 실행할 때마다 랜덤 milliseconds를 선택합니다.

```env
SCROLL_PAUSE_MIN_MS=900
SCROLL_PAUSE_MAX_MS=1800

HOTEL_DETAIL_WAIT_MIN_MS=1000
HOTEL_DETAIL_WAIT_MAX_MS=2200
HOTEL_DETAIL_DELAY_MIN_MS=1800
HOTEL_DETAIL_DELAY_MAX_MS=4000

PLACE_WAIT_MIN_MS=1200
PLACE_WAIT_MAX_MS=2500
PLACE_DELAY_MIN_MS=1800
PLACE_DELAY_MAX_MS=4000

ADDRESS_BATCH_PAUSE_MIN_MS=4000
ADDRESS_BATCH_PAUSE_MAX_MS=7000
```

예를 들어:

```env
HOTEL_DETAIL_DELAY_MIN_MS=1800
HOTEL_DETAIL_DELAY_MAX_MS=4000
```

이면 상세 숙소 A를 처리한 후 숙소 B로 넘어가기 전에 매번 `1800~4000ms` 중 하나를 새로 선택합니다.

### v23 `.env` 호환

기존 `.env`에 아래처럼 고정값만 있어도 v25가 실행됩니다.

```env
SCROLL_PAUSE_MS=1200
PLACE_WAIT_MS=1500
PLACE_DELAY_MS=2000
```

v25는 이런 legacy 고정값을 발견하면 내부적으로 작은 범위로 변환합니다. 다만 새 프로젝트에서는 `*_MIN_MS`, `*_MAX_MS` 형식을 사용하는 것을 권장합니다.

## 랜덤화하지 않은 짧은 wait

페이지 클릭 직후 DOM 렌더를 기다리는 250ms/500ms 같은 짧은 UI 안정화 wait는 고정으로 유지합니다. 이 값들은 요청 사이의 throttling이 아니라 Playwright 동작 안정화를 위한 대기이므로 랜덤화하지 않았습니다.

## 기존 debug 폴더 재사용

기존 버전의 debug 폴더를 복사하면 다음 캐시를 재사용할 수 있습니다.

```text
debug/naver-hotels-cache.json
debug/naver-structured-items-union.json
debug/place-address-cache.json
debug/hotel-detail-address-cache.json
```

## 설치

```powershell
cd C:\data-collector\travel-data-collector-v25-full

Copy-Item `
  C:\data-collector\travel-data-collector-v23-full\.env `
  .\.env

if (Test-Path C:\data-collector\travel-data-collector-v23-full\debug) {
    Copy-Item `
      C:\data-collector\travel-data-collector-v23-full\debug `
      .\debug `
      -Recurse `
      -Force
}

& C:\data-collector\travel-data-collector-v23-full\.venv\Scripts\Activate.ps1
python -m pip install -e .
```

`.env`에서 기존 고정 딜레이를 새 MIN/MAX 값으로 바꾸는 것을 권장합니다.

```env
HEADLESS=false
NAV_TIMEOUT_MS=30000

SCROLL_PAUSE_MIN_MS=900
SCROLL_PAUSE_MAX_MS=1800

HOTEL_DETAIL_TIMEOUT_MS=45000
HOTEL_DETAIL_WAIT_MIN_MS=1000
HOTEL_DETAIL_WAIT_MAX_MS=2200
HOTEL_DETAIL_DELAY_MIN_MS=1800
HOTEL_DETAIL_DELAY_MAX_MS=4000

PLACE_TIMEOUT_MS=30000
PLACE_WAIT_MIN_MS=1200
PLACE_WAIT_MAX_MS=2500
PLACE_DELAY_MIN_MS=1800
PLACE_DELAY_MAX_MS=4000
```

## 주소 수집 테스트

먼저 3개만 확인합니다.

```powershell
travel-collector `
  --adults 1 `
  --address-only `
  --address-limit 3 `
  --dry-run
```

이 실행에서는:

- Naver Hotels 검색: 기존 cache 사용 시 네트워크 요청 없음
- Naver Hotels DETAIL: 최대 3개 접근
- 상세 페이지 사이: 랜덤 delay
- Naver Place HOME/리뷰: 접근하지 않음
- DB write: 하지 않음

## 캐시

Hotels 상세에서 얻은 주소:

```text
debug/hotel-detail-address-cache.json
```

기존 Place 주소도 계속 재사용합니다.

```text
debug/place-address-cache.json
```

## 보안검사

보안검사/CAPTCHA 화면이 감지되면 자동으로 우회하지 않습니다.

```text
challenge 감지
-> 현재 상세 수집 중단
-> 그 전에 성공한 주소 cache 보존
```


## v25 matcher change
- Exact normalized address is the primary identity evidence.
- If several public-data rows share that exact address, the row with the strongest name similarity is selected as the representative when name similarity is at least 75.
- Ties prefer `TOURIST_LODGING`, then use the smaller DB id for deterministic output.
- Unrelated businesses sharing one building remain unmatched.


## v26 - DB 적재 전 품질 리포트

이미 수집된 Hotels/주소 캐시만 사용해 공공 `accommodation_business`와 다시 매칭하고, 네트워크 요청 없이 매칭 결과의 상세 필드 충족률을 확인할 수 있습니다.

```powershell
travel-collector `
  --quality-report
```

이 모드는 Naver Hotels/Place 네트워크 요청과 DB write를 모두 하지 않습니다. 결과는 `DEBUG_DIR` 아래에 저장됩니다.

```text
debug/matched-quality-summary.json
debug/matched-accommodations.json
debug/matched-accommodations.csv
```

콘솔에는 rating, star_count, address, price, image, check-in/out, description, review counts 등 각 필드의 `present / missing` 비율이 출력됩니다. CSV는 Excel에서 한글이 바로 열리도록 UTF-8 BOM으로 저장합니다.


## v27 - 매칭된 숙소 상세정보 전수 보강

현재 공공데이터와 안전하게 매칭된 숙소만 대상으로 Naver Hotels DETAIL을 다시 방문해 주소뿐 아니라 상세 필드를 보강합니다.

```powershell
travel-collector `
  --matched-detail-enrich `
  --detail-limit 0
```

`--detail-limit 0`은 아직 full-detail 캐시가 없는 매칭 숙소 전체를 의미합니다. 기존 검색 목록/주소 캐시는 재사용하고 Naver Hotels 검색 페이지는 다시 수집하지 않습니다. DB write도 하지 않습니다.

Hotels DETAIL에서 가능한 경우 다음 값을 채웁니다.

```text
address
rating / rating_scale
star_count
price / price_avg
representative_image_url
check_in_time / check_out_time
description
phone_number
facilities
homepage_url
parking_info
room_types
nearby_accessibility
notices
review_count / visitor_review_count / blog_review_count (DETAIL payload에 실제 노출될 때만)
```

수집 결과는 기존 `debug/hotel-detail-address-cache.json`에 full-detail 데이터를 추가 저장하며, 실행 종료 후 품질 리포트 CSV/JSON도 자동 갱신합니다.

### Place 리뷰/상세만 매칭 숙소 대상으로 보강

Hotels DETAIL에서 나오지 않는 방문자 리뷰, 블로그 리뷰, 리뷰 키워드 등은 선택적으로 Naver Place에서 보강합니다.

```powershell
travel-collector `
  --matched-place-enrich `
  --place-limit 20
```

Place 보안검사/CAPTCHA가 감지되면 즉시 중단하며 우회하지 않습니다. 성공한 debug JSON은 다음 실행에서 재사용됩니다.

### 권장 순서

```powershell
# 1) 매칭된 숙소의 Hotels 상세정보 전체 보강
travel-collector `
  --matched-detail-enrich `
  --detail-limit 0

# 2) 확보율 확인
travel-collector `
  --quality-report

# 3) 그래도 0%/부족한 Place 전용 필드만 소량 보강
travel-collector `
  --matched-place-enrich `
  --place-limit 20

# 4) 다시 품질 확인
travel-collector `
  --quality-report
```

모든 필드는 원본 페이지/구조화 payload에 실제 값이 있을 때만 저장합니다. 원본에서 제공하지 않는 필드를 임의 추정해 100%로 만들지는 않습니다.


## Naver Hotels review_count 보강 (v28.1)

Naver Place를 사용하지 않고, 매칭된 숙소 중 `review_count`가 비어 있는 항목만 Naver Hotels DETAIL에서 보강합니다.
기존 `debug/hotel-detail-full/*.json` snapshot을 먼저 재분석하고, 그래도 비어 있는 항목만 네트워크로 다시 조회합니다.

```powershell
# 먼저 5개만 검증
travel-collector `
  --review-count-enrich `
  --review-limit 5

# 전체 missing review_count 처리
travel-collector `
  --review-count-enrich `
  --review-limit 0

# 결과만 다시 확인
travel-collector --quality-report
```

출력/진단 파일:
- `debug/hotel-review-count-summary.json`
- `debug/hotel-detail-review/{provider_id}.json`
- 기존 `debug/hotel-detail-address-cache.json`의 `detail.review_count`

`review_count`는 Naver Hotels 값만 사용합니다. `visitor_review_count` / `blog_review_count`를 대체값으로 넣지 않으며, Naver Hotels가 값을 제공하지 않으면 `null`을 유지합니다.

## Save the confirmed 392 matched hotels to MariaDB

This mode does **not** rerun matching and does **not** call Naver Hotels or Naver Place.
It imports the already confirmed snapshot at `debug/matched-accommodations.json`.

```powershell
travel-collector --save-matched
```

Safety checks before write:
- provider must be `NAVER_HOTEL`
- `provider_id` must be unique
- representative `accommodation_id` must be unique
- all referenced `accommodation_business.id` values must still exist
- row count must be exactly 392 by default

To import a different snapshot intentionally:

```powershell
travel-collector `
  --save-matched `
  --matched-json .\debug\matched-accommodations.json `
  --expected-matched-count 0
```

The table DDL is also available at:

```text
sql/create_accommodation_enrichment.sql
```
