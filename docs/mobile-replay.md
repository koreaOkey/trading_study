# 공부방 모바일 (휴대폰·아이패드 매매 연습) — 개발 명세

작성: 맥북 Claude, 2026-12-08. 사용자 확정 사항과 맥북에서 실측한 사실을 모았다.
`docs/mobile-ref/plan_page.html`은 사용자에게 보여 준 기획 페이지(4판)이고, 끌기 주문 데모 코드가 들어 있다(맨 아래 두 번째 `<script>`).
이 명세를 `docs/mobile-replay.md`로 옮겨 커밋하고 작업 내내 갱신한다.

## 0. 목표

맥북 Chrome 확장 + TradingView 리플레이에서만 되던 **매매 연습**(단타·스윙)을 휴대폰·아이패드 브라우저에서 하게 한다.
TradingView를 쓰지 않는다. **spark가 과거 봉을 들고, 판마다 커서(지금 시각)까지의 봉만 내려보내는 "서버 리플레이"** 와 모바일 웹앱으로 만든다.
미래 봉은 서버 밖으로 나가지 않는다(사용자 요구: "리플레이로 돌아간 그 시점의 차트만 로딩된 게 보이면").
맥북 확장·TradingView 방식은 그대로 둔다. 기존 API는 **추가만** 하고 바꾸지 않는다. 기존 테스트는 계속 통과해야 한다.

## 1. 사용자 결정 (12/8)

1. 종목 출제 = **테마별 대장주**, 시점 = **무작위**. (자세히 §4)
2. 지표는 **기본으로 켜지는 선만** 보여 준다. 길이 추가 칩 없음. (자세히 §6)
3. 주식·코인 모두 EMA·SMA를 켠다.
4. 차트에서 주문선을 끌어 매매(OKX 웹 방식). 매수 뒤 빨리 감기 → 계획한 매도·손절은 저절로 체결, 체결되면 빨리 감기 멈춤. (§5)
5. 코인 BTC·ETH·SOL 추가.
6. 나머지는 기획 페이지 추천값으로 진행:
   - 첫 범위 = 매매 연습만(판단 저널은 나중).
   - 종목·날짜 가림 = 옵션, 기본 끔. 코인은 가격 가림(D0 시가 = 100) 기본 켬.
   - 폰 판·맥북 판은 같은 누적 통계에 넣고 `feed`(server / tradingview)·`price_source`로 나눠 볼 수 있게.
   - 접속 = Tailscale 전용(Funnel 금지). 토큰 로그인.
   - 현재가 위 돌파 매수선(트리거 주문)은 2차.
   - 미장 1분봉 백필 4년 시도(§3.2, 승인 필요).

## 2. 서버 리플레이

- 판(session)에 `feed: "server"`, 커서(공개 끝 시각, 초)를 둔다. 커서는 판단 봉 단위로만 움직인다.
- `GET …/chart?res=<1|5|15|60|240|D|W>`: 커서까지의 봉 + 지표 계산용 앞쪽 봉(§6.3). 진행 중인 큰 봉은 커서까지의 1분봉으로만 만든 **미완성 봉**.
- `POST …/step {n | until}`: 서버가 커서를 옮기며 체결 엔진을 돌리고, 새로 공개된 봉·체결·포지션을 돌려준다.
  - `until`: `fill`(내 주문 체결) · `near_line`(가격이 내 주문선 0.3 ATR 안) · `session_end`(장 끝) · `next_open`(다음 장 시작) · 코인은 `+1h`·`+4h`·`day_end`.
  - 조건이 될 때까지 서버가 한 번에 진행하고 멈춘 자리까지만 보낸다. 클라이언트의 빨리 감기 기본 = `until: fill`.
- 채점 봉(1분봉 D0~끝, 다음 날 일봉 등)은 판을 끝낼 때까지 보내지 않는다. 끝내면 복기용으로 평가 기간 끝까지 공개한다.
- 서버가 시각을 쥐므로 무결성 검사(`advanced_before_lock` 등)는 이 feed에서 필요 없다. 표시 봉과 상관없이 주문 가능(지금 확장의 "판단 봉일 때만" 제약 없음).
- 체결 엔진 `practice_engine.py`·채점 `practice_scoring.py`·`practice_swing_scoring.py`·저장 `practice_store.py`는 그대로 쓰고, 봉을 확장 대신 서버가 넣는다.

### 2.1 주문 의도 추가

| 동작 (폰) | 의도 |
|---|---|
| 매수선을 현재가 아래에서 옮김 / 매도선을 현재가 위에서 옮김 | `move_order` (새로) |
| 차트를 길게 눌러 새 매수선·매도선 | `place_limit` (새로, 비중 25·50·100%) |
| 매수선을 현재가 위로 끌어 놓음 / 매도선을 현재가 아래로 끌어 놓음 | 기존 `buy` / `sell` (지금 봉 종가) |
| 손절선 끌기 | 기존 `move_stop` (현재가 너머로는 못 감) |
| 선 라벨 × | 기존 `cancel` |

- 롱 계획에서 매도는 보유를 넘지 않는다(엔진 기존 규칙). 숏은 위아래 반대.
- 계획 준수 판정에 `move_order`·`place_limit` 수를 더한다(이탈로 셈). 손절 좁힘은 지금처럼 이탈 아님.
- 채점표는 "계획대로 뒀다면 R"과 "실제 R"을 나란히 보여 준다(기존).

