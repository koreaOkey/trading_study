# 리플레이 매매 연습 v2 (매매 연습 탭)

과거에 장중 크게 움직인 날(D0)을 TradingView Bar Replay로 띄워, 큰 흐름과 오늘 예상을 정하고
**매매 계획**(진입가 여러 개와 비중, 손절, 목표, 평가 기간)을 시가 전에 잠근 뒤, 판단 봉에서 분할 매수·매도하며
평가 기간이 끝날 때까지 진행하고, 리플레이로 공개된 실제 봉으로 **계획대로 했다면 몇 R이었는지**와
**실제로 몇 R이었는지**를 함께 채점받는다. 판단 저널(captures.jsonl)과 완전히 분리되어 있다.

## 0. v1 → v2 바뀐 점 (2026-12-07)

| v1 (12/4) | v2 |
|---|---|
| 핵심 가격 1~3개 | 없앰 → **매매 계획**(진입가 1~3개·각 비중, 손절 1개, 목표 0~2개·각 비중, 평가 기간) |
| 오늘 예상 = 추세 지속/반전/박스 (반전 = 큰 흐름과 반대 마감) | **오름/내림/박스 (오늘 시가 대비 종가)**. 큰 흐름과 같은 쪽인지(순방향/역방향/해당 없음)는 자동 표시·기록 |
| 포지션 한 번에 하나, 롱/숏 버튼·손절 필수 | **분할 체결**: 계획 진입가는 대기 지정가로 자동 체결 + 수동 매수·매도(25/50/100%), 일부 청산, 손절 이동(넓힘/좁힘 기록), 주문 취소 |
| D0 하루 | **D0 시가 ~ D(평가 기간-1) 종가**. 단타 평가 기간 = 당일(1) / 3거래일(3) |
| 판단 봉 1분 고정 | **스타일 프리셋**: 단타(판단 봉 1·5·15분, 큰 흐름 봉 4시간·1시간). 스윙은 자리만(준비 중) |
| 매매마다 R | **판 단위**: 1R = 계획 리스크, 계획 R vs 실제 R, 분할 평가, 진입가 반응, 무작위 비교 |
| 관망 없음 | **관망 판** 허용(큰 그림만 채점) |
| 확장이 손절·목표 실시간 판정 | **서버만** 체결 엔진(`practice_engine.py`). 확장은 공개된 봉과 사용자 의도만 보냄 |

맥북 Claude가 사용자 대신 정한 기본값(바꾸기 쉽게 `practice_models.py` 상수): 계획 진입가 자동 체결(`LIMIT_ENTRIES_AUTO_FILL`),
일부 청산 허용(`ALLOW_PARTIAL_EXIT`), 관망 판 허용(`ALLOW_WATCH_PLAN`), 최대 보유량 200%(`MAX_POSITION_UNITS`). 비용 없음.

## 1. 화면 흐름 (버튼)

1. **새 판**: "연습 전용 레이아웃" 체크 → 매매 종류(단타 / 스윙 준비 중) → 시장(국장·미장 / 국장 / 미장) → **[문제 받기]**.
2. **문제**: 종목·D0 날짜 표시 → **[차트 준비]** = `setSymbol` + 큰 흐름 봉으로 `setResolution` + `enterReplay` + `selectDate(D0 시가)`.
   화면 마지막 봉 = D0 전날 마지막 봉.
3. **1단계 · 큰 그림과 매매 계획** (시가 전에 잠금)
   - 큰 흐름 봉(4시간/1시간, 바꾸면 차트도 바뀜) · 판단 봉(1/5/15분) · 평가 기간(3거래일 이내 / 당일)
   - 큰 흐름 [상승][하락][박스] · 오늘 예상(시가 대비) [오름][내림][박스] → "큰 흐름과 방향: 순방향/역방향/해당 없음"
   - 매매 계획 [롱][숏][관망] → 진입가 1~3 + 비중%(합 100), 손절가, 목표가 1~2 + 비중%(합 ≤ 100), 이유 태그, 시나리오 한 줄
   - **[계획 잠금 → 매매 시작]**: 서버 시각·리플레이 시각 기록, 차트를 판단 봉으로 바꿈, 대기 주문·손절선을 차트에 그림
