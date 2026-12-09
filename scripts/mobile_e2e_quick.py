"""공부방 모바일 끝까지 시험: 빠른 주문선(끌어서 매수·매도) + 오늘 아침 판 동작 재현.

새 판 → 계획 → 잠금 → (첫 봉 전 빠른 주문선) → 첫 봉 → 빠른 매수선 위로 끌어 바로 매수
→ 봉 진행(빠른 주문선이 현재가를 따라옴) → 빠른 매도선 아래로 끌어 청산 → 현재가 안 넘긴 지정가
→ 12/9 아침 판(91c14c3c…) 동작 재현(손절선 여러 번, 매도 지정가 여러 번, 포지션선 TP, 매도선 아래로 끌어 매도)
→ 끝내기·채점.  기기 × 시장마다 한 판. 콘솔 오류·가로 넘침을 센다.

실행 (저장소 맨 위에서):
    uv run --with playwright python scripts/mobile_e2e_quick.py --serve --out /tmp/e2e
    uv run --with playwright python scripts/mobile_e2e_quick.py --base http://127.0.0.1:18789 --token devtoken \
        --devices fold-folded --markets kr

--serve: 빈 임시 데이터 폴더로 백엔드를 띄웠다가 끝나면 끈다(봉 저장소는 설정값 그대로 읽기만).
화면은 mobile/dist를 쓰므로 먼저 `cd mobile && bun run build`.
Chromium: playwright 기본 또는 --exe 로 headless_shell 경로.
끝나면 결과 JSON을 <out>/result.json 에 쓰고, 실패가 있으면 종료 코드 1.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import re
import time
import traceback
from pathlib import Path
from typing import Any

from playwright.sync_api import Page, sync_playwright

ROOT = Path(__file__).resolve().parents[1]

# CSS 화면 크기 (안드로이드 Chrome / Safari 실측 근사)
DEVICES: dict[str, dict[str, Any]] = {
    # 갤럭시 Z 폴드 접힘(겉화면) · 펼침(안화면)
    "fold-folded": {"viewport": {"width": 412, "height": 915}, "scale": 2.625, "mobile": True, "touch": True},
    "fold-open": {"viewport": {"width": 884, "height": 1104}, "scale": 2.0, "mobile": True, "touch": True},
    # 아이패드 프로 11 세로
    "ipad-pro-11": {"viewport": {"width": 834, "height": 1194}, "scale": 2.0, "mobile": False, "touch": True},
    # Safari 엔진(WebKit): 아이폰 15 · 아이패드 에어 세로. Playwright WebKit은 터치 끌기를 못 보내서
    # 포인터는 마우스로 보낸다(포인터 캡처·pointerup 대상은 WebKit 동작 그대로). 화면·배치는 터치 기기.
    "iphone-webkit": {"viewport": {"width": 393, "height": 852}, "scale": 3.0, "mobile": True, "touch": True, "engine": "webkit", "finger": "mouse"},
    "ipad-webkit": {"viewport": {"width": 820, "height": 1180}, "scale": 2.0, "mobile": True, "touch": True, "engine": "webkit", "finger": "mouse"},
    # 맥북 마우스
    "macbook": {"viewport": {"width": 1440, "height": 900}, "scale": 2.0, "mobile": False, "touch": False},
}
MARKETS = {"kr": "국장", "us": "미장", "crypto": "코인"}

OVERFLOW_JS = """() => {
  const W = document.documentElement.clientWidth;
  const out = { scroll: document.documentElement.scrollWidth, width: W, bad: [] };
  // things that must stay on screen: order chips, the drag bubble, sheet buttons, toast
  for (const e of document.querySelectorAll('.handle:not([hidden]) .chip, .bubble:not([hidden]), .sheet-row button, #toast.show')) {
    const r = e.getBoundingClientRect();
    if (r.width > 0 && (r.right > W + 1 || r.left < -1)) out.bad.push(e.className + ' ' + Math.round(r.left) + '-' + Math.round(r.right));
  }
  return out;
}"""


class Finger:
    """One finger (CDP touch events, like Android Chrome) or the mouse."""

    def __init__(self, page: Page, touch: bool) -> None:
        self.page = page
        self.cdp = page.context.new_cdp_session(page) if touch else None

    def _touch(self, kind: str, pts: list[tuple[float, float]]) -> None:
        assert self.cdp is not None
        self.cdp.send(
            "Input.dispatchTouchEvent",
            {"type": kind, "touchPoints": [{"x": x, "y": y, "id": 0} for x, y in pts]},
        )

    def down(self, p: tuple[float, float]) -> None:
        if self.cdp:
            self._touch("touchStart", [p])
        else:
            self.page.mouse.move(*p)
            self.page.mouse.down()

    def move(self, a: tuple[float, float], b: tuple[float, float], steps: int = 14) -> None:
        for k in range(1, steps + 1):
            t = k / steps
            q = (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
            if self.cdp:
                self._touch("touchMove", [q])
            else:
                self.page.mouse.move(*q)
            time.sleep(0.016)

    def cancel(self) -> None:
        """Touch: the browser cancels the gesture (pointercancel). Mouse: let go where it started."""
        if self.cdp:
            self._touch("touchCancel", [])
        else:
            self.page.mouse.up()

    def up(self) -> None:
        if self.cdp:
            self._touch("touchEnd", [])
        else:
            self.page.mouse.up()


class Run:
    def __init__(self, page: Page, finger: Finger, out: Path, tag: str, token: str, shots: bool) -> None:
        self.page, self.f, self.out, self.tag, self.token, self.shots = page, finger, out, tag, token, shots
        self.n = 0
        self.checks: list[dict[str, Any]] = []
        self.files: list[str] = []
        self.overflow: list[Any] = []

    # ── helpers ──
    def check(self, name: str, ok: bool, detail: Any = None) -> None:
        self.checks.append({"name": name, "ok": bool(ok), "detail": detail})
        print(f"  [{'ok' if ok else 'FAIL'}] {self.tag} {name}" + (f" · {detail}" if detail is not None and not ok else ""), flush=True)

    def shot(self, name: str) -> None:
        o = self.page.evaluate(OVERFLOW_JS)
        if o["scroll"] > o["width"] + 1 or o["bad"]:
            self.overflow.append({"at": name, **o})
        if not self.shots:
            return
        self.n += 1
        path = self.out / f"{self.tag}-{self.n:02d}-{name}.png"
        self.page.screenshot(path=str(path))
        self.files.append(str(path))

    def session(self) -> dict[str, Any]:
        return self.page.evaluate(
            """async (t) => { const sid = (/[0-9a-f]{24}/.exec(location.hash) || [''])[0];
              const x = await fetch('/api/practice/server/sessions/' + sid, {headers: {Authorization: 'Bearer ' + t}});
              return (await x.json()).session }""",
            self.token,
        )

    def box(self, sel: str) -> dict[str, float]:
        loc = self.page.locator(sel).first
        loc.wait_for(state="visible", timeout=5000)
        b = loc.bounding_box()
        assert b is not None, sel
        return b

    def grip(self, sel: str) -> tuple[float, float]:
        """A point on the chip that is really on top (what a finger would press)."""
        b = self.box(sel)
        y = b["y"] + b["height"] / 2
        x = self.page.locator(sel).first.evaluate(
            """(chip) => { const r = chip.getBoundingClientRect(); const y = r.top + r.height / 2;
              for (let x = r.left + 8; x < r.right - 8; x += 6) {
                const hit = document.elementFromPoint(x, y);
                if (hit && chip.contains(hit) && !hit.closest('.x')) return x;
              }
              return null; }"""
        )
        if x is None:
            raise AssertionError(f"{sel}: chip is covered everywhere (a finger cannot reach it)")
        return (x, y)

    def current_y(self) -> float:
        """The current price sits halfway between the two 빠른 주문선 (±30px)."""
        return (self.grip(".handle.buy.quick .chip")[1] + self.grip(".handle.sell.quick .chip")[1]) / 2

    def drag_to(self, sel: str, y: float, shot: str | None = None, release: bool = True, probe: Any = None) -> str | None:
        a = self.grip(sel)
        b = (a[0], y)
        self.f.down(a)
        self.f.move(a, b)
        time.sleep(0.25)
        if probe:
            probe()
        bub = self.page.locator(".bubble")
        text = bub.inner_text() if bub.count() and bub.is_visible() else None
        if shot:
            self.shot(shot)
        if release:
            self.f.up()
            time.sleep(1.4)
        return text

    def top_at_chip(self, sel: str) -> bool:
        """Is the chip itself what a finger at its middle would press?"""
        return bool(self.page.locator(sel).first.evaluate(
            "(c) => { const r = c.getBoundingClientRect(); const h = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return !!h && c.contains(h); }"
        ))

    def peek(self, sel: str, dy: float) -> str | None:
        """Move a line a little (past the 12px touch slop, or nothing shows), read the bubble, put it back (no order)."""
        a = self.grip(sel)
        self.f.down(a)
        self.f.move(a, (a[0], a[1] + dy), steps=6)
        time.sleep(0.2)
        bub = self.page.locator(".bubble")
        text = bub.inner_text() if bub.count() and bub.is_visible() else None
        self.f.move((a[0], a[1] + dy), a, steps=6)
        time.sleep(0.1)
        self.f.cancel()
        time.sleep(0.6)
        return text

    def step(self, n: int = 1) -> None:
        for _ in range(n):
            self.page.locator(".sheet-row button.step1").click()
            time.sleep(0.9)

    def live(self) -> dict[str, Any]:
        return self.session()["live"]


def flow(r: Run, market: str) -> None:
    page = r.page
    page.get_by_role("button", name=MARKETS[market], exact=True).first.click()
    page.get_by_role("button", name="단타", exact=True).first.click()
    page.get_by_role("button", name="문제 받기", exact=True).first.click()
    time.sleep(1)
    if page.locator(".modal-back:not(.guide)").count():
        page.get_by_role("button", name="그냥 새 판").click()
    page.wait_for_selector(".chart canvas", timeout=60_000)
    time.sleep(1.2)
    if page.locator(".guide .modal").count():
        page.get_by_role("button", name="건너뛰기").click()
    r.shot("plan")
    # ── 계획: 큰 흐름·오늘 고르고 잠금 (가격은 미리 채워짐)
    secs = page.locator(".field .seg")
    secs.nth(0).get_by_role("button").nth(0).click()
    time.sleep(0.4)
    secs.nth(1).get_by_role("button").nth(0).click()
    time.sleep(1.0)
    r.check("계획 단계에는 빠른 주문선 없음", page.locator(".handle.quick").count() == 0)
    page.locator(".sheet-row button", has_text="매매 시작").click()
    page.wait_for_selector(".sheet-row button.step1", timeout=30_000)
    time.sleep(1.0)
    # ── 첫 봉 전: 선은 보이고, 넘겨 놓아도 지정가(첫 봉 시가에 체결)라고 말한다
    r.check("잠근 뒤 빠른 주문선 2개", page.locator(".handle.quick").count() == 2)
    pre = r.peek(".handle.buy.quick .chip", -60)
    r.check("첫 봉 전 말풍선 = 지정가·첫 봉 시가", pre is not None and "첫 봉 시가" in pre, pre)
    r.shot("locked-before-first-bar")
    r.step(1)
    live = r.live()
    start_fills, start_held = len(live["fills"]), live["position_units"]
    r.shot("first-bar")
    chips = page.locator(".handle.quick .chip").all_inner_texts()
    r.check("빠른 주문선 이름", any("빠른 매수" in c for c in chips) and any("빠른 매도" in c for c in chips), chips)

    # ── 1) 빠른 매수선을 위로 끌어 현재가를 넘김 → 바로 매수
    cy = r.current_y()
    on_top: list[bool] = []
    bub = r.drag_to(".handle.buy.quick .chip", cy - 28, shot="buy-drag-up", probe=lambda: on_top.append(r.top_at_chip(".handle.on .chip")))
    r.check("[mini 4] 끄는 빠른 매수 칩이 맨 위(빠른 매도 칩에 안 가림)", on_top == [True], on_top)
    r.check("매수 끌기 말풍선 '놓으면 지금 매수'", bub is not None and "놓으면 지금 매수" in bub, bub)
    s = r.session()
    live = s["live"]
    new = live["fills"][start_fills:]
    r.check(
        "위로 끌기 → 바로 매수 체결",
        len(new) == 1 and new[0]["units"] > 0 and new[0]["source"] == "manual" and live["position_units"] > start_held,
        {"fills": new, "held": live["position_units"]},
    )
    r.check("되돌리기 토스트", page.locator("#toast.show").count() == 1 and "되돌리기" in (page.locator("#toast").text_content() or ""))
    r.shot("bought")
    # [mini 1] 사라진 체결 토스트의 '되돌리기'가 눌리면 안 된다 (몇 분 전 체결이 취소됐었다)
    act = page.locator("#toast .toast-act")
    if act.count():
        ab = act.bounding_box()
        assert ab is not None
        spot = (ab["x"] + ab["width"] / 2, ab["y"] + ab["height"] / 2)
        time.sleep(3.6)
        under = page.evaluate("([x, y]) => { const h = document.elementFromPoint(x, y); return h ? (h.closest('#toast') ? 'toast' : h.tagName + '.' + h.className) : null; }", list(spot))
        r.check("[mini 1] 토스트 사라진 뒤 그 자리는 토스트가 아님", under != "toast", under)
        before = r.session()
        r.f.down(spot)
        r.f.up()
        time.sleep(1.2)
        after = r.session()
        r.check(
            "[mini 1] 사라진 '되돌리기' 자리를 탭해도 체결 그대로",
            len(after["intents"]) == len(before["intents"]) and len(after["live"]["fills"]) == len(before["live"]["fills"]),
            {"intents": [len(before["intents"]), len(after["intents"])]},
        )
        # 그 탭이 시간 단위 탭이었으면 판단 봉 단위로 돌려 놓는다
        if page.locator(".ovl .seg button.on").count():
            page.locator(".ovl .seg button", has_text="5분").first.click() if page.locator(".ovl .seg button", has_text="5분").count() else None
            time.sleep(1.0)
    else:
        r.check("[mini 1] 체결 토스트가 보였음", False)

    # ── 2) 봉 진행: 빠른 주문선이 현재가를 따라온다 (매수선은 아래, 매도선은 위)
    r.step(3)
    below = r.peek(".handle.buy.quick .chip", 16)
    above = r.peek(".handle.sell.quick .chip", -16)
    r.check("봉 진행 뒤 빠른 매수선은 현재가 아래", below is not None and "아래" in below, below)
    flat = r.live()["position_units"] == 0  # the stop or a target may have closed it meanwhile
    r.check(
        "봉 진행 뒤 빠른 매도선은 현재가 위 (보유 없으면 '체결되지 않습니다')",
        above is not None and ("위" in above if not flat else "보유가 없어" in above),
        above,
    )
    r.shot("after-steps")

    # ── 3) 빠른 매도선을 아래로 끌어 현재가를 넘김 → 보유 청산(슬라이더 비중만큼)
    if r.live()["position_units"] <= 0:
        r.drag_to(".handle.buy.quick .chip", r.current_y() - 28)
    live = r.live()
    held0, n0 = live["position_units"], len(live["fills"])
    cy = r.current_y()
    bub = r.drag_to(".handle.sell.quick .chip", cy + 28, shot="sell-drag-down")
    r.check("매도 끌기 말풍선 '놓으면 지금 매도 … (청산)'", bub is not None and "놓으면 지금 매도" in bub and "청산" in bub, bub)
    live = r.live()
    new = live["fills"][n0:]
    r.check(
        "아래로 끌기 → 바로 매도(청산)",
        len(new) == 1 and new[0]["units"] < 0 and live["position_units"] < held0 and live["position_units"] >= 0,
        {"fills": new, "held": [held0, live["position_units"]]},
    )
    r.shot("sold")

    # ── [mini 3] 살짝 미끄러진 탭(터치 9px, 마우스 3px)은 아무 일 없음
    live = r.live()
    i0 = len(r.session()["intents"])
    a = r.grip(".handle.buy.quick .chip")
    slip = 9 if r.f.cdp else 3
    r.f.down(a)
    r.f.move(a, (a[0], a[1] + slip), steps=3)
    r.f.up()
    time.sleep(1.0)
    r.check(f"[mini 3] {slip}px 미끄러진 탭 = 주문 없음", len(r.session()["intents"]) == i0, r.session()["intents"][i0:])

    # ── 4) 현재가를 안 넘기고 놓음 → 그 가격 지정가로 남음
    live = r.live()
    n0, pend0 = len(live["fills"]), {o["order_id"] for o in live["pending"]}
    cy = r.current_y()
    bub = r.drag_to(".handle.buy.quick .chip", cy + 90, shot="limit-drag")
    r.check("지정가 말풍선", bub is not None and "지정가 매수" in bub, bub)
    live = r.live()
    added = [o for o in live["pending"] if o["order_id"] not in pend0]
    r.check(
        "현재가 안 넘김 → 지정가로 남음",
        len(live["fills"]) == n0 and len(added) == 1 and added[0]["units"] > 0 and added[0]["price"] < live["last_close"],
        {"added": added, "close": live["last_close"]},
    )
    r.check("지정가 선 생김", page.locator(".handle.buy:not(.quick) .chip", has_text="지정가").count() >= 1)
    toast_text = page.locator("#toast").text_content() or ""
    r.check("[mini 3] 끌어서 건 지정가는 '걸림 · 취소' 토스트", page.locator("#toast.show").count() == 1 and "걸림" in toast_text and "취소" in toast_text, toast_text)
    r.shot("limit-resting")
    if page.locator("#toast.show .toast-act").count():
        page.locator("#toast.show .toast-act").click()
        time.sleep(1.2)
        gone = [o for o in r.live()["pending"] if added and o["order_id"] == added[0]["order_id"]]
        r.check("[mini 3] 토스트 '취소' → 그 지정가 취소", not gone, gone)
        r.drag_to(".handle.buy.quick .chip", r.current_y() + 90)  # 몰림 검사용으로 다시 건다
    if r.live()["position_units"] <= 0:  # 포지션 칩도 몰리게 (보유가 있어야 보인다)
        r.drag_to(".handle.buy.quick .chip", r.current_y() - 28)
    # [mini 2] 지정가 칩이 생겨 몰려도 모든 주문선 칩이 손가락으로 잡힌다 (일봉으로 더 몰리게)
    covered = []
    under_tools: list[Any] = []
    for res_name in ("일", None):
        if res_name and page.locator(".ovl .seg button", has_text=res_name).count():
            page.locator(".ovl .seg button", has_text=res_name).first.click()
            time.sleep(1.5)
        chips = page.locator(".handle:not([hidden]) .chip")
        for i in range(chips.count()):
            ok = chips.nth(i).evaluate(
                """(c) => { const r = c.getBoundingClientRect(); const y = r.top + r.height / 2;
                  for (let x = r.left + 4; x < r.right - 4; x += 4) { const h = document.elementFromPoint(x, y); if (h && c.contains(h) && !h.closest('.x')) return true; }
                  return false; }"""
            )
            if not ok:
                covered.append((res_name or "판단 봉", chips.nth(i).inner_text().replace("\n", " ")))
        under_tools += page.evaluate(
            """() => { const out = []; const bs = [...document.querySelectorAll('.charttools > button, .ovl .seg')].map((b) => b.getBoundingClientRect()).filter((r) => r.width);
              for (const c of document.querySelectorAll('.handle:not([hidden]) .chip')) { const r = c.getBoundingClientRect();
                for (const b of bs) if (r.left < b.right && r.right > b.left && r.top < b.bottom && r.bottom > b.top) out.push(c.innerText.replace(/\\n/g, ' ')); }
              return out; }"""
        )
        if res_name:
            r.shot("crowded-daily")
            # [iOS A] 비켜 놓인 칩(.handle.off)을 움직이지 않고 탭 → 끌기 상태가 남으면 안 된다
            # (Safari: 칩이 선 높이로 돌아가 손가락 밑에서 사라지고 pointerup이 캔버스로 가서 .on·말풍선이 남았다)
            off = page.locator(".handle.off:not([hidden]) .chip")
            tapped = None
            if off.count():
                i0 = len(r.session()["intents"])
                box = off.first.bounding_box()
                assert box is not None
                spot = (box["x"] + 12, box["y"] + box["height"] / 2)
                tapped = off.first.inner_text().replace("\n", " ")
                r.f.down(spot)
                time.sleep(0.3)
                r.f.up()
                time.sleep(0.6)
                state = page.evaluate("() => ({ on: document.querySelectorAll('.handle.on').length, bubble: !document.querySelector('.bubble') || document.querySelector('.bubble').hidden, dragging: window.__trfjView.dragging, scroll: !!window.__trfjChart.options().handleScroll })")
                r.check("[iOS A] 비켜 놓인 칩 탭 뒤 끌기 상태 풀림(.on 없음·말풍선 숨김·차트 끌기 돌아옴)", state["on"] == 0 and state["bubble"] and not state["dragging"] and state["scroll"], {"chip": tapped, **state})
                r.check("[iOS A] 비켜 놓인 칩 탭 = 주문 없음", len(r.session()["intents"]) == i0)
                # Safari 터치처럼: pointerdown은 칩에, pointerup은 그 순간 손가락 밑 요소(옛 빌드는 칩이
                # 선으로 돌아가 캔버스)로 보낸다. 어느 엔진에서도 같은 길을 재현한다.
                if page.locator(".handle.off:not([hidden]) .chip").count():
                    state = page.locator(".handle.off:not([hidden]) .chip").first.evaluate(
                        """async (chip) => {
                          const r = chip.getBoundingClientRect(); const x = r.left + 12, y = r.top + r.height / 2;
                          const o = { pointerId: 77, pointerType: 'touch', isPrimary: true, clientX: x, clientY: y, bubbles: true, cancelable: true, composed: true };
                          chip.dispatchEvent(new PointerEvent('pointerdown', o));
                          await new Promise((k) => requestAnimationFrame(() => requestAnimationFrame(k)));
                          const under = document.elementFromPoint(x, y);
                          (under || document.body).dispatchEvent(new PointerEvent('pointerup', o));
                          await new Promise((k) => requestAnimationFrame(() => requestAnimationFrame(k)));
                          return { under: under ? under.tagName + (chip.contains(under) ? '(칩)' : '') : null,
                            on: document.querySelectorAll('.handle.on').length, dragging: window.__trfjView.dragging,
                            bubble: !document.querySelector('.bubble') || document.querySelector('.bubble').hidden,
                            scroll: !!window.__trfjChart.options().handleScroll };
                        }"""
                    )
                    r.check("[iOS A] Safari식 pointerup(손가락 밑 요소)에도 끌기 끝남", state["on"] == 0 and not state["dragging"] and state["bubble"] and state["scroll"], state)
                    r.check("[iOS A] 누른 칩이 손가락 밑에 그대로", "(칩)" in str(state["under"]), state["under"])
            r.checks.append({"name": "[iOS A] 비켜 놓인 칩 있음(정보)", "ok": True, "detail": tapped})
            if page.locator(".handle.pos .chip").count():
                bub = r.peek(".handle.pos .chip", -24)
                r.check("[mini 2] 몰린 곳에서 포지션 칩을 잡으면 포지션선이 잡힘", bub is not None and any(k in bub for k in ("익절", "(SL)", "손절은 현재가")), bub)
            else:
                r.check("[mini 2] 몰림 검사에 포지션 칩이 있음", False)
            for label in ("5분", "1분"):
                if page.locator(".ovl .seg button", has_text=label).count():
                    page.locator(".ovl .seg button", has_text=label).first.click()
                    time.sleep(1.5)
                    break
    r.check("[mini 2] 가려져 못 잡는 칩 없음", not covered, covered)
    r.check("[mini C] 차트 위 버튼 줄 밑에 들어간 칩 없음", not under_tools, under_tools)
    # 토스트 '취소'로 방금 건 지정가를 거둔다 (안 보이면 칩 ×)
    mine = page.locator(".handle.buy:not(.quick) .chip", has_text="지정가")
    if mine.count():
        mine.first.locator(".x").click()
        time.sleep(1.2)

    # ── 5) 12/9 아침 판 재현: 롱 보유 → 손절선 여러 번 → 위에 매도 지정가 → 여러 번 옮김 → 포지션선 TP → 아래로 끌어 매도
    if r.live()["position_units"] <= 0:
        r.drag_to(".handle.buy.quick .chip", r.current_y() - 28)
    live = r.live()
    r.check("재현: 롱 보유", live["position_units"] > 0, live["position_units"])
    cur = live["last_close"]
    stops = []
    for dy in (60, -30, 90, -600):  # 넓힘·좁힘·넓힘·현재가 너머까지(막혀야 함) — 호가 단위가 커도 값이 바뀌게 크게
        sb = r.grip(".handle.stop .chip")
        r.drag_to(".handle.stop .chip", sb[1] + dy)
        stops.append(r.live()["stop"])
    live = r.live()
    r.check("재현: 손절 4번 옮김(현재가 너머로 못 감)", len(set(stops)) >= 3 and live["stop"] < live["last_close"] and live["position_units"] > 0, {"stops": stops, "close": live["last_close"]})
    r.shot("replay-stops")
    pend0 = {o["order_id"] for o in live["pending"]}
    cy = r.current_y()
    bub = r.drag_to(".handle.sell.quick .chip", cy - 110)
    live = r.live()
    added = [o for o in live["pending"] if o["order_id"] not in pend0]
    r.check("재현: 위에 매도 지정가(청산) 걸기", len(added) == 1 and added[0]["units"] < 0 and added[0]["kind"] == "target", {"added": added, "bubble": bub})
    exit_sel = ".handle.sell:not(.quick) .chip:has-text('청산')"
    seen = []
    for dy in (-60, -20, 50, 20):  # 아침 판처럼 위에서 여러 번 옮김 (현재가는 안 넘김)
        y = r.grip(exit_sel)[1] + dy
        y = min(y, r.current_y() - 20)
        r.drag_to(exit_sel, y)
        lim = [o for o in r.live()["pending"] if o["order_id"] == added[0]["order_id"]] if added else []
        seen.append(lim[0]["price"] if lim else None)
    live = r.live()
    r.check("재현: 매도 지정가 여러 번 옮김(체결 없음)", None not in seen and len(set(seen)) >= 3 and all(p > live["last_close"] for p in seen), {"prices": seen, "close": live["last_close"]})
    r.shot("replay-sell-limit")
    # 포지션선을 이익 쪽으로 끌면 TP(첫 목표를 옮김). 현재가 아래 익절이면 '바로 체결'이라고 말해야 한다
    if page.locator(".handle.pos .chip").count():
        live = r.live()
        pb = r.grip(".handle.pos .chip")
        cy = r.current_y()
        # a tap on the position line (no movement) must do nothing
        n0, i0 = len(live["fills"]), len(r.session()["intents"])
        r.f.down(pb)
        r.f.move(pb, (pb[0] + 2, pb[1] + 2), steps=2)
        r.f.up()
        time.sleep(1.0)
        s = r.session()
        r.check("포지션선 탭(안 움직임) = 아무 일 없음", len(s["intents"]) == i0 and len(s["live"]["fills"]) == n0, s["intents"][i0:])
        # [mini B] 가로로만 끈 선(차트를 옮기려던 손가락)은 아무 일 없음: 포지션선이 반올림 가격으로 가서
        # 전량 청산·손절 이동이 됐었다. 모든 주문선 칩에 대해 본다.
        moved_any = []
        shown_any = []
        # [mini F] 누르기만·가로 끌기(세로 여유 안) 동안은 말풍선·반올림 가격·칩 테두리가 나오지 않는다
        f_js = """(sel) => { const c = document.querySelector(sel); const b = document.querySelector('.bubble');
            return { text: c ? c.textContent : null, on: !!(c && c.closest('.handle.on')), bubble: !!(b && !b.hidden) }; }"""
        for sel in (".handle.pos .chip", ".handle.stop .chip", ".handle.buy:not(.quick) .chip", ".handle.sell:not(.quick) .chip"):
            if not page.locator(sel).count():
                continue
            a = r.grip(sel)
            i1, n1, u1 = len(r.session()["intents"]), len(r.live()["fills"]), r.live()["position_units"]
            before = page.evaluate(f_js, sel)
            r.f.down(a)
            time.sleep(0.3)
            pressed = page.evaluate(f_js, sel)
            r.f.move(a, (max(8, a[0] - 90), a[1] + (9 if r.f.cdp else 3)), steps=8)
            side = page.evaluate(f_js, sel)
            for label, st in (("press", pressed), ("sideways", side)):
                if st["bubble"] or st["on"] or st["text"] != before["text"]:
                    shown_any.append({"sel": sel, "at": label, "before": before["text"], "now": st})
            r.f.up()
            time.sleep(1.0)
            s2 = r.session()
            if len(s2["intents"]) != i1 or len(s2["live"]["fills"]) != n1 or s2["live"]["position_units"] != u1:
                moved_any.append({"sel": sel, "intents": s2["intents"][i1:]})
        r.check("[mini B] 가로로만 끈 주문선 = 아무 일 없음(포지션·손절·지정가)", not moved_any, moved_any)
        r.check("[mini F] 누르기·가로 끌기 동안 말풍선·가격 미리보기·칩 표시 그대로", not shown_any, shown_any)
        # 아래로 끌었다가 제자리로 돌아와 놓기 = 아무 일 없음
        a = r.grip(".handle.pos .chip")
        i1, n1 = len(r.session()["intents"]), len(r.live()["fills"])
        r.f.down(a)
        r.f.move(a, (a[0], a[1] + 40), steps=6)
        r.f.move((a[0], a[1] + 40), (a[0], a[1] + 1), steps=6)
        r.f.up()
        time.sleep(1.0)
        s2 = r.session()
        r.check("[mini B] 끌었다 제자리에 놓은 포지션선 = 아무 일 없음", len(s2["intents"]) == i1 and len(s2["live"]["fills"]) == n1, s2["intents"][i1:])
        live = r.live()
        n0 = len(live["fills"])
        bub = r.drag_to(".handle.pos .chip", min(cy, pb[1]) - 70)
        live = r.live()
        tps = [o for o in live["pending"] if o["kind"] == "target"]
        r.check(
            "재현: 포지션선 현재가 위로 = 익절(TP) 지정가(체결 없음)",
            bub is not None and "익절(TP) 지정가" in bub and len(live["fills"]) == n0 and any(o["price"] > live["last_close"] for o in tps),
            {"bubble": bub, "targets": tps},
        )
    # 매도 지정가를 아래로 끌어 현재가를 넘김 → 바로 매도 (아침에 사용자가 하려던 것)
    live = r.live()
    held0, n0 = live["position_units"], len(live["fills"])
    if page.locator(exit_sel).count():
        cy = r.current_y()
        bub = r.drag_to(exit_sel, cy + 30, shot="replay-sell-limit-down")
        live = r.live()
        new = live["fills"][n0:]
        r.check("재현: 매도 지정가 아래로 끌기 → 바로 매도", len(new) == 1 and new[0]["units"] < 0 and live["position_units"] < held0, {"bubble": bub, "fills": new})
    else:
        # 포지션선 TP가 그 지정가를 옮겨 갔으면 빠른 매도선으로 판다
        cy = r.current_y()
        r.drag_to(".handle.sell.quick .chip", cy + 28)
        live = r.live()
        r.check("재현: 빠른 매도선으로 매도", len(live["fills"]) == n0 + 1 and live["position_units"] < held0)
    r.shot("replay-done")

    # ── [mini E] ▶ 두 번 빨리: 두 번째 탭이 누르는 사이 단추가 다시 그려져도(첫 봉 응답) 빠지지 않는다
    c0 = r.session()["cursor_s"]
    btn = page.locator(".sheet-row button.step1")
    bb = btn.bounding_box()
    assert bb is not None
    spot = (bb["x"] + bb["width"] / 2, bb["y"] + bb["height"] / 2)
    r.f.down(spot)
    r.f.up()
    r.f.down(spot)
    time.sleep(1.0)  # 첫 탭의 응답으로 단추가 다시 그려지는 동안 누르고 있음
    r.f.up()
    time.sleep(1.2)
    c1 = r.session()["cursor_s"]
    c2_ok = c1 > c0
    page.locator(".sheet-row button.step1").click()
    time.sleep(1.0)
    c2 = r.session()["cursor_s"]
    r.check("[mini E] ▶ 빠른 두 번 = 두 봉 (다시 그려지는 동안 뗀 탭도 먹음)", c2_ok and (c1 - c0) >= 2 * (c2 - c1) * 0.99, {"two_taps": c1 - c0, "one_tap": c2 - c1})

    # ── 6) 끝내기·채점
    r.step(2)
    if page.locator(".grab").is_visible():
        page.locator(".grab").click()
        time.sleep(0.4)
    page.once("dialog", lambda d: d.accept())
    page.get_by_role("button", name="판 끝내기 · 채점").click()
    page.wait_for_selector("text=계획대로", timeout=60_000)
    time.sleep(1.0)
    s = r.session()
    r.check("끝내기 → 채점", s["phase"] == "finished" and s.get("score") is not None)
    r.check("끝난 판에는 빠른 주문선 없음", page.locator(".handle.quick").count() == 0)
    # [mini D] 이미 열린 탭에서 #token=…&s/… 링크를 다시 열면(해시만 바뀜) 주소창에서 토큰이 빠져야 한다
    sid = m.group(0) if (m := re.search(r"[0-9a-f]{24}", page.url)) else ""
    page.evaluate("([t, sid]) => { location.hash = '#token=' + encodeURIComponent(t) + '&s/' + sid; }", [r.token, sid])
    time.sleep(1.2)
    href = page.evaluate("() => location.href")  # page.url은 replaceState를 늦게 따라온다
    r.check("[mini D] 해시로 다시 연 토큰은 주소창에서 지워짐", "token=" not in href and sid in href, href.replace(r.token, "<토큰>"))
    r.shot("score")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base")
    ap.add_argument("--token", default="devtoken")
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--out", default=str(Path(tempfile.gettempdir()) / "mobile-e2e-quick"))
    ap.add_argument("--devices", default=",".join(DEVICES))
    ap.add_argument("--markets", default=",".join(MARKETS))
    ap.add_argument("--exe", default=None, help="Chromium executable (default: playwright's)")
    ap.add_argument("--shots", default="fold-folded", help="devices to screenshot every step ('all')")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    server = None
    base = args.base
    if args.serve:
        data = Path(tempfile.mkdtemp(prefix="e2e-data-"))
        port = free_port()
        env = os.environ | {
            "TRFJ_DATA_DIR": str(data),
            "TRFJ_STORAGE_DIR": str(data / "storage"),
            "TRFJ_SCREENSHOT_DIR": str(data / "storage" / "screenshots"),
            "TRFJ_SHARED_API_TOKEN": args.token,
        }
        uvicorn = ROOT / ".venv" / "bin" / "uvicorn"
        server = subprocess.Popen(
            [str(uvicorn), "fractal_journal.main:app", "--host", "127.0.0.1", "--port", str(port)],
            cwd=ROOT, env=env, stdout=open(out / "server.log", "w"), stderr=subprocess.STDOUT,
        )
        base = f"http://127.0.0.1:{port}"
        for _ in range(60):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
                break
            except OSError:
                time.sleep(0.5)
    assert base, "--base or --serve"
    results: list[dict[str, Any]] = []
    try:
        with sync_playwright() as p:
            browsers: dict[str, Any] = {}

            def engine(name: str) -> Any:
                if name not in browsers:
                    if name == "webkit":
                        browsers[name] = p.webkit.launch()
                    else:
                        browsers[name] = p.chromium.launch(executable_path=args.exe) if args.exe else p.chromium.launch()
                return browsers[name]

            for dev in args.devices.split(","):
                spec = DEVICES[dev]
                browser = engine(spec.get("engine", "chromium"))
                for market in args.markets.split(","):
                    tag = f"{dev}-{market}"
                    print(f"== {tag}", flush=True)
                    ctx = browser.new_context(
                        viewport=spec["viewport"], device_scale_factor=spec["scale"], is_mobile=spec["mobile"],
                        has_touch=spec["touch"], color_scheme="dark", locale="ko-KR",
                    )
                    page = ctx.new_page()
                    errors: list[str] = []
                    page.on("console", lambda m, e=errors: m.type == "error" and e.append(m.text))
                    page.on("pageerror", lambda x, e=errors: e.append(str(x)))
                    page.goto(f"{base}/m/#token={args.token}")
                    page.wait_for_selector("text=새 판")
                    # 첫 안내는 본 것으로, 자동 끝내기는 꺼서 끝내기 버튼까지 간다
                    page.evaluate("localStorage.setItem('trfj.guide1', '1'); localStorage.setItem('trfj.prefs', JSON.stringify({autoFinish: false, speed: 'normal'}))")
                    page.reload()
                    page.wait_for_selector("text=새 판")
                    r = Run(page, Finger(page, spec["touch"] and spec.get("finger") != "mouse"), out, tag, args.token, args.shots == "all" or dev in args.shots.split(","))
                    crashed = None
                    try:
                        flow(r, market)
                    except Exception as exc:  # noqa: BLE001
                        crashed = "".join(traceback.format_exception_only(exc)).strip()
                        traceback.print_exc()
                        try:
                            path = out / f"{tag}-crash.png"
                            page.screenshot(path=str(path))
                            r.files.append(str(path))
                        except Exception:  # noqa: BLE001
                            pass
                    failed = [c for c in r.checks if not c["ok"]]
                    results.append({
                        "tag": tag, "ok": not failed and not crashed and not errors and not r.overflow,
                        "checks": r.checks, "crash": crashed, "console_errors": errors,
                        "overflow": r.overflow, "screens": r.files,
                    })
                    print(f"-- {tag}: {len(r.checks) - len(failed)}/{len(r.checks)} ok, console {len(errors)}, overflow {len(r.overflow)}{', CRASH ' + crashed if crashed else ''}", flush=True)
                    ctx.close()
            for b in browsers.values():
                b.close()
    finally:
        if server:
            server.terminate()
            server.wait(timeout=10)
    (out / "result.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), "utf-8")
    bad = [x["tag"] for x in results if not x["ok"]]
    print("RESULT", "all ok" if not bad else f"failed: {bad}", f"({len(results)} runs) → {out / 'result.json'}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