## 3. 봉 데이터

### 3.1 국장·미장: 토스 1분봉 캐시 (trading-ta-knowledge 소유, 읽기만)
- 경로 `~/trading-ta-knowledge/out/toss_1m_cache/{kr,us}/<sym>.csv.gz` (경로는 설정값으로). 열: `timestamp,open,high,low,close,volume`.
- **타임스탬프는 봉 끝 시각**이다(09:01 = 09:00~09:01 봉). **1분 당겨서** 쓴다. 실측: 당기면 삼성전자·SK하이닉스 4시간봉이 TradingView와 2022-08~2025-03 네 값 95% 완전 일치, 0.3% 안 99.5%.
- 08:01~20:00 사이 거래량 0 빈 봉이 채워져 있다 → 정규장만 쓴다(기존 창 로직).
- 넥스트레이드 개장(2025-03-04) 뒤는 완전 일치 73~79%로 떨어진다(토스가 KRX+NXT 통합 시세로 추정). 셀트리온(068270)은 수정주가 기준이 달라 안 맞는다. 판 기록에 `price_source: toss_1m`.
- 범위(12/8): 국장 460종목 2022-11-30~, 미장 244종목 대부분 2025-12~.

### 3.2 미장 백필 (승인 필요)
- `tools/toss_minute_cache.py backfill --market us --years 4` 를 시도한다. 지금 돌고 있는 미장 1년 백필(us1, 12/8 06시 233/394)이 끝난 뒤.
- 토스 한도를 차트 에이전트·평일 갱신 cron(18:30 국장, 08:30 미장)과 나눠 쓴다. 약 1주 걸린다(초당 3쪽 기준 추정).
- **시작 전에 "승인 필요"로 보고하고 멈춘다.**

### 3.3 코인: 바이낸스 USDT 현물 1분봉
- trading-ta-knowledge 코인 피드와 같은 원천(바이낸스 → OKX 현물, `tools/crypto_feed.py`). 과거분은 `https://data.binance.vision/data/spot/monthly/klines/<SYM>/1m/<SYM>-1m-YYYY-MM.zip` 월별 파일(spark에서 받아짐 확인). BTC·ETH 2017-08~, SOL 2020-08~.
- 저장 위치는 공부방 데이터 폴더 아래 새로(예: `~/.cache/tradingview-fractal-replay-journal/crypto_1m/`). 최근분은 API로 채움.
- 하루 = UTC 00:00~24:00 (KST 09:00~). 장·갭 없음. 평가 기간 3일 = 72시간.

### 3.4 일봉
- Yahoo 캐시 `~/.cache/tradingview-fractal-replay-journal/practice_daily_long.parquet`(915종목, 2003-06~). 스윙·주봉·대장주 계산에 쓴다.

## 4. 출제: 테마별 대장주 · 무작위 시점

- 테마 정의: `~/trading-ta-knowledge/config/themes.yaml`(44테마, kr·us 구성). 주의: 파일 머리말대로 구성은 2026-09-24 시총 기준이라 과거 구간에는 look-ahead가 있다. 문제에 `leader_basis`로 남긴다.
- 대장주 규칙은 `tools/theme_tactical.py`와 같게: **60일 테마 베타(자기를 뺀 테마지수 대비) 순위와 60일 거래대금 순위의 평균(`leader_score`)**.
- `theme_tactical.json`에는 오늘 값만 있다 → 과거 날짜에 오늘 대장주를 쓰면 결과를 아는 종목을 푸는 셈(생존 편향). **그날(D0 전날까지의 60일) 기준으로 다시 계산**한다.
- 출제 순서(기본 "무작위"): 시장 → 무작위 거래일(그 시장 1분봉이 있는 날, 스윙은 일봉) → 무작위 테마 → 그날 기준 그 테마 대장주 1위. 1분봉이 없으면 2위·3위로, 그래도 없으면 다른 테마.
- 선택지로 기존 방식도 남긴다: 단타 "큰 움직임 날만"(2.5×ATR20, 코인은 2.0), 스윙 "셋업 날만"(돌파·눌림목·RSI(2)). 기본은 무작위.
- 같은 종목 재출제 간격 규칙(스윙 60거래일)은 유지. 코인은 BTC·ETH·SOL 중 무작위.
- 문제에 테마 이름·대장주 순위를 기록해 통계를 테마별로도 볼 수 있게.

## 5. 모바일 웹앱

- 차트: **TradingView Lightweight Charts 5.x**(아래 칸이 5부터). 정확한 버전 고정. TradingView 표기(로고) 유지(라이선스).
- 화면: 새 판(시장·스타일·출제 방식) → 계획 잠금 → 매매 → 채점·복기. 아이패드는 차트 + 오른쪽 패널, 폰은 차트 위 + 아래 시트. 판 상태는 서버에 있어 앱을 닫았다 열어도 이어진다. 홈 화면에 추가해 쓰게.
- **끌기 주문 층**: `plan_page.html`의 데모 코드를 바탕으로. 매수선 빨강·매도선 파랑·손절 노랑(국장 관례), 라벨은 오른쪽(왼쪽 아래는 TradingView 로고와 겹침), 주문선은 `autoscaleInfoProvider`로 가격 축 범위에 포함(끄는 중인 선은 원래 가격으로 계산), 선을 잡으면 차트 스크롤 끔·빨리 감기 멈춤, 끄는 동안 말풍선(가격, 현재가와 거리, "놓으면 지금 매수 739"), 호가 단위 맞춤(국장 2023 개편 호가표, 미장 0.01, 코인 거래소 틱).
- 매수·매도 버튼도 남긴다.
- 빨리 감기: 속도 선택 + `until: fill` 기본, "선 가까이 오면 멈춤"·"새 장이면 멈춤" 토글.
- 가림 옵션: 종목·날짜 가림(기본 끔), 코인 가격 가림(기본 켬, D0 시가 = 100).

