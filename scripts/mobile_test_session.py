"""시험용 판 하나를 바로 만든다 (에뮬레이터·시뮬레이터 손 시험용).

    .venv/bin/python scripts/mobile_test_session.py --base http://127.0.0.1:18789 --market kr --phase trading

--phase issued   : 문제만 받음 (계획 단계)
--phase locked   : 롱 계획(진입 = 지금 값, 손절 −3%, 목표 +5%) 잠금, 첫 봉 전
--phase trading  : 잠금 + 한 봉 진행 (빠른 주문선으로 바로 매수·매도 가능)
토큰은 --token, 없으면 환경변수 TRFJ_SHARED_API_TOKEN, 없으면 저장소 .env 에서 읽는다.
열 주소를 찍는다: <base>/m/#token=<토큰>&s/<판 id> (토큰은 --show-token 일 때만 그대로 찍음).
"""

from __future__ import annotations

import argparse
import json
import os
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def env_token() -> str:
    tok = os.environ.get("TRFJ_SHARED_API_TOKEN", "")
    if tok:
        return tok
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text("utf-8").splitlines():
            if line.startswith("TRFJ_SHARED_API_TOKEN="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def call(base: str, token: str, method: str, path: str, body: object | None = None) -> dict:
    req = urllib.request.Request(
        f"{base}/api/practice/server{path}",
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310 (local backend)
        return json.loads(resp.read())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:18789")
    ap.add_argument("--token", default=None)
    ap.add_argument("--market", default="kr", choices=["kr", "us", "crypto", "any"])
    ap.add_argument("--style", default="scalp", choices=["scalp", "swing"])
    ap.add_argument("--phase", default="trading", choices=["issued", "locked", "trading"])
    ap.add_argument("--show-token", action="store_true")
    args = ap.parse_args()
    token = args.token or env_token()
    view = call(args.base, token, "POST", "/sessions", {"market": args.market, "style": args.style})
    sid = view["session"]["session_id"]
    if args.phase != "issued":
        res = "1" if args.style == "scalp" else "D"
        chart = call(args.base, token, "GET", f"/sessions/{sid}/chart?res={res}")
        close = chart["bars"][-1][4]
        plan = {
            "trend": "up",
            "today": "up",
            "side": "long",
            "entries": [{"price": close, "weight": 100}],
            "stop": round(close * 0.97, 6),
            "targets": [{"price": round(close * 1.05, 6), "weight": 100}],
        }
        call(args.base, token, "POST", f"/sessions/{sid}/plan", plan)
        if args.phase == "trading":
            call(args.base, token, "POST", f"/sessions/{sid}/step", {"n": 1})
    shown = token if args.show_token else "<토큰>"
    print(json.dumps({"session_id": sid, "phase": args.phase, "url": f"{args.base}/m/#token={shown}&s/{sid}"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
