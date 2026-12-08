// 채점 맨 위 한 줄 결론 (docs/mobile-replay.md §10 item 12).

import type { SessionScore } from "./types";

const r1 = (v: number) => `${Math.abs(v).toFixed(1)}R`;

export function headline(score: Pick<SessionScore, "execution" | "big_picture"> | null | undefined): string {
  if (!score) return "";
  const ex = score.execution;
  const parts: string[] = [];
  const actual = ex.actual_r;
  const diff = ex.diff_r;
  if (!ex.traded) parts.push(ex.plan_r != null && Math.abs(ex.plan_r) > 0.05 ? `체결 없음 · 계획대로였다면 ${ex.plan_r > 0 ? "+" : "−"}${r1(ex.plan_r)}` : "체결 없음");
  else if (diff == null) parts.push(`실제 ${actual != null && actual < 0 ? "−" : "+"}${r1(actual ?? 0)}`);
  else if (Math.abs(diff) < 0.05) parts.push(ex.adherent ? "계획대로 매매함" : "계획과 같은 결과");
  else {
    parts.push(`계획보다 ${r1(diff)} ${diff > 0 ? "잘함" : "못함"}`);
    if (!ex.adherent) {
      const a = actual ?? 0;
      parts.push(
        diff > 0
          ? a < 0
            ? "손댄 매매가 손실을 줄임"
            : "손댄 매매가 이익을 늘림"
          : a < 0
            ? "손댄 매매가 손실을 키움"
            : "손댄 매매가 이익을 줄임",
      );
    }
  }
  const d0 = score.big_picture.d0.correct;
  if (d0 != null) parts.push(`오늘 방향 예상은 ${d0 ? "맞음" : "틀림"}`);
  return parts.join(" · ");
}
