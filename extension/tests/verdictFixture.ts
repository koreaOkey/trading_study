import { verdictDetailSchema } from "../src/verdictPlan"
import type { VerdictDetail } from "../src/verdictPlan"

export const sampleDetail = (): VerdictDetail =>
  verdictDetailSchema.parse({
    row: { id: "005930", mk: "kr", name: "삼성전자", bar: "2026-12-07", summary: "데드크로스 국면 → 중립" },
    combined: { score: 0, direction: "neutral", scored_sectors: ["trend", "rs_theme"], conflict: false },
    verdicts: {
      trend: {
        as_of: "2026-12-07",
        direction: "neutral",
        evidence: [
          { n: 1, marks: [{ kind: "point", t: "2026-08-06", price: 259886, text: "데드크로스", pane: "price", tone: "down" }] },
          {
            n: 2,
            marks: [
              { kind: "hline", t: "2026-12-07", price: 236170, text: "SMA100 236,170", pane: "price", tone: "info" },
              { kind: "segment", t: "2026-11-23", price: 236000, t2: "2026-12-07", price2: 234000, text: "기울기", pane: "price", tone: "down" },
            ],
          },
        ],
      },
      sr: {
        as_of: "2026-12-07",
        evidence: [
          {
            n: 1,
            marks: [
              { kind: "hline", price: 236200, text: "저항 236,200", tone: "down" },
              { kind: "zone", t: null, price: 200000, t2: null, price2: 210000, text: "목표", tone: "up" },
              { kind: "point", t: "2026-12-01", price: 1, text: "보조창", pane: "rsi", tone: "up" },
            ],
          },
        ],
      },
      wave: {
        as_of: "2026-12-06",
        evidence: [{ n: 3, marks: [{ kind: "path", points: [["2026-07-16", 1], ["2026-07-22", 2], ["2026-08-01", 3]], text: "꼭지점", tone: "info" }] }],
      },
    },
  })