## 6. 지표 (사용자 TradingView 레이아웃에서 읽은 값, 12/8)

### 6.1 보여 줄 것 (기본으로 켜지는 선만, 추가 길이 칩 없음)

| 지표 | 주식 | 코인 | 모양 (사용자 TradingView 설정) |
|---|---|---|---|
| EMA 50·200 | ✓ | ✓ | 점선, 50 `#4CAF50`·200 `#F23645`, 굵기 2 |
| SMA 50·200 | ✓ | ✓ | 실선, 50 `#4CAF50`·200 `#F23645`, 굵기 2 |
| SMA 400 | | ✓ | 실선, 색은 임의(구분되게) |
| VWMA 100 | ✓ | ✓ | `#B8B8B8` 점선 굵기 3 |
| 일목균형표 9·26·52·26 | ✓ | | 선행스팬은 25봉 앞으로 밀어 그림(빗금 구간에 구름 보이는 게 정상), 구름 채우기 |
| 거래량 프로필 (보이는 구간) | ✓ | | 75칸, POC 표시, 값 표시 끔, 위아래 분리 끔. 커서까지·보이는 구간의 1분봉으로 계산 |
| 거래량 + 20 이평 (아래 칸) | ✓ | ✓ | |
| RSI 14 + RSI의 14 SMA (아래 칸) | ✓ | ✓ | |

원본: 사용자 스크립트 `docs/mobile-ref/user_ema_set.pine`·`user_sma_vwma_set.pine`. 레이아웃별 켜진 지표 전체 `tv_layouts_visible_studies.json`.
거래량 프로필 원본("Volume Profile Visible Range For All Accounts")은 비공개 스크립트라 새로 만든다(Lightweight Charts 플러그인 예제 volume-profile 참고).

### 6.2 2차 (이번에 안 함)
FluidTrades SMC Lite(`fluidtrades_smc_lite.pine`, MPL-2.0, 원작자 표기 유지), RSI 다이버전스(`tv_rsi_divergence.pine`), TradingView 설정 가져오기.

### 6.3 계산과 맞춤 검사
- 계산은 브라우저(TypeScript)에서 **폰이 받은 봉(커서까지)으로만**. 서버는 지표용 앞쪽 봉을 함께 보낸다: 가장 긴 지표 길이의 3배 이상, EMA 200은 600봉 이상.
- 공식: SMA·VWMA 단순, EMA α=2/(n+1), RSI = Wilder RMA(첫 값 SMA), 일목 = (최고+최저)/2.
- `tv_study_values_CMBT_240.json`: 맥북 TradingView 차트 안에서 읽은 CMBT 4시간봉 300봉과 지표 플롯 값(`ser` = [인덱스, 초, 시, 고, 저, 종, 량], `studies[].rows` = [인덱스, 초, 플롯…]). 실측 결과: SMA 50·200, VWMA 100, 거래량 MA 20, 일목 전부 오차 0, RSI·RSI MA 5e-8, EMA 50 2e-5, EMA 200 1.6%(TradingView가 더 긴 이력으로 계산 — 300봉만으론 못 맞춤, 비교에서 EMA는 허용 오차로). 일목 선행스팬 플롯 값은 밀지 않은 값이고 표시만 25봉 민다. 이 파일로 테스트를 만든다.

## 7. 접속·배포 (승인 필요)

- 개발 중 시험은 임시 포트로 해도 된다. 상시 서비스는 spark Tailscale 주소(100.115.233.17)의 빈 포트(예 8789·8790·8800 비어 있음, 12/8)나 `tailscale serve`(tailnet 전용 HTTPS, Funnel 아님).
- **승인 필요로 보고하고 멈출 것**: `fractal-journal-backend.service` 재시작, 새 systemd 서비스 등록, tailscale serve 설정, git push, 미장 백필 시작, cron 변경.
- 서비스를 바꾸면 `~/claude-env/SERVICES.md`와 서비스 지도(`~/www/service-atlas/site/data.js`) 갱신 항목도 보고에 적는다.

## 8. 단계와 보고

각 단계가 끝날 때마다 보고한다(로컬 커밋까지 해도 됨).

1. **데이터·출제**: 코인 1분봉 받기, 토스 봉 공급기(1분 당김·정규장·묶기·미완성 봉), 그날 기준 대장주 계산·무작위 출제(+기존 방식 선택지). 테마·시장별 출제 가능 수 보고.
2. **서버 리플레이**: 커서·`/chart`·`/step until`·의도 2개·채점 반영. 토스·바이낸스 봉으로 한 판씩 끝까지 자동 진행해 채점이 나오는지 테스트.
3. **모바일 화면**: 단타 → 스윙 → 코인. 끌기 주문·빨리 감기·가림 옵션.
4. **지표**: §6.1 + 맞춤 검사 테스트.
5. **배포 승인 요청**: 접속 방식·포트·서비스 파일 초안과 함께.

