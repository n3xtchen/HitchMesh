import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import {
  parseReviewSummary,
  parseFinalMeta,
  checkArtifactWarnings,
  classifyBlockedKind,
  buildTaskModel,
  shortNodeLabel,
  formatRoundRangeLabel,
  computeNarrowStepperItems,
  buildWideFlowBlocks,
  findOtherAlertNode,
  readCompatLabel,
  isRunDirUnderFolder,
  PROJECT_RUNS_DIRNAME,
  RUNS_DIR_NAMES,
} from "./parser.js";

test("compat helpers prefer hm.* labels and .hm-runs while falling back to hc.* and .hc-runs", () => {
  assert.equal(PROJECT_RUNS_DIRNAME, ".hm-runs");
  assert.deepEqual(RUNS_DIR_NAMES, [".hm-runs", ".hc-runs", ".hc-run"]);
  assert.equal(readCompatLabel({ "hm.task": "new-t", "hc.task": "old-t" }, "hm.task"), "new-t");
  assert.equal(readCompatLabel({ "hc.task": "old-t" }, "hm.task"), "old-t");
  assert.equal(readCompatLabel({ "hc.role": "review" }, "hm.role"), "review");
  assert.equal(isRunDirUnderFolder("/repo/.hm-runs/t1", "/repo"), true);
  assert.equal(isRunDirUnderFolder("/repo/.hc-runs/t1", "/repo"), true);
  assert.equal(isRunDirUnderFolder("/repo/.hc-run/t1", "/repo"), true);
  assert.equal(isRunDirUnderFolder("/other/.hm-runs/t1", "/repo"), false);
});

test("buildTaskModel supports new hm.* labels alongside legacy hc.* labels", () => {
  const model = buildTaskModel({
    taskId: "new-task",
    runDir: "/repo/.hm-runs/new-task",
    fileNames: ["task.md", "dev-prompt-r1.md", "dev-r1.md"],
    contents: {
      "task.md": "# New",
      "dev-prompt-r1.md": "build",
      "dev-r1.md": "done",
    },
    liveTerminals: [
      {
        state: "live",
        address: "t-hm-dev",
        status: "working",
        labels: { "hm.task": "new-task", "hm.role": "dev" },
      },
      {
        state: "live",
        address: "t-hm-worker",
        status: "idle",
        labels: { "hm.task": "new-task", "hm.role": "worker", "hm.worker": "b" },
      },
    ],
  });
  const devNode = model.flow.nodes.find((n) => n.task_id === "dev-r1");
  assert.equal(devNode?.terminalId, "t-hm-dev");
  const workerActor = model.actors.find((a) => a.id === "worker-b");
  assert.equal(workerActor?.terminalId, "t-hm-worker");
});

test("parseReviewSummary extracts verdict and P0/P1/P2 counts across formats", () => {
  const failMd = [
    "# Review Report Round 1",
    "- 结论: CHANGES_REQUESTED（0项P0 / 2项P1 / 1项P2）",
    "### [P1-1] Missing check",
  ].join("\n");
  assert.deepEqual(parseReviewSummary(failMd), {
    verdict: "CHANGES_REQUESTED",
    p0: 0,
    p1: 2,
    p2: 1,
  });

  const passMd = "Verdict: PASS\nAll checks passed.";
  assert.deepEqual(parseReviewSummary(passMd), {
    verdict: "PASS",
    p0: 0,
    p1: 0,
    p2: 0,
  });

  const headingFallbackMd = [
    "Verdict: FAIL",
    "### P0-1 Critical issue",
    "### P2-1 Minor cleanup",
    "### P2-2 Another cleanup",
  ].join("\n");
  assert.deepEqual(parseReviewSummary(headingFallbackMd), {
    verdict: "FAIL",
    p0: 1,
    p1: 0,
    p2: 2,
  });

  const nextLineSummaryMd = [
    "结论: CHANGES_REQUESTED",
    "存在 3 项 P0 阻断项与 5 项 P1 主要缺陷，另有 2 项 P2 改进建议。",
  ].join("\n");
  assert.deepEqual(parseReviewSummary(nextLineSummaryMd), {
    verdict: "CHANGES_REQUESTED",
    p0: 3,
    p1: 5,
    p2: 2,
  });
});

