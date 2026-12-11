"use strict";

// CLI 与看板共用解析器及公式，避免两套评分口径漂移。仅从 stdin 读取过程产物。
const fs = require("node:fs");
const app = require("../gui/dashboard/app.js");
const scoring = require("../gui/dashboard/scoring.js");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const records = app.parseMetrics(input.metrics);
const baseline = scoring.parseScoreBasis(input.metrics, true);
const starts = records.filter((r) => /^S[3-6]$/.test(r.stage)).map((r) => Date.parse(r.start)).filter(Number.isFinite);
const cutoff = Math.min(Date.parse(input.startedAt), ...starts);
if (baseline.valid && (!Number.isFinite(cutoff) || Date.parse(baseline.frozenAt) > cutoff)) {
  baseline.issues.push("基准未在实施前冻结");
  baseline.valid = false;
}
const result = scoring.scoreTask({
  records, scoreBasis: scoring.parseScoreBasis(input.metrics),
  rework: app.parseReworkEvents(input.metrics), lifecycle: input.lifecycle, delivery: input.delivery,
});
if (input.activeTimers?.length) {
  result.status = "NOT_AVAILABLE";
  result.score = null;
  result.reasons.push("仍有未结束的阶段计时，结束记录后重新核对");
}
process.stdout.write(JSON.stringify({ baseline, ...result }));