---

## 9. 진행 기록 (spark 작업 중 갱신)

### 9.1 1단계 · 데이터·출제 (2026-12-08)

**봉 저장소** `src/fractal_journal/minute_store.py` (백엔드는 numpy/pandas 없이 표준 라이브러리만)
- 위치 `~/.cache/tradingview-fractal-replay-journal/minute_store/` (`TRFJ_MOBILE_STORE_DIR`). `<feed>/<종목>/<YYYY-MM>.bin` 월별 열 묶음(시각 int64 + 시고저종량 float64), 봉 시각 = 봉 **시작**(UTC 초), 정규장만.
- 토스 변환(`ensure_toss`, 종목별 처음 쓸 때 1.5초): 1분 당김 → 정규장(국장 09:00~15:30, 미장 09:30~15:59 시작 봉) → 거래량 0 빈 봉 버림 → 국장 15:20~15:30(동시호가)은 15:30 봉 하나로 합침(TradingView KRX와 같은 모양). `meta.json`에 원본 mtime·크기와 날짜별 덮임(빈 봉 포함 행 수·처음/끝 분)을 적고, 덮임 50% 이상 + 장 시작·끝 15분 안에 행이 있는 날만 "1분봉 있는 날"로 센다.
- 코인: `scripts/fetch_crypto_1m.py` (바이낸스 data.binance.vision 월별 zip + 이번 달 일별 zip, 2025년부터 µs 시각 처리). BTC·ETH 2017-08-17~, SOL 2020-08-11~ 2026-12-07까지 받음. 같은 폴더 `daily/<pair>/all.bin`에 UTC 일봉도 씀.
- `scripts/build_mobile_data.py`: Yahoo 일봉(`practice_daily_long.parquet`) → `daily/<yahoo sym>/all.bin`, 시장 달력 `calendar.json`(그 시장 종목 25% 이상 거래한 날), `themes.json`(themes.yaml 사본 + TradingView 심볼). `--convert-toss`로 테마 구성종목 토스 1분봉을 미리 변환(784종목 약 9분). **토스 캐시가 매일 늘어나므로 주기 실행이 필요**(cron은 승인 필요, 그 전엔 출제 때 종목별로 6시간 넘게 지난 변환이면 다시 변환).

**그날 기준 대장주** `src/fractal_journal/theme_leaders.py`
- theme_tactical.py의 대장주 식을 그대로 옮김(베타 = cov(ddof 1)/var(ddof 0), 베타 둘째 자리·거래대금 0.1 단위 반올림 뒤 pandas `rank(pct=True)` 평균 순위, 점수 둘째 자리, 동점은 구성 순서). D0 **전날까지** 120일 수익률 중 60개 이상인 구성종목, 3개 미만이면 없음.
- 오늘 값 맞춤(12/8, theme_tactical.json as_of 12/7): 국장 38테마 중 **1위 같음 32 · 상위 3 같음 27**, 미장 42테마 중 **1위 39 · 상위 3 38**. 베타는 전부 소수 둘째 자리까지 같고, 차이는 거래대금(Yahoo는 KRX 거래량만, theme_tactical 원천은 넥스트레이드 포함으로 추정 — 2025-03 이전 날짜엔 차이가 없을 것)과 미장 Yahoo 일봉이 12/4까지인 것.
- 문제에 `leader`(테마·순위·점수·베타·거래대금·그날 1~3위 이름·`basis`)를 남긴다. `basis`에 "테마 구성은 2026-09-24 시총 기준이라 과거엔 look-ahead" 명시.

**출제** `src/fractal_journal/mobile_bank.py`
- 무작위(기본): 시장 → 1분봉이 있는 거래일 무작위 → 테마 무작위 → 그날 기준 1위(1분봉 없으면 2·3위) → 그래도 없으면 다른 테마. D0~D2가 시장 달력에서 연속이고 비정규 장(국장 10시 개장일·미장 조기 폐장)이 없어야 함.
- 큰 움직임 날: 기존 단타 모음 중 1분봉이 있는 문제(국장·미장). 코인은 1분봉으로 만든 UTC 일봉에서 2.0×ATR20인 날.
- 코인: BTC·ETH·SOL 무작위, 하루 = UTC 00:00~24:00, 창 3개 = 72시간.
- 문제 id는 TradingView 모음과 같은 규칙(`kr-005930-2024-08-05`, `crypto-BTCUSDT-…`)이라 맥북에서 푼 날은 폰에서 다시 안 나옴. 스윙 무작위는 `sw-<시장>-<코드>-<날짜>`.
- 숨김 값(ATR20 비율, 하루 범위, 날 유형)은 Yahoo 일봉(코인은 1분봉 일봉)으로, D1·D2 요약은 1분봉에서 만든다(`followups`). `price_source`: `toss_1m` / `binance_spot_1m` / 스윙에서 1분봉이 D0~D90을 못 덮으면 `yahoo_1d`.

### 9.2 2단계 · 서버 리플레이 (2026-12-08)

`src/fractal_journal/server_replay.py` + `main.py` 경로 추가(기존 경로·필드는 그대로, 기존 테스트 317개 통과).