test("parseFinalMeta parses retro_recommended and reason", () => {
  const md = [
    "# Final Summary",
    "- status: PASS",
    "- retro_recommended: yes",
    "- reason: 多轮返修暴露了沙盒权限问题",
  ].join("\n");
  assert.deepEqual(parseFinalMeta(md), {
    retroRecommended: true,
    retroReason: "多轮返修暴露了沙盒权限问题",
  });
});

test("checkArtifactWarnings reports missing prompt files paired with round reports", () => {
  const warnings = checkArtifactWarnings([
    "dev-prompt-r1.md",
    "dev-r1.md",
    "review-r1.md",
    "dev-r2.md",
  ]);
  assert.deepEqual(warnings, [
    "missing review-prompt-r1.md for review-r1.md",
    "missing dev-prompt-r2.md for dev-r2.md",
  ]);
});

test("classifyBlockedKind distinguishes auth, permission, and other", () => {
  assert.equal(
    classifyBlockedKind({ status: "blocked", report: { reason: "OAuth login required" } }),
    "auth"
  );
  assert.equal(
    classifyBlockedKind({ status: "blocked", report: { msg: "Waiting for tool permission approve" } }),
    "permission"
  );
  assert.equal(
    classifyBlockedKind({ status: "blocked", report: { msg: "User input needed" } }),
    "other"
  );
  assert.equal(classifyBlockedKind({ status: "working" }), null);
});

test("buildTaskModel builds two-round rework graph with session reuse and FAIL edge", () => {
  const fileNames = [
    "task.md",
    "coord-prompt.md",
    "dev-prompt-r1.md",
    "dev-r1.md",
    "review-prompt-r1.md",
    "review-r1.md",
    "dev-prompt-r2.md",
    "dev-r2.md",
    "review-prompt-r2.md",
    "review-r2.md",
    "final.md",
  ];
  const contents = {
    "task.md": "# Task",
    "dev-prompt-r1.md": "impl r1",
    "dev-r1.md": "done r1",
    "review-prompt-r1.md": "rev r1",
    "review-r1.md": "结论: CHANGES_REQUESTED (0P0, 1P1, 0P2)",
    "dev-prompt-r2.md": "fix r2",
    "dev-r2.md": "done r2",
    "review-prompt-r2.md": "rev r2",
    "review-r2.md": "verdict: PASS",
    "final.md": "status: PASS\nretro_recommended: no\nreason: clean",
  };
  const sessionsJson = {
    sessions: [
      { role: "dev", terminal_id: "t16w" },
      { role: "review", terminal_id: "t16x" },
    ],
  };

  const model = buildTaskModel({
    taskId: "tools-refactor",
    runDir: "/repo/.hc-runs/tools-refactor",
    fileNames,
    contents,
    sessionsJson,
    liveTerminals: [],
  });

  assert.equal(model.flow.nodes.map((n) => n.task_id).join(","), "task,dev-r1,review-r1,fix-r2,review-r2,final");
  assert.equal(model.counts.total, 4);
  assert.equal(model.counts.done, 3); // dev-r1, fix-r2, review-r2 (review-r1 is FAIL)

  const devR1 = model.flow.nodes.find((n) => n.task_id === "dev-r1");
  const fixR2 = model.flow.nodes.find((n) => n.task_id === "fix-r2");
  assert.equal(devR1.session, "t16w");
  assert.equal(devR1.sessionReused, false);
  assert.equal(fixR2.session, "t16w");
  assert.equal(fixR2.sessionReused, true);
  assert.equal(devR1.sessionColorIdx, fixR2.sessionColorIdx);

  const failEdge = model.flow.edgeByTarget.get("fix-r2");
  assert.equal(failEdge.kind, "fail");
  assert.equal(failEdge.reviewTaskId, "review-r1");
});

