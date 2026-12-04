# 멀티 타임프레임 리플레이 매매 연습 (매매 연습 탭)

과거에 장중 크게 움직인 날을 TradingView Bar Replay로 띄워, 큰 타임프레임에서 흐름을
먼저 판단해 잠그고, 1분봉에서 롱/숏 진입·청산을 한 뒤 그날 실제 1분봉으로 채점받는 모드.
판단 저널(captures.jsonl)과 완전히 분리되어 있다.

사용자 결정(2026-12-04): 체결 = 버튼을 누른 순간 화면 마지막 봉(현재 리플레이 봉)의 종가,
수수료·세금·슬리피지 없음 · 한 판 매매 횟수 제한 없음 · 출제 무작위 · 국장+미장(테마 종목+ETF).

## 1. 한 판의 흐름

| 단계 | 사용자 | 확장 | 서버 |
|---|---|---|---|
| 0 출제 | "연습 전용 레이아웃" 체크, 시장 선택, [문제 받기] | — | `POST /api/practice/sessions` 무작위 출제(국장/미장 50:50 후 그 안에서 무작위, 이미 받은 문제 제외). 결과를 암시하는 값(날짜 유형·ATR 배수·다음날 종가)은 응답에 없음 |
| 1 준비 | [차트 준비] | `setSymbol(tv_symbol)` → `setResolution("D")` → `enterReplay()` → `selectDate(정규장 시가 ms)` (국장 09:00 KST, 미장 09:30 ET, 서머타임 반영). 화면 마지막 봉 = 전날 마지막 봉 | — |
| 2 큰 그림 | 일봉·60분 등 자유롭게 보고 큰 흐름(상승/하락/박스)·오늘 예상(추세 지속/반전/박스)·핵심 가격 1~3개·시나리오 한 줄 → [잠금] | 현재 리플레이 시각을 같이 보냄, 잠근 뒤 `setResolution("1")` | `POST …/big-picture` 서버 시각으로 잠금. 잠그기 전에는 매매 API가 409 |
| 3 매매 | [한 봉 ▶]/[자동 재생] 또는 TradingView 자체 버튼으로 진행. 손절가(필수)·목표가(선택)·이유 태그(복수)+자유 입력 → [롱]/[숏], [청산] | 진입 시 현재 봉([t,o,h,l,c,v])을 같이 보냄. 진입·손절·목표 수평선을 `createShape`로 그리고 청산 때 `removeEntity`. 400ms마다 새로 공개된 봉으로 손절·목표 자동 체결 | `POST …/actions` 포지션은 한 번에 하나(청산 뒤 재진입). 손절·목표 방향 검사 |
| 4 끝 | [판 끝내기] | 장 마감 봉까지 `doStep` 반복 → 그날 1분봉 전체(리플레이로 공개된 실제 TradingView 봉) 읽기 | `POST …/finish` 채점·저장 |

포지션 한 번에 하나는 맥북 쪽 제안을 따랐다. 분할 진입·물타기 연습이 필요해지면 `open_position`을
여러 개로 늘리고 `pair_actions`를 FIFO로 바꾸면 된다.

2창 모드(선택, 실험): `chartsCount() ≥ 2`이고 체크하면 `chart(0)`=일봉, `chart(1)`=1분으로 두고,
`chart(0)`에서 `selectDate` 후 `chart(1)` 시각이 맞지 않으면 `chart(1)`에도 `selectDate`한다
(두 창이 같이 움직이는지는 미시험).

## 2. 문제 모음

- 생성: `uv run --with yfinance --with pyarrow --with pyyaml python scripts/build_practice_bank.py`
  (Yahoo 일봉 1회 다운로드, `~/.cache/tradingview-fractal-replay-journal/practice_daily.parquet` 캐시,
  `--refresh`로 다시 받음, `--dry-run`은 개수만).
- 출력: `~/.local/share/tradingview-fractal-replay-journal/practice/problem_bank.json`
  (`TRFJ_PRACTICE_BANK_PATH`로 변경). 다시 만들 수 있는 파일이라 GitHub로 자동 동기화되는 데이터 폴더 밖에 둔다.
  백엔드는 파일이 바뀌면 다시 읽는다(재시작 불필요).
- 대상: `~/trading-ta-knowledge/out/scans/theme_watchlist.json`(테마 종목, TradingView 심볼 포함)
  + `out/theme_cache/universe.parquet`(Yahoo 심볼·이름) + `out/scans/etf_watchlist.json`(테마 ETF)
  + `config/sector_etfs.yaml`(국장 코드는 `KRX:<코드>`, 미장은 ETF 워치리스트에 TV 심볼이 있을 때만).