4. **2단계 · 매매** (D0 ~ 평가 기간 끝)
   - 현재 봉(D0/D1/D2 표시), 포지션(보유 %·평단·손절·실현 R·평가 R), 대기 주문 목록(각각 **[취소]**), 최근 체결
   - 진행: **[한 봉 ▶]** **[자동 ⏯]** **[이 장 끝까지]** **[다음 장 시작]** (빠른 진행 중 대기 주문·손절·목표는 공개된 봉으로 모두 처리되고 무결성 위반으로 보지 않음)
   - 주문: 비중 [25%][50%][100%] → **[매수]** **[매도]** (현재 판단 봉 종가), 새 손절가 → **[손절 이동]**, 이유 태그·자유 입력
   - 중간에 차트를 5·15·60분 등으로 바꿔 봐도 된다(리플레이 시각 유지 실측). 주문은 판단 봉일 때만.
   - **[판 끝내기]**: 평가 기간 끝까지 진행 → 차트를 1분으로 바꿔 D0~끝 1분봉을 읽어 올림 → 채점
5. **채점표** → **[새 문제]** / **[리플레이 끝내기]**

## 2. 스타일 프리셋 (`STYLE_PRESETS`, `GET /api/practice/styles`)

| 스타일 | 켜짐 | 판단 봉 | 큰 흐름 봉 | 채점 봉 | 평가 기간(거래일) |
|---|---|---|---|---|---|
| 단타 `scalp` | ✓ | 1·5·15분 | 4시간·1시간 | 1분 | 1, 3 (기본 3) |
| 스윙 `swing` | 준비 중 | 1시간·4시간·일봉 | (미정: D·W 자리) | 60분(자리) | 5·10·20 자리, 사용자 결정 대기 |

장투는 12/7 사용자 결정으로 없앴다. 판·계획에 `style`·`horizon_days`·`decision_resolution`·`context_resolution`이 기록되고
최대 보유·빠른 진행·무작위 비교·누적 통계가 이 값으로 계산된다(3일 하드코딩 없음). 통계는 style별로 나뉘고, 그 안에서
평가 기간·판단 봉·큰 흐름 봉별로도 나뉜다.

## 3. 문제 모음 v2

- 생성: `uv run --with yfinance --with pyarrow --with pyyaml python scripts/build_practice_bank.py` (`--refresh`로 Yahoo 다시 받기).
- 출력: `~/.local/share/tradingview-fractal-replay-journal/practice/problem_bank_v2.json` (`TRFJ_PRACTICE_BANK_PATH`). v1 파일 `problem_bank.json`은 남겨 둠.
- 선택 기준은 v1과 같다: 2022-09-26 이후, D0 일중 범위 ≥ 2.5×ATR20(그날 이전 20거래일), 시장·날짜당 주식 3·ETF 1, 국장 10시 개장일·미장 조기 폐장일 제외.
- v2 추가: **D1·D2 일봉이 있는 날만**(오늘 캔들은 D0·D1·D2 어디에도 쓰지 않음), D1·D2도 비정규 장이면 제외.
  문제마다 D0~D2 정규장 시각(`windows`, 공개)과 D1·D2 Yahoo 일봉 요약(`followups`, 채점용·비공개).
- 2026-12-07 생성: 대상 915 → 후보 국장 9,839·미장 5,574 → **국장 3,065(주식 2,843·ETF 222) · 미장 2,432(주식 2,278·ETF 154)**,
  D0 2022-09-26 ~ 2026-12-02, 1,064거래일.

## 4. 저장과 호환

- 세션: `<TRFJ_DATA_DIR>/practice/sessions/<id>.json`, `schema_version: practice_session.v2`, `evidence_origin: practice_replay`.
  공개된 봉도 같이 저장(`bars` = 1분 채점 봉, `live_bars` = 5·15분 판단 봉).
- captures.jsonl에는 쓰지 않는다 → bridge_journal이 LIVE_FORWARD로 올릴 경로 없음.
- **v1 기록**: 파일은 고치지 않는다. 읽을 때 `practice_session.v1`이면 legacy로 분류 — `GET` 410 `legacy_session_v1`,
  그 문제는 다시 출제하지 않음, 누적 통계에 `legacy_v1_sessions` 개수만. 12/7 현재 v1 판 1개(미장 TMC 2023-06-09, 계획 잠그기 전, `advanced_before_lock`).

### API (`/api/practice/*`, 쓰기는 베어러 토큰, 확장은 `practice-request` 메시지 하나로 이 경로만 중계)