test("buildTaskModel handles auth debounce, done-alive, unparsed review, and fix-prompt.md", () => {
  const now = 10_000;
  const model = buildTaskModel({
    taskId: "hotfix",
    runDir: "/repo/.hc-runs/hotfix",
    fileNames: ["task.md", "fix-prompt.md", "dev-r1.md", "review-prompt-r1.md", "review-r1.md"],
    contents: {
      "task.md": "# Hotfix",
      "fix-prompt.md": "fix it",
      "dev-r1.md": "fixed",
      "review-prompt-r1.md": "review it",
      "review-r1.md": "Looks okay but forgot verdict keyword.",
    },
    liveTerminals: [
      {
        state: "live",
        address: "t1",
        status: "idle",
        labels: { "hc.task": "hotfix", "hc.role": "dev" },
      },
      {
        state: "live",
        address: "t2",
        status: "blocked",
        report: { reason: "auth" },
        labels: { "hc.task": "hotfix", "hc.role": "worker", "hc.worker": "a" },
      },
    ],
    blockedSinceMap: { t2: now - 1500 },
    now,
  });

  const devNode = model.flow.nodes.find((n) => n.task_id === "dev-r1");
  assert.equal(devNode.content.inFile, "fix-prompt.md");
  assert.equal(devNode.rawStatus, "done-alive");
  assert.equal(devNode.status, "完成");

  const revNode = model.flow.nodes.find((n) => n.task_id === "review-r1");
  assert.equal(revNode.status, "异常");
  assert.equal(revNode.unparsedReviewVerdict, true);

  const workerNode = model.flow.nodes.find((n) => n.task_id === "worker-a-r1");
  assert.equal(workerNode.status, "进行中");
});

test("buildTaskModel falls back to meta.terminals, tracks working startedAt, and attaches unlabeled parent children", () => {
  const now = 50_000;
  const model = buildTaskModel({
    taskId: "aux-demo",
    runDir: "/repo/.hc-runs/aux-demo",
    fileNames: ["task.md", "dev-prompt-r1.md", "dev-r1.md"],
    contents: {
      "task.md": "# Demo",
      "dev-prompt-r1.md": "build it",
      "dev-r1.md": "built",
    },
    meta: {
      task_id: "aux-demo",
      workdir: "/repo",
      terminals: [
        { terminal_id: "t-dev", role: "dev", model: "gemini-4-helium", cwd: "/repo/wt" },
      ],
    },
    liveTerminals: [
      {
        state: "live",
        address: "t-rev",
        status: "working",
        cwd: "/repo/wt",
        labels: { "hc.task": "aux-demo", "hc.role": "review" },
      },
      {
        state: "live",
        address: "t-helper",
        parent: "t-rev",
        name: "pytest-watch",
        status: "working",
        cwd: "/repo/wt",
        labels: {},
      },
      {
        state: "live",
        address: "t-grandchild",
        parent: "t-helper",
        name: "nested-proc",
        status: "idle",
        cwd: "/repo/wt",
        labels: {},
      },
      {
        state: "live",
        address: "t-other-task",
        parent: "t-rev",
        name: "unrelated",
        status: "idle",
        labels: { "hc.task": "other-task" },
      },
    ],
    workingSinceMap: { "t-rev": 35_000, "t-helper": 40_000 },
    now,
  });

  // Session backfilled from meta.terminals when sessions.json is absent
  const devNode = model.flow.nodes.find((n) => n.task_id === "dev-r1");
  assert.equal(devNode.session, "t-dev");
  assert.equal(devNode.cwd, "/repo/wt");

  // Working node exposes startedAt for elapsed time display
  const revNode = model.flow.nodes.find((n) => n.task_id === "review-r1");
  assert.equal(revNode.status, "进行中");
  assert.equal(revNode.startedAt, 35_000);

  // Unlabeled children (and descendants) attached to flow.auxNodes; labeled other-task excluded
  assert.deepEqual(
    model.flow.auxNodes.map((n) => n.terminalId),
    ["t-helper", "t-grandchild"]
  );
  assert.equal(model.flow.auxNodes[0].liveOnly, true);
  assert.equal(model.flow.auxNodes[0].startedAt, 40_000);
  assert.equal(model.flow.auxNodes[1].parentTerminalId, "t-helper");
});