**커서 규칙**: 봉(시작 s, 길이 L)은 `s + L ≤ cursor`일 때 공개. 1분봉 피드에서 커서는 언제나 "어떤 판단 봉의 마지막 1분봉 시작 + 60초"에만 선다(국장 장 끝 = 15:31, 동시호가 봉 공개). 스윙 Yahoo 일봉 피드는 그날 장 마감 시각. 판을 받으면 커서 = D0 시가(단타) / D1 시가(스윙 — D0 일봉은 보임). 잠그기 전엔 진행 불가.

**API** (`/api/practice/server/*`, 쓰기 베어러 토큰)

| 메서드·경로 | 내용 |
|---|---|
| GET `/options` | 시장·스타일·출제 방식·셋업·차트 봉·멈춤 조건 목록 |
| POST `/sessions` `{market: any\|kr\|us\|crypto, style, mode: random\|big_move\|setup, setup, options}` | 출제. `options` 없으면 코인만 가격 가림 켬 |
| GET `/sessions?active=true` | 이어 하기용 목록 |
| GET `/sessions/{id}` | `{session: 기존 판 보기(+feed·cursor_s·leader·price_source·issue_mode), server: {decision_resolutions, chart_resolutions, hold_end_s, last_cursor_s, at_end, atr_price}}` |
| POST `…/plan` | 기존 계획 본문에서 `replay`만 뺀 것 (서버가 커서로 채움) |
| GET `…/chart?res=1\|5\|15\|60\|240\|D\|W[&since=초]` | `{bars: [[t,o,h,l,c,v]…], cursor_s, history_count, partial_last, d0_open_s, tz}` — 커서 앞 봉만. 앞쪽 봉: 주식 600개, 코인 1,200개(토스 1분봉이 있는 만큼, 일·주봉은 Yahoo/바이낸스 일봉). 진행 중 봉은 공개된 1분봉으로만 만든 미완성 봉 |
| POST `…/step` `{n?, until?: [fill, near_line, session_end, next_open, +1h, +4h, day_end], res?}` | 판단 봉 단위로 진행. 여러 조건 중 먼저 되는 데서 멈춤, 평가 기간 끝이 상한. `res`를 주면 그 봉으로 바뀐 부분(`since` = 이전 커서의 봉부터)을 같이 줌. 응답 `stopped_by`·`moved_bars`·`new_fills` |
| POST `…/intents` `{kind, fraction, order_id, stop, price, side}` | 마지막 공개 판단 봉 종가 기준. 공개 봉이 하나도 없으면 422 `replay_bar_required` |
| POST `…/finish` | 평가 기간(스윙은 D90까지 — 규칙 청산·기준 규칙용)을 서버가 다 넣고 기존 채점, 그 뒤 마지막 창 끝까지 복기용 공개 |

**멈춤 조건 계산**: `fill` = 지금 주문 그대로 서버 봉 전체로 엔진을 한 번 돌려 커서 뒤 첫 체결이 공개되는 자리(엔진이 봉 순서대로라 미래 체결을 앞당겨 보는 일 없음 — 멈춘 자리까지만 내려보냄). `near_line` = 대기 주문·손절(포지션 있을 때)이 판단 봉 고저 ± 0.3×ATR20(가격) 안에 **새로** 들어올 때. `session_end`/`day_end` = 그 창 마지막 봉, `next_open` = 다음 창 첫 판단 봉, `+1h`/`+4h` = 커서 + 시간.

**의도 추가 (엔진 `practice_engine.py`)**
- `move_order {order_id, price}`: 대기 주문(계획 진입·목표·내 지정가) 가격 변경, 다음 봉부터. 매수선을 현재가 이상으로(매도선을 이하로) 끌면 서버가 `cancel` + `buy/sell`(그 주문 수량, 지금 봉 종가)로 바꿔 기록.
- `place_limit {side, fraction, price}`: 새 지정가 `L<seq>`. 포지션(없으면 계획) 방향과 같으면 진입(최대 보유 200% 안에서), 반대면 청산(보유한 만큼만, 목표와 같은 규칙). 현재가를 넘는 가격이면 즉시 매수·매도로 기록. 체결 출처 `limit`.
- 채점: `execution.order_moves`·`new_limits` 추가, 하나라도 있으면 계획 준수 아님(손절 좁힘은 그대로 이탈 아님).
- 통계: style 안에 `by_feed`(server / tradingview), `by_price_source`, `by_theme` 추가.

**스윙(서버)**: 셋업 날(기존 스윙 모음, 국장·미장) 또는 무작위(테마 대장주, 코인 포함, 셋업 `none` — 기준 규칙은 "D0 종가 매수·1ATR 손절·10일 보유"). D0~D90 전부 토스 1분봉이 있으면 `toss_1m`(판단 봉 일·4시간·1시간), 아니면 `yahoo_1d`(판단 봉 일봉만, 차트 일·주봉만). 이평 청산용 D0 앞 일봉 80개는 판을 만들 때 넣음.

