// 처음 쓸 때 세 장 안내 (§10 item 17). ⚙에서 다시 본다.

import { h } from "./dom";

const SEEN = "trfj.guide1";

const CARDS: [string, string, string][] = [
  ["⇅", "선을 끌어 주문", "현재가 바로 아래 빨간 '빠른 매수'를 위로 끌어 현재가를 넘기면 바로 매수, 바로 위 파란 '빠른 매도'를 아래로 끌어 넘기면 바로 매도(보유가 있으면 청산)입니다. 안 넘기고 놓으면 그 가격에 지정가. 다른 주문선(진입·목표·손절·지정가)도 끌어 가격을 바꿉니다. 놓기 전에 말풍선이 R과 결과를 알려 줍니다. 차트를 길게 누르면 십자선, 가격 축의 + 로 그 가격에 지정가·조건부를 겁니다."],
  ["▤", "아래 시트", "아래 시트를 위로 끌면 주문표·미체결 주문·포지션이 열립니다. [매수/롱][매도/숏]을 누르면 그 쪽 주문표가, 길게 누르면 비중(25~100%) 고르기가 뜹니다."],
  ["▶", "진행 버튼", "▶ 한 봉 · ⏯ 재생/멈춤(길게 누르면 배속) · ⏭ 다음 체결까지. 체결되면 멈추고 '되돌리기'가 3초 보입니다. 키보드: Space 한 봉, P 재생, B/S 주문표, F 다음 체결, Esc 닫기."],
];

export function guideSeen(): boolean {
  return localStorage.getItem(SEEN) === "1";
}

export function showGuide(): void {
  localStorage.setItem(SEEN, "1");
  let i = 0;
  const body = h("div", { class: "guide-card" });
  const dots = h("div", { class: "guide-dots" });
  const next = h("button", { type: "button", class: "btn pri" }, "다음");
  const close = () => back.remove();
  const draw = () => {
    const [icon, title, text] = CARDS[i]!;
    body.replaceChildren(h("div", { class: "guide-ic" }, icon), h("h3", {}, `${i + 1}/${CARDS.length} · ${title}`), h("p", {}, text));
    dots.replaceChildren(...CARDS.map((_, k) => h("span", { class: k === i ? "on" : "" })));
    next.textContent = i === CARDS.length - 1 ? "시작하기" : "다음";
  };
  next.addEventListener("click", () => (i === CARDS.length - 1 ? close() : (i++, draw())));
  const back = h(
    "div",
    { class: "modal-back guide" },
    h(
      "div",
      { class: "modal", role: "dialog", "aria-modal": "true", "aria-label": "사용 안내" },
      body,
      dots,
      h("div", { class: "modal-acts two" }, h("button", { type: "button", class: "btn", onclick: close }, "건너뛰기"), next),
    ),
  );
  draw();
  document.body.append(back);
}