- 선택 기준(결과 방향은 보지 않음):
  - 2022-09-26 이후(맥북에서 1분 리플레이 확인된 가장 이른 날).
  - **일중 범위(고가−저가) ≥ 2.5 × ATR20**. ATR20 = 그날 **이전** 20거래일 True Range 평균.
  - 같은 시장·같은 날 상한: 주식 3개, ETF 1개(범위/ATR 큰 순). ETF는 주식보다 덜 움직여 따로 둔다.
  - 제외: 국장 10:00 개장일(연초 첫 거래일, 수능일), 미장 13:00 조기 폐장일.
- 날짜 유형(통계용 꼬리표, 끝나기 전엔 비공개): 일봉의 시가·고가·저가·종가 위치로 `trend_up`(몸통 ≥ 범위 50% & 종가 상위 30%),
  `trend_down`(대칭), `rebound`(시가→저가가 범위 50% 이상 & 종가 상위 40%), `fade`(대칭), 나머지 `range`.
- 2026-12-04 생성 결과: 대상 915(국장 433·미장 482), 후보 국장 10,007·미장 5,645 → 상한 적용 후
  **국장 3,120(주식 2,896·ETF 224) · 미장 2,462(주식 2,304·ETF 158)**, 2022-09-26 ~ 2026-12-03, 1,072거래일.

## 3. 저장과 분리

- 세션: `<TRFJ_DATA_DIR>/practice/sessions/<session_id>.json` (세션당 파일 하나, 원자적 교체).
- 모든 세션에 `evidence_origin: "practice_replay"`, `schema_version: "practice_session.v1"`.
- `captures.jsonl`에는 아무것도 쓰지 않는다. trading-ta-knowledge `tools/bridge_journal.py`는
  `captures.jsonl`만 읽으므로 연습 기록이 LIVE_FORWARD 판단으로 올라갈 경로가 없다.
- 데이터 폴더는 agent_brain 타이머가 GitHub(`fractal-journal-data`)로 자동 동기화하므로 세션 파일도 백업된다.

## 4. API (`/api/practice/*`, 쓰기는 베어러 토큰)

| 메서드·경로 | 내용 |
|---|---|
| GET `/api/practice/bank` | 문제 수(시장·종류별), 기간, 푼 문제 수 |
| POST `/api/practice/sessions` `{market: any\|kr\|us}` | 출제 |
| GET `/api/practice/sessions/{id}` | 세션 보기(끝나기 전엔 날짜 유형 숨김) |
| POST `…/big-picture` | 큰 그림 잠금 |
| POST `…/actions` `{kind: enter\|exit, side, stop, target, tags, note, exit_reason, replay:{replay_time_s, resolution, bar}}` | 진입·청산 |
| POST `…/integrity` `{code, detail, replay_time_s}` | 확장이 감지한 시각 이상 |
| POST `…/finish` `{bars: [[t,o,h,l,c,v],…]}` | 채점 |
| GET `/api/practice/stats` | 누적 통계(건너뜀 판 제외) — 화면은 2단계 |

확장은 `practice-request` 메시지 하나로 이 경로들만 중계한다(`/api/practice/` 밖 경로·`..`는 스키마에서 거부).

## 5. 채점 기준 (`src/fractal_journal/practice_scoring.py`)

모든 가격은 finish 때 올린 그날 1분봉(정규장 시가~종가 시각 안의 봉만, 시각 중복은 마지막 값)에서 다시 계산한다.
클릭 때 확장이 본 종가와 다르면 `entry_price_mismatch` 경고만 남긴다.
ATR(가격) = 문제의 `atr20_pct` × 그날 TradingView 첫 봉 시가 (Yahoo와 TradingView 가격 기준 차이를 비율로 흡수).

### 큰 그림
- 방향 예상(bias): 추세 지속 → 큰 흐름 방향, 반전 → 반대, 오늘 예상이 박스 → 박스, 큰 흐름 박스+반전 → 방향 없음(채점 안 함).
- 당일: 이동 = (마지막 봉 종가 − 첫 봉 시가)/ATR. 상승 예상은 이동 > 0, 하락은 < 0, 박스는 |이동| < 0.5 ATR이면 정답.
- 다음날: (다음 거래일 Yahoo 종가 / 그날 Yahoo 시가 − 1) ÷ ATR20%. 같은 규칙.
- 핵심 가격: 그날 시가보다 아래면 지지, 위면 저항.
  - 닿음 = 1분봉 저가(지지)/고가(저항)가 가격 ± **0.25 ATR** 안에 들어옴.
  - 반응함(held) = 닿은 봉 **다음 봉부터** 반대 방향으로 **0.5 ATR** 벌어짐(지지면 고가 ≥ 가격+0.5ATR).
  - 뚫림(broken) = 닿은 뒤 1분봉 **종가**가 가격 너머 0.25 ATR 밖에서 마감(반응보다 먼저 일어나면).
  - 그 외 닿고 미결 / 안 닿음. 적중률 = 반응함 ÷ (닿은 가격 수).