**실데이터 자동 진행 확인** (임시 저장소, 판마다 계획 잠금 → 25% 수동 매수 → 지정가 추가 → 진입선 옮김 → `until [fill, near_line, session_end]` 반복 → 끝내기):
- 국장 단타 한화에어로스페이스 2023-09-21(우주항공 1위): 체결에서 멈춤(D1 09:05 갭 진입 → 09:10 손절), 채점 실제 −1.30R / 계획 −0.92R, 이동 1·지정가 1 → 계획 이탈.
- 코인 단타 ETH 2018-08-02: 진입 체결·평가 끝 청산, 채점·운 백분위 나옴.
- 미장 단타(큰 움직임) IRDM 2025-12-10: 진입 → 지정가·목표 차례로 체결 → 평가 끝 청산, 실제 +2.36R / 계획 +2.00R.
- 스윙: 국장 무작위(토스 1분봉 일봉 채점), 미장 RSI(2) 셋업(`yahoo_1d`), 코인 무작위, 국장 셋업 — 모두 일봉 채점·기준 규칙 R까지 나옴.
- 응답 속도(spark): 출제 0.1초(처음 쓰는 종목은 토스 변환 +1.5초), 차트 240분봉 0.25초(코인 0.7초, 판마다 캐시), 끝내기 0.2~2초.

### 9.3 3단계 · 모바일 화면 (2026-12-08)

`mobile/` (TypeScript, 프레임워크 없음, Bun 빌드). `lightweight-charts` **5.3.0 고정**(Apache-2.0, TradingView 로고 `attributionLogo` 켬, 라이선스 파일을 `dist/`에 같이 둠). 빌드 `cd mobile && bun install && bun run build` → `mobile/dist/`(git 밖). 백엔드가 `dist/index.html`이 있으면 `/m/`에 붙인다(`TRFJ_MOBILE_APP_DIR`, `Cache-Control: no-cache`, 파일 이름에 해시). API는 같은 주소라 CORS 없음.

- 화면: 처음(토큰 · 이어 하기 · 새 판: 시장·스타일·출제·셋업·가림) → 계획 → 매매 → 채점·복기. 폰(<760px)은 차트 위 + 아래 시트, 아이패드는 차트 + 오른쪽 340px 패널. 판 상태는 서버 것이라 `#s/<id>`로 언제든 이어 함. 홈 화면 추가용 manifest·아이콘.
- 토큰: 처음 한 번 입력(localStorage). `…/m/#token=<토큰>` 링크로 열면 저장하고 주소에서 지움.
- 끌기 주문 층: `plan_page.html` 데모를 옮김. 매수 빨강·매도 파랑·손절 노랑, 라벨 오른쪽, `autoscaleInfoProvider`(끄는 선은 원래 가격), 잡으면 스크롤·확대 끔 + 빨리 감기 멈춤, 말풍선(가격·현재가와 거리·"놓으면 지금 매수 …"), 손절은 현재가 너머로 못 감, 보유 없는 청산선은 되돌림. 호가: 국장 2023 호가표, 미장 0.01($1 미만 0.0001), 코인 0.01(가림 켜면 0.01).
- 계획 단계도 같은 선(진입·목표·손절)을 끌어 정함. 차트 길게 누르기(마우스는 오른쪽 클릭) → 계획: 진입·목표 추가/손절 여기로, 매매: 매수·매도 지정가 25·50·100%(현재가 너머면 "지금" 표시 — 서버가 즉시 체결로 기록). 진입·목표 비중은 같은 몫(3개 34·33·33). 셋업 판은 셋업 손절 버튼(비율 × D0 종가).
- 매매: 보유·평단·평가 R·실현 R, 한 봉 ▶, 빨리 감기(느리게·보통·빠르게·한 번에 = `step {n, until}` 반복, `stopped_by`가 `n`이 아니면 멈춤). 체결 멈춤은 늘 켜짐, "선 가까이"·"새 장" 토글(판단 봉이 일봉이면 새 장 토글 숨김 — 매 봉이 새 장). 매수·매도 버튼 25·50·100%(지금 봉 종가), 대기 주문 목록 ×, 기록 8줄, 체결 표시(화살표).
- 시각: 차트 가로축은 거래소 현지 시각(국장 KST·미장 뉴욕 서머타임 반영·코인 UTC). 일·주봉은 날짜 그대로.
- 가림: 종목 가림 → 제목 "국장 · 종목 가림", 테마·셋업 조건(테마 이름이 들어 있음) 숨김. 날짜 가림 → 축·십자선·현재 시각을 "D-28", "D1 10:20"으로. 가격 가림(기본 코인만, 늘·끔 선택) → 기준가 = 100. **기준가는 단타는 D0 전날 종가, 스윙은 D0 시가**(명세는 "D0 시가 = 100"이지만 단타에서 D0 시가를 쓰면 공개 전 시초 갭이 드러나서 바꿈; 코인은 둘이 거의 같음). 서버 `ServerInfo.ref_price` 추가, 주문은 실제 가격으로 되돌려 보냄. 끝나면 종목·날짜는 공개.
- 서버 추가: `ServerOptionsCreate.mask_price: bool | None`(None = 코인만), `ref_price`, `/m/` 정적 파일.
- 확인: `bun test` 10개(호가표·가림 변환·서머타임·D 라벨·끌기 판정·손절 제한·계획 검사/뒤집기/보낼 값), pytest 329. 임시 백엔드(127.0.0.1:18789, 빈 데이터 폴더)에서 헤드리스 Chromium으로 국장 단타(폰)·미장 단타(폰)·코인 스윙(아이패드)·국장 스윙 가림 전부(아이패드)를 출제 → 계획(선 끌기·길게 눌러 목표 추가) → 잠금 → 수동 매수·지정가 → 빨리 감기(체결·새 장·평가 끝에서 멈춤) → 끝내기 → 채점·복기까지 콘솔 오류 없이 진행.
- 남은 것: 실기(아이폰·아이패드 Safari 터치), 지표는 4단계.