| 메서드·경로 | 내용 |
|---|---|
| GET `/styles` | 스타일 프리셋 |
| GET `/bank?style=scalp` | 문제 수·기간·푼 문제 수 |
| POST `/sessions` `{market, style}` | 출제 (꺼진 스타일은 422 `style_not_available`) |
| GET `/sessions/{id}` | 판 보기 + 실시간 상태(`live`: 포지션·평단·대기 주문·체결·R) |
| POST `…/plan` | 계획 잠금 (`trend, today, side, entries[], stop, targets[], horizon_days, decision_resolution, context_resolution, tags, scenario, replay`) |
| POST `…/bars` `{resolution, bars}` | 공개된 봉 올리기(1분 = 채점 봉, 판단 봉 = 실시간용) → 엔진 재계산 |
| POST `…/intents` `{kind: buy\|sell\|cancel\|move_stop, fraction, order_id, stop, tags, note, replay}` | 사용자 의도 |
| POST `…/integrity` | 확장이 감지한 시각 이상 |
| POST `…/finish` `{resolution, bars}` | 채점 (1분봉 우선, 모자라면 판단 봉) |
| GET `/stats` | 누적(style별) |

## 5. 체결 엔진 (`src/fractal_journal/practice_engine.py`)

단위: 1.0 = 계획 전체 수량(진입 비중 합 100%). 포지션은 부호(+롱, −숏). 봉 하나마다 이 순서로 처리한다.

1. **대기 진입 지정가**(그 봉 전에 걸린 것): 롱은 저가가, 숏은 고가가 닿으면 지정가에 체결. 시가가 이미 지정가를 지나 있으면 **시가**(더 유리).
2. **손절(포지션 전체)**: 닿으면 전부 손절가에. 시가가 이미 손절가를 지나 있으면 **시가**(장 사이 갭이면 다음 장 시가 = 오버나잇 위험). 손절되면 대기 주문 전부 취소.
3. **목표**: 이 봉 **이전에** 들고 있던 수량에만(진입 봉에서 바로 목표로 나가는 공짜 왕복 방지). 닿으면 목표가, 갭이면 시가.
4. 이 봉에 기록된 **사용자 의도**: 수동 매수·매도 = 이 봉 종가(반대 방향 초과분은 0에서 멈춤), 주문 취소·손절 이동은 다음 봉부터.
5. **평가 기간 끝 봉**(D(평가 기간-1) 마지막 봉)에서 남은 포지션을 그 봉 종가로 정리.

한 봉이 손절과 목표를 둘 다 닿으면 **손절 먼저**. 판단 봉이 5·15분이면 의도는 그 판단 봉 안 **마지막 1분봉 종가**에 체결되고
(= 누른 판단 봉의 종가), 손절·목표·지정가는 1분 단위로 판정해 한 봉 안 순서 모호함을 줄인다. 1분봉을 못 받으면(리플레이가
1분 이력을 안 준 경우) 판단 봉으로 채점하고 `scored_on_<봉>_bars_stop_first` 경고를 남긴다. 미장은 정규장 봉만 쓴다(서버가 세션 시각으로 거름).

## 6. 채점 (`practice_scoring.py`)

- **1R** = |계획 평균 진입가(비중 가중) − 손절가| × 전체 수량 = 계획이 다 체결된 뒤 손절됐을 때 손실. 관망 판은 계획 R 없음
  (관망 중 수동 매매를 하면 첫 체결가와 그때 손절가 거리로 R 단위를 잡는다).
- **큰 그림**: ATR(가격) = 문제 ATR20% × D0 첫 1분봉 시가. 오늘 예상 = D0 종가 − 시가를 ATR로 나눈 값으로 판정(박스 = |이동| < 0.5 ATR).
  D1·D2는 Yahoo 일봉 종가 / D0 Yahoo 시가로 같은 판정 → **N일 결론**(D0~D2가 모두 예상 쪽이면 ✓).
- **계획 점수**: 계획만 기계적으로 따랐을 때(수동 의도 없이 같은 엔진) R.
- **실행 점수**: 실제 R, 계획 대비 차이, 계획 밖 체결 수(수동 체결), 주문 취소 수, 손절 넓힘·좁힘 수, 보유한 장 수, 오버나잇 여부.
  계획 준수 = 수동 체결·취소·손절 넓힘이 하나도 없음.