### 매매마다
- 진입가 = 진입 때 보낸 봉 시각과 같은(없으면 그 이전 마지막) 1분봉의 종가.
- 손절·목표: 진입 봉 **다음 봉부터** 고가/저가가 닿으면 그 가격으로 체결. 한 봉이 둘 다 닿으면 **손절 먼저**.
  수동 청산 봉까지(그 봉 포함) 먼저 검사하고, 안 닿았으면 청산 봉 종가. 끝까지 들고 있으면 마지막 봉 종가(`session_end`).
- R = 방향 부호 × (청산가 − 진입가) / |진입가 − 손절가|.
- MFE·MAE(R): 진입 다음 봉~청산 봉의 최고·최저. 손절로 끝나면 MAE는 −1R보다 나빠지지 않게, 목표로 끝나면 MFE는 실현 R을 넘지 않게 자름(빠져나간 뒤 움직임은 빼기 위해).
- 타이밍: (a) 진입 뒤 손절 쪽으로 밀린 폭 = MAE(R). (b) 진입 위치 = 진입 봉 앞뒤 30봉(최대 61봉) 범위에서 롱은 (진입가−저가)/(고가−저가),
  숏은 (고가−진입가)/(고가−저가). **0이 최적**(롱은 그 구간 최저가에서 산 것).
- 청산 효율 = 실현 R ÷ MFE(R) (MFE가 0이면 없음).
- 청산 뒤 30봉: 같은 방향 추가 이동(더 감)과 반대 이동(되돌림)을 R로. 둘 다 0.25R 미만이면 횡보, 아니면 큰 쪽.
- 큰 그림과 같은 쪽: 예상 상승이면 롱, 하락이면 숏이 순방향. 박스·방향 없음이면 무관(null).
- 운인지 판단인지: 같은 날 **무작위 시점** 진입 1,000번(같은 방향·같은 손절폭·같은 목표폭, 최대 보유 = 내 보유 봉 수,
  손절·목표·보유 만료 중 먼저)과 내 R을 비교한 백분위(같은 값은 절반). 시드 = 세션 id + 행동 번호라 다시 채점해도 같다.

### 누적 (`GET /api/practice/stats`)
끝난 판 중 무결성 이벤트가 없는 판만: 매매 수·승률(R>0)·평균 R·합계 R을 전체 / 큰 그림 순방향 / 역방향 / 무관 /
이유 태그별 / 시장별 / 날짜 유형별로. 큰 그림 당일·다음날 정답률, 핵심 가격 적중률, 운 백분위 평균.

## 6. 무결성 (건너뜀 판)

다음 중 하나라도 생기면 그 판에 기록하고 `skipped = true`, 누적 통계에서 뺀다(채점은 그대로 보여 줌).

| 코드 | 감지 | 기준 |
|---|---|---|
| `advanced_before_lock` | 확장(차트 준비 뒤)·서버(잠금 요청) | 잠그기 전 리플레이 시각이 시가 + 60초를 넘음 |
| `time_went_backwards` | 확장·서버(행동 봉 시각 역행) | 매매 단계에서 `currentDate`가 줄어듦 |
| `time_jump_forward` | 확장 | 매매 단계에서 400ms 폴링 사이에 15분(1분봉 15개) 넘게 앞으로 감. 전날 마지막 봉 → 시가+15분 안은 허용. 판 끝내기 중에는 끔 |
| `symbol_changed` | 확장 | 매매 중 차트 종목이 문제 종목과 다름 |
| `replay_stopped` | 확장 | 매매 중 리플레이가 꺼짐(실시간 봉 노출) |
| `action_bar_missing` | 서버(finish) | 행동 때 보낸 봉 시각이 올린 1분봉에 없음 |

## 7. 실기 확인 (2026-12-04, 맥북 Chrome · TradingView Premium)

§9 콘솔 스크립트로 확인한 사실:

- `getSeries().data().bars().valueAt(i)` = `[초 epoch, 시가, 고가, 저가, 종가, 거래량]` 배열.
- `replayApi().currentDate()` = 초 단위.
- `selectDate(2024-08-05T00:00Z)` 직후 마지막 봉 = 2024-08-02 06:30Z(국장 15:30 종가 봉), `doStep` 1회 = 2024-08-05 00:00Z(09:00 KST).
- `createShape`는 문자열 id를 돌려주고 `removeEntity`로 지워진다.
- `TradingViewApi.layoutName()`이 읽힌다. 연습 전용 레이아웃 '공부방 연습'(163AKOP4)을 만들어 둠.
- 리플레이 중 `setResolution`을 60 → 1D → 1로 바꿔도 리플레이 시각이 유지된다.
- 자동 재생 최고 속도 10x(100ms) = 400ms 폴링당 약 4봉 → `time_jump_forward` 기준(15분)에 오탐 없음.
- 미시험: 2창 레이아웃에서 `selectDate`가 두 창을 같이 움직이는지.

## 8. 미검증·주의

- 확장 전체 흐름(탭에서 출제→잠금→매매→채점)은 아직 실기로 돌려 보지 않았다. §7은 콘솔 스크립트로 확인한 API 단위 사실이다.
- 레이아웃 이름: `TradingViewApi.layoutName()`(실기 확인) → 없으면 DOM `[data-name="save-load-menu"]` 글자(미검증).
  매 판 시작 전에 "연습 전용 레이아웃" 체크를 요구하고, 이름을 읽었으면 다음부터 같은 이름일 때만 자동 체크한다.
- 1분 리플레이 깊이: 2022-09-26까지만 확인. 그보다 이른 문제는 만들지 않는다.
- Yahoo 일봉과 TradingView 봉은 수정주가 기준이 다를 수 있다. 선택은 ATR 배수(비율)로만 하므로 영향이 작지만,
  Yahoo에만 있는 이상치 때문에 실제 TradingView에서는 덜 움직인 날이 섞일 수 있다.
- `doStep` 1회당 최대 1.5초 대기, 판 끝내기는 최대 600스텝(국장 하루 ≈ 390봉).

## 9. 맥북 콘솔 확인 스크립트

연습 전용 레이아웃에서 TradingView 차트 페이지의 DevTools 콘솔(기본 top 컨텍스트)에 붙여 넣는다.

```js
(async () => {
  const SYMBOL = "KRX:005930"
  const OPEN_MS = Date.UTC(2024, 7, 5, 0, 0) // 2024-08-05 09:00 KST
  const api = TradingViewApi
  const chart = api.activeChart()
  const v = (x) => (x && typeof x === "object" && "value" in x ? x.value() : x)
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
  const iso = (t) => new Date((t > 1e10 ? t : t * 1000)).toISOString()
  const last = () => {
    const b = chart.getSeries().data().bars()
    return b.valueAt((b.firstIndex?.() ?? 0) + b.size() - 1)
  }
  console.log("layoutName()", typeof api.layoutName === "function" ? api.layoutName() : "(함수 없음)",
    "| DOM", document.querySelector('[data-name="save-load-menu"]')?.textContent?.trim(),
    "| chartsCount", api.chartsCount?.())
  await chart.setSymbol(SYMBOL); await sleep(3000)
  await chart.setResolution("1"); await sleep(3000)
  console.log("symbol", chart.symbol(), "resolution", chart.resolution())
  const r = await api.replayApi()
  if (!v(r.isReplayStarted())) { await r.enterReplay(); await sleep(2000) }
  await r.selectDate(OPEN_MS); await sleep(3000)
  console.log("selectDate 뒤 currentDate", v(r.currentDate()), iso(v(r.currentDate())), "마지막 봉", last())
  for (let i = 1; i <= 5; i++) {
    await r.doStep(); await sleep(800)
    const b = last()
    console.log("step", i, "currentDate", iso(v(r.currentDate())), "봉", iso(b[0]), b)
  }
  const id = await chart.createShape({ time: last()[0], price: last()[4] },
    { shape: "horizontal_line", lock: true, disableSelection: true, disableSave: true, text: "test",
      overrides: { linecolor: "#7170ff", showLabel: true } })
  console.log("createShape id", id); await sleep(1500); await chart.removeEntity(id)
  await r.stopReplay()
  console.log("stopReplay 뒤 isReplayStarted", v(r.isReplayStarted()))
})()
```

기대값: `selectDate` 뒤 마지막 봉 = 2024-08-02 국장 마지막 1분봉, step 1 = `2024-08-05T00:00:00Z`(09:00 KST),
이후 1분씩. 봉은 `[초 epoch, 시가, 고가, 저가, 종가, 거래량]` 배열이어야 한다(확장이 이 형식을 가정).