### 9.4 4단계 · 지표 (2026-12-08)

`mobile/src/calc.ts`(계산) + `mobile/src/indicators.ts`(그리기). 전부 브라우저에서, 받은 봉(커서까지 + 앞쪽 봉: 주식 600 = 3×200, 코인 1,200 = 3×400)으로만 계산한다. 진행 중 봉도 넣는다(TradingView 리플레이와 같음).

- 가격 칸: EMA 50·200(점선, `#4CAF50`·`#F23645`, 굵기 2), SMA 50·200(실선, 같은 색), VWMA 100(`#B8B8B8` 점선 굵기 3), 코인은 SMA 400(`#E040FB`)을 더한다. 이 선들은 가격 축 범위 계산에서 뺐다(폰에서 먼 SMA 200·400 때문에 봉이 납작해지지 않게). 주문선은 축 범위에 넣는다.
- 주식만: 일목균형표(9·26·52, TradingView 기본색)를 그린다. 선행스팬은 25봉 앞으로 밀어 그리고, 마지막 봉 뒤로 25칸을 비워 빗금 구간에 구름이 보이게 했다. 후행스팬은 25봉 뒤로 그린다. 구름 채우기는 시리즈 프리미티브로 그린다. 거래량 프로필은 보이는 구간 기준 75칸이고, 오른쪽에 막대로 그리며 POC 줄을 함께 표시한다(값 표시 끔).
  - **명세와 다른 점**: 명세는 "보이는 구간의 1분봉으로" 계산하라고 했지만, 지금은 **차트에 올린 봉**의 고저 사이에 거래량을 고르게 나눠 계산한다. 1분·5분봉 차트에서는 거의 같다. 4시간·일봉에서는 덜 정밀하다. 필요하면 서버 `…/profile?from&to`(1분봉 기준)를 추가한다.
- 아래 칸 1: 거래량 막대(양봉 빨강·음봉 파랑)와 거래량 MA 20.
- 아래 칸 2: RSI 14와 RSI의 SMA 14, 70·50·30 기준선.
- 칩: 일목, 거래량 프로필, 거래량·RSI를 접었다 펼 수 있다. 접은 상태는 기기에 저장한다. 폰에서는 칩만 보이고 설명 글은 숨긴다. 가격 칸 비율은 폰 4 : 0.8 : 0.9, 아이패드 3 : 0.8 : 0.9.
- **TradingView 값 맞춤 테스트** `mobile/tests/tv_match.test.ts`(`docs/mobile-ref/tv_study_values_CMBT_240.json`, CMBT 4시간봉 300봉):

| 지표 | 결과 |
|---|---|
| SMA 50·200, VWMA 100, 거래량 MA 20, 일목 전환·기준·선행 A·B·후행 | 오차 1e-9 이내 |
| RSI 14·RSI MA 14 | 200번째 봉부터 1e-6 이내. 실측 차이는 200번째 봉 2e-6, 마지막 봉 1e-9(Wilder 평균의 시작값 영향이 사라짐) |
| EMA 50 | 250번째 봉부터 1e-4 이내 |
| EMA 200 | 마지막 20봉 2% 이내. TradingView는 더 긴 이력으로 계산해서 300봉만으로는 같아질 수 없다 |
| 거래량 프로필 | 75칸이고, 거래량 합이 보존되며, POC가 가장 큰 칸이다 |

- EMA는 Pine `ta.ema`처럼 처음 n개의 SMA로 시작한다. RSI는 Wilder RMA(처음 n개 SMA로 시작)다. 차트 앞에 3배 길이의 봉을 보내므로 화면에 보이는 구간은 수렴한 값이다.
- 3단계 피드백(맥북 12/8) 반영:
  - 폰 매매 패널 순서를 "보유 → 한 봉·빨리 감기 → 매수 3개 → 매도 3개 → 빨리 감기 설정 → 주문 목록·기록 → 판 끝내기"로 바꿨다. 판 끝내기는 고정 위치에서 뺐다.
  - 코인은 "새 장이면 멈춤"을 늘 숨긴다. 대신 "시간이 되면 멈춤: 없음 · +1시간 · +4시간 · 하루 끝까지"를 둔다(판단 봉이 일봉이면 숨김).
  - 코인 상단 배지와 멈춤 기록을 "장 끝"에서 "하루 끝"으로 바꿨다.
  - 빗금 구간이 110px보다 좁으면 "아직 공개 안 됨" 글자를 숨긴다.
  - 가까운 가격의 주문 라벨은 옆으로 엇갈려 놓는다.

### 9.5 5단계 · 배포 초안 (승인 대기, 2026-12-08)

지금 운영 중인 백엔드(127.0.0.1:8766, 프로세스는 12/8 이전 코드)에는 `/api/practice/server/*`·`/m/`이 없다(둘 다 404 확인).