function buildFourRoundModel() {
  const fileNames = ["task.md", "final.md"];
  const contents = { "task.md": "# Task", "final.md": "status: PASS\nretro_recommended: yes\nreason: 4 rounds" };
  for (let r = 1; r <= 4; r++) {
    fileNames.push(`dev-prompt-r${r}.md`, `dev-r${r}.md`, `review-prompt-r${r}.md`, `review-r${r}.md`);
    contents[`dev-prompt-r${r}.md`] = `dev prompt r${r}`;
    contents[`dev-r${r}.md`] = `dev out r${r}`;
    contents[`review-prompt-r${r}.md`] = `rev prompt r${r}`;
    contents[`review-r${r}.md`] = r < 4 ? `结论: CHANGES_REQUESTED (0P0, 1P1, 0P2)` : "Verdict: PASS";
  }
  return buildTaskModel({
    taskId: "four-rounds",
    runDir: "/repo/.hc-runs/four-rounds",
    fileNames,
    contents,
    sessionsJson: {
      sessions: [
        { role: "dev", terminal_id: "t-dev" },
        { role: "review", terminal_id: "t-rev" },
      ],
    },
  });
}

test("shortNodeLabel and formatRoundRangeLabel format compact labels", () => {
  assert.equal(shortNodeLabel({ type: "TASK" }), "task");
  assert.equal(shortNodeLabel({ type: "DEV", round: 1 }), "D1");
  assert.equal(shortNodeLabel({ type: "FIX", round: 3 }), "F3");
  assert.equal(shortNodeLabel({ type: "REVIEW", round: 2 }), "R2");
  assert.equal(shortNodeLabel({ type: "FINAL" }), "final");

  assert.equal(formatRoundRangeLabel([{ round: 1 }, { round: 2 }, { round: 3 }]), "R1–R3");
  assert.equal(formatRoundRangeLabel([{ round: 2 }]), "R2");
  assert.equal(formatRoundRangeLabel([{ round: null }]), "…");
});

test("computeNarrowStepperItems folds omitted rounds by whole round without half-round splits", () => {
  const model = buildFourRoundModel();
  const nodes = model.flow.nodes; // task, D1, R1, F2, R2, F3, R3, F4, R4, final

  // At ~250px available width with R4 selected, should keep R4 whole round (F4 + R4) + final and merge R1-R3
  const items = computeNarrowStepperItems(nodes, "review-r4", 250);
  const summary = items.map((it) => (it.kind === "merged" ? `[${it.label}]` : shortNodeLabel(it.node)));
  assert.deepEqual(summary, ["[R1–R3]", "F4", "R4", "final"]);

  // Verify no half-round split across intermediate widths
  for (const w of [220, 260, 300, 340, 400, 500]) {
    const res = computeNarrowStepperItems(nodes, "review-r4", w);
    const shownRounds = new Map();
    for (const it of res) {
      if (it.kind === "node" && it.node.round) {
        shownRounds.set(it.node.round, (shownRounds.get(it.node.round) || 0) + 1);
      }
    }
    for (const [r, count] of shownRounds.entries()) {
      assert.equal(count, 2, `round ${r} should not be split in half at width ${w}`);
    }
  }

  // Wide enough availableWidth shows all nodes without merging
  const full = computeNarrowStepperItems(nodes, "review-r4", 800);
  assert.equal(full.length, nodes.length);
  assert.equal(full.some((it) => it.kind === "merged"), false);

  // Ultra-narrow width still returns selected node cleanly
  const tiny = computeNarrowStepperItems(nodes, "review-r4", 90);
  assert.ok(tiny.some((it) => it.kind === "node" && it.node.task_id === "review-r4"));
});