- **분할 평가**: 늘린 체결들의 평균 단가, 보유 구간(첫 진입~마지막 체결) 저점~고점 중 위치(롱 0 = 최저가), 1차 체결가에 전부 / 마지막 체결가에 전부 샀을 때 대비 평균 단가 개선(R).
- **계획 진입가 반응**: v1 핵심 가격 판정 재사용(0.25 ATR 안에 닿음, 다음 봉부터 0.5 ATR 반대로 벌어지면 반응, 그 전에 1분봉 종가가 0.25 ATR 넘어 마감하면 뚫림).
- **운 vs 판단**: 같은 계획 모양(시작 봉 시가 기준 진입가 간격·비중·손절폭·목표폭, 같은 평가 기간 마감)을 D0 무작위 시점 1,000번 → 계획 R·실제 R 백분위. 시드 = 세션 id(재채점해도 같음).
- **누적**(`GET /api/practice/stats`, 건너뜀 판 제외, style별): 실제 R·계획 R 그룹(판 수·승률·평균 R·합계 R) — 순방향/역방향/해당 없음,
  같은 장 청산/오버나잇, 평가 기간별, 판단 봉별, 큰 흐름 봉별, 보유 장 수별, 계획 준수/이탈, 태그별, 시장별, 날짜 유형별, 관망 판 수,
  D0 예상 정답률, N일 결론 유지율, 진입가 반응률, 운 백분위 평균.

## 7. 무결성 (건너뜀 판)

| 코드 | 감지 | 기준 |
|---|---|---|
| `advanced_before_lock` | 확장·서버 | 잠그기 전 리플레이 시각이 D0 시가 + 60초를 넘음 (selectDate 뒤 커서는 시가 −1초) |
| `time_went_backwards` | 확장·서버 | 매매 중 리플레이 시각이 줄어듦 |
| `time_jump_forward` | 확장 | 400ms 폴링 사이에 **현재 차트 봉 15개**를 넘게 앞으로 감. 장 사이를 넘어 다음 장 첫 15봉 안에 들어온 경우와 빠른 진행 버튼은 제외 |
| `symbol_changed` / `replay_stopped` | 확장 | 매매 중 종목이 바뀌거나 리플레이가 꺼짐 |
| `action_bar_missing` | 서버 | 의도를 기록한 봉이 채점 봉에 없음 |

## 8. 실기 확인 (2026-12-04, 맥북 Chrome · TradingView Premium)

§10 콘솔 스크립트로 확인한 사실:

- `getSeries().data().bars().valueAt(i)` = `[초 epoch, 시가, 고가, 저가, 종가, 거래량]` 배열.
- `replayApi().currentDate()` = 초 단위.
- `selectDate(2024-08-05T00:00Z)` 직후 마지막 봉 = 2024-08-02 06:30Z(국장 15:30 종가 봉), `doStep` 1회 = 2024-08-05 00:00Z(09:00 KST).
- `createShape`는 문자열 id를 돌려주고 `removeEntity`로 지워진다.
- `TradingViewApi.layoutName()`이 읽힌다. 연습 전용 레이아웃 '공부방 연습'(163AKOP4)을 만들어 둠.
- 리플레이 중 `setResolution`을 60 → 1D → 1로 바꿔도 리플레이 시각이 유지된다.
- 자동 재생 최고 속도 10x(100ms) = 400ms 폴링당 약 4봉 → `time_jump_forward` 기준(15분)에 오탐 없음.
- 미시험: 2창 레이아웃에서 `selectDate`가 두 창을 같이 움직이는지.


## 9. 미검증·주의

- 확장 v2 전체 흐름(계획 잠금→분할 체결→빠른 진행→판 끝내기)은 실기로 돌려 보지 않았다. 단위 테스트는 가짜 TradingViewApi와 서버 엔진으로만.
- 판 끝내기에서 차트를 1분으로 바꿨을 때 리플레이가 D0~D2 1분봉(국장 약 1,170개)을 모두 주는지 미확인. 못 주면 판단 봉으로 채점(손절 먼저).
- 자동 재생으로 3일을 1분봉으로 보면 오래 걸린다 — [이 장 끝까지]/[다음 장 시작]은 doStep 반복이라 국장 하루 약 390스텝(스텝당 최대 1.5초 대기).
- 2창 모드는 여전히 미시험.
- Yahoo 일봉과 TradingView 봉의 수정주가 기준이 다를 수 있다(선택·D1·D2 판정은 비율로만 씀).

## 10. 맥북 콘솔 확인 스크립트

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