**권장안 A — 백엔드 하나 + tailnet 전용 HTTPS 포트 8443, 경로 두 개만**
1. 앱 빌드(이미 됨, 다시 할 때): `cd ~/tradingview-fractal-replay-journal/mobile && ~/.nvm/versions/node/v22.22.2/bin/bun install && ~/.nvm/versions/node/v22.22.2/bin/bun run build` → `mobile/dist/` (같은 기기 안이라 복사 없음).
2. 백엔드 재시작: `systemctl --user restart fractal-journal-backend.service`. 서비스 파일은 바꾸지 않는다. 설정은 기본값으로 충분하다(`TRFJ_MOBILE_STORE_DIR` 기본 `~/.cache/tradingview-fractal-replay-journal/minute_store` 7.7G 준비됨, `TRFJ_MOBILE_APP_DIR` 기본 `mobile/dist`). 재시작하는 몇 초 동안 맥북 확장 요청이 실패할 수 있다.
3. tailnet 전용 노출:
   ```
   tailscale serve --bg --https=8443 --set-path /m http://127.0.0.1:8766/m
   tailscale serve --bg --https=8443 --set-path /api/practice/server http://127.0.0.1:8766/api/practice/server
   tailscale serve status        # 8443에 "Funnel on"이 없어야 함
   ```
   주소: `https://spark-bora.tailc0b13f.ts.net:8443/m/` (폰·아이패드에 Tailscale 로그인 필요). 처음 한 번 `…/m/#token=<TRFJ_SHARED_API_TOKEN>` 링크로 열면 토큰이 저장된다.
   - **443은 Funnel이 켜져 있어 인터넷에 열리므로 443에 붙이지 않는다**(`/sns`·`/tv-hook`·`/retiree`와 같은 포트).
   - 경로 두 개만 열어서 캡처·저널 등 나머지 API는 tailnet에도 노출하지 않는다. 모든 요청에 토큰이 필요하다.
   - 되돌리기: `tailscale serve --https=8443 off` (또는 `--set-path … off`).

**대안 B** — 새 systemd 서비스로 100.115.233.17:8789에 uvicorn을 하나 더 띄우는 방법(HTTP). 판 기록 폴더를 두 프로세스가 같이 쓰게 되고(메모리 캐시가 따로라 엇갈릴 수 있음) HTTPS가 아니라서 권하지 않는다.

**데이터 갱신 cron 초안**(별도 승인)
```
# 공부방 모바일: Yahoo 일봉·거래일·테마 스냅샷 (대장주 계산용). 미장 토스 갱신(08:30) 뒤
40 9 * * * cd $HOME/tradingview-fractal-replay-journal && timeout 1800 $HOME/.local/bin/uv run --with pandas --with pyarrow --with pyyaml python scripts/build_mobile_data.py >> $HOME/var/tradingview-fractal-replay-journal/mobile-data-cron.log 2>&1
# 코인 1분봉 (바이낸스 일별 zip, 전날까지)
20 9 * * * cd $HOME/tradingview-fractal-replay-journal && timeout 1800 $HOME/.local/bin/uv run python scripts/fetch_crypto_1m.py >> $HOME/var/tradingview-fractal-replay-journal/crypto-1m-cron.log 2>&1
```
토스 1분봉 변환은 cron이 필요 없다. 판을 낼 때 원본(`toss_1m_cache`)이 바뀌었으면 그 종목만 다시 변환한다(`MinuteStore.ensure_toss`). 미장 4년 백필(§3.2)은 따로 승인을 받는다.

**승인 뒤 고칠 문서**
- `~/claude-env/SERVICES.md`의 공부방 백엔드 줄에 다음을 덧붙인다: "12/8 모바일 서버 리플레이: `https://spark-bora.tailc0b13f.ts.net:8443/m/`(tailscale serve, tailnet 전용, 경로 `/m`·`/api/practice/server`만), 봉 저장소 `~/.cache/tradingview-fractal-replay-journal/minute_store`, cron 2줄".
- 서비스 지도 `~/www/service-atlas/site/data.js`에 같은 내용을 넣는다.

### 9.6 승인 후 추가 (2026-12-08)
- **대장주 출제 = 그날 1~3위 중 무작위**: theme_tactical의 `is_leader`와 같다. 즉 leader score 상위 3개 중 점수가 0.5 이상인 종목(`LEADER_MIN_SCORE`) 가운데 무작위로 고른다. 문제의 `leader.rank`에는 그 종목의 그날 순위가 그대로 남는다. 테스트는 `test_leader_pick_is_random_among_top_three`.
- **거래량 프로필 서버 경로** `GET /api/practice/server/sessions/{id}/profile?from_s&to_s&rows=75`, 응답은 `{lo, step, rows, poc, bars, source}`.
  - 커서를 넘지 않게 자른다. 끝난 판은 복기 끝까지 쓴다.
  - D0 앞은 봉 저장소의 1분봉, D0부터는 공개된 1분봉을 쓴다. 스윙 Yahoo 일봉 피드는 일봉을 쓴다(`source: "1d"`).
  - 최대 400일까지 계산한다.
  - 앱은 4시간·일·주봉 차트에서 보이는 구간이 바뀌면 0.35초 뒤 이 경로를 부른다. 1·5·15·60분봉은 차트 봉으로 계산한다.
  - 서버 응답이 비면 차트 봉으로 계산한다.
- 코인 무작위 출제는 처음 22일을 건너뛴다. ATR20을 계산할 앞 날짜가 없어서 작은 시험 데이터에서 가끔 출제가 실패하던 것을 막는다.