test("buildWideFlowBlocks supports segmented tail/head/all folding for >3 rounds", () => {
  const model = buildFourRoundModel();

  // Default tail mode: fold R1-R2, expand R3-R4
  const tail = buildWideFlowBlocks(model.flow, { windowMode: "tail" });
  assert.equal(tail.canFold, true);
  assert.equal(tail.effectiveMode, "tail");
  assert.deepEqual(
    tail.blocks.map((b) => (b.kind === "fold" ? `fold:${b.targetMode}:${b.label}` : b.kind === "round-group" ? `R${b.round}` : b.node.task_id)),
    ["task", "fold:head:R1–R2 (4节点) ▸", "R3", "R4", "final"]
  );

  // Head mode: expand R1-R2, fold R3-R4
  const head = buildWideFlowBlocks(model.flow, { windowMode: "head" });
  assert.deepEqual(
    head.blocks.map((b) => (b.kind === "fold" ? `fold:${b.targetMode}:${b.label}` : b.kind === "round-group" ? `R${b.round}` : b.node.task_id)),
    ["task", "R1", "R2", "fold:tail:R3–R4 (4节点) ▸", "final"]
  );

  // All mode: expand all 4 rounds
  const all = buildWideFlowBlocks(model.flow, { windowMode: "all" });
  assert.deepEqual(
    all.blocks.map((b) => (b.kind === "round-group" ? `R${b.round}` : b.node.task_id)),
    ["task", "R1", "R2", "R3", "R4", "final"]
  );
});

test("findOtherAlertNode ignores selected node and prioritizes blocked over error", () => {
  const flow = {
    nodes: [
      { task_id: "dev-r1", status: "异常" },
      { task_id: "review-r1", status: "等待人工确认" },
      { task_id: "fix-r2", status: "进行中" },
    ],
    auxNodes: [],
  };
  assert.equal(findOtherAlertNode(flow, "fix-r2")?.task_id, "review-r1");
  assert.equal(findOtherAlertNode(flow, "review-r1")?.task_id, "dev-r1");
  assert.equal(findOtherAlertNode({ nodes: [{ task_id: "a", status: "完成" }], auxNodes: [] }, "a"), null);
});

test("built-in demo fixtures load cleanly into multi-round, single-pass, and anomaly models", () => {
  const here = path.dirname(fileURLToPath(import.meta.url));
  const fixturesRoot = path.join(here, "fixtures");

  const loadFixture = (name) => {
    const dir = path.join(fixturesRoot, name);
    const fileNames = fs
      .readdirSync(dir)
      .filter((f) => f.endsWith(".md") || f.endsWith(".json"))
      .sort();
    const contents = {};
    for (const f of fileNames) {
      contents[f] = fs.readFileSync(path.join(dir, f), "utf8");
    }
    return buildTaskModel({
      taskId: name,
      runDir: dir,
      fileNames,
      contents,
      meta: contents["meta.json"] ? JSON.parse(contents["meta.json"]) : null,
      sessionsJson: contents["sessions.json"] ? JSON.parse(contents["sessions.json"]) : null,
      liveTerminals: [],
    });
  };

  // 1. 4-round rework fixture: segmented folding, session reuse, artifact warning, retro reminder
  const fourRound = loadFixture("demo-four-round-rework");
  assert.equal(fourRound.maxRound, 4);
  assert.equal(fourRound.artifactWarnings.length, 1);
  assert.equal(fourRound.finalMeta.retroRecommended, true);
  assert.equal(fourRound.flow.sessions.length, 2);
  assert.equal(fourRound.flow.sessions.every((s) => s.reused && s.count === 4), true);
  const wideSeg = buildWideFlowBlocks(fourRound.flow, { windowMode: "tail" });
  assert.equal(wideSeg.canFold, true);
  const narrowSteps = computeNarrowStepperItems(fourRound.flow.nodes, "review-r4", 250);
  assert.ok(narrowSteps.some((it) => it.kind === "merged" && it.label === "R1–R3"));

  // 2. Single-pass archived fixture
  const singlePass = loadFixture("demo-single-pass");
  assert.equal(singlePass.maxRound, 1);
  assert.equal(singlePass.hasFinal, true);
  assert.equal(singlePass.artifactWarnings.length, 0);
  assert.equal(singlePass.finalMeta.retroRecommended, false);
  assert.equal(singlePass.latestReview?.verdict, "PASS");

  // 3. Anomaly alert fixture: unparsed review triggers other-node alert banner when viewing fix-r2
  const anomaly = loadFixture("demo-anomaly-alert");
  const rev1 = anomaly.flow.nodes.find((n) => n.task_id === "review-r1");
  assert.equal(rev1?.status, "异常");
  assert.equal(rev1?.unparsedReviewVerdict, true);
  assert.equal(findOtherAlertNode(anomaly.flow, "fix-r2")?.task_id, "review-r1");
});
