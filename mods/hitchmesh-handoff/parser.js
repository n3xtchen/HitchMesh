// Pure parsing and state-merging helpers for HitchMesh .hm-runs/<task-id>/ artifacts.
// Produces a unified task-graph model compatible with both single-worker flows (Phase 1)
// and future parallel subtask DAG flows via tasks.json (Phase 2).

// Centralized legacy read-compatibility layer (ADR-0002 section 6).
// All legacy `hc.*`, `.hc-runs`/`.hc-run`, and `hc-subagent` index strings live here only.
export const PROJECT_RUNS_DIRNAME = ".hm-runs";
export const RUNS_DIR_NAMES = [".hm-runs", ".hc-runs", ".hc-run"];
export const INDEX_REL = ".local/state/hitchmesh/index.json";
export const INDEX_DIR_REL = ".local/state/hitchmesh";
export const LEGACY_INDEX_REL = ".local/state/hc-subagent/index.json";

const LEGACY_LABEL_MAP = {
  "hm.task": "hc.task",
  "hm.role": "hc.role",
  "hm.parent": "hc.parent",
  "hm.worker": "hc.worker",
  "hm.round": "hc.round",
};

export function readCompatLabel(labels, key) {
  if (!labels || typeof labels !== "object") return undefined;
  if (labels[key] !== undefined && labels[key] !== null && labels[key] !== "") {
    return labels[key];
  }
  const legacyKey = LEGACY_LABEL_MAP[key];
  if (legacyKey && labels[legacyKey] !== undefined && labels[legacyKey] !== null && labels[legacyKey] !== "") {
    return labels[legacyKey];
  }
  return undefined;
}

export function isRunsContainerStatus(status) {
  return Boolean(status && RUNS_DIR_NAMES.includes(status));
}

export function isRunDirUnderFolder(runDir, folder) {
  if (!runDir || !folder) return false;
  if (runDir === folder) return true;
  return RUNS_DIR_NAMES.some((dirName) => runDir.startsWith(`${folder}/${dirName}/`));
}

export function getIndexRels() {
  return [INDEX_REL, LEGACY_INDEX_REL];
}

const ROUND_FILE_RE = /^([a-z0-9-]+?)(-prompt)?-r(\d+)\.md$/;

const ROLE_ORDER = {
  coord: 0,
  dev: 1,
  fix: 2,
  review: 90,
};

function joinPath(base, name) {
  if (!base || !name) return name || null;
  return `${base.endsWith("/") ? base.slice(0, -1) : base}/${name}`;
}

export function parseReviewSummary(markdown) {
  if (!markdown || typeof markdown !== "string") return null;

  const lines = markdown.split(/\r?\n/);
  const headText = lines.slice(0, 12).join("\n");

  const verdictIdx = lines.findIndex(
    (l) => /结论|verdict/i.test(l) && /\b(PASS|FAIL|CHANGES_REQUESTED)\b/i.test(l)
  );
  const fallbackIdx =
    verdictIdx >= 0
      ? verdictIdx
      : lines.slice(0, 12).findIndex((l) => /\b(PASS|FAIL|CHANGES_REQUESTED)\b/i.test(l));
  const verdictLine = fallbackIdx >= 0 ? lines[fallbackIdx] : "";
  const summaryBlock =
    fallbackIdx >= 0 ? lines.slice(fallbackIdx, fallbackIdx + 4).join("\n") : "";

  const verdictMatch =
    verdictLine.match(/\b(PASS|FAIL|CHANGES_REQUESTED)\b/i) ||
    headText.match(/\b(PASS|FAIL|CHANGES_REQUESTED)\b/i);
  const verdict = verdictMatch ? verdictMatch[1].toUpperCase() : null;

  const counts = { P0: null, P1: null, P2: null };

  // Prefer the first explicit count per level on the verdict line (and its immediate summary paragraph)
  // so later prose never overwrites the summary counts.
  const scanCounts = (text) => {
    if (!text) return;
    let m;
    const beforeRe = /(\d+)\s*(?:项|个)?\s*P([012])\b/gi;
    while ((m = beforeRe.exec(text)) !== null) {
      const k = `P${m[2]}`;
      if (counts[k] === null) counts[k] = Number(m[1]);
    }
    const afterRe = /\bP([012])\s*[:：]\s*(\d+)/gi;
    while ((m = afterRe.exec(text)) !== null) {
      const k = `P${m[1]}`;
      if (counts[k] === null) counts[k] = Number(m[2]);
    }
    const noneRe = /无\s*P([012])\b/gi;
    while ((m = noneRe.exec(text)) !== null) {
      const k = `P${m[1]}`;
      if (counts[k] === null) counts[k] = 0;
    }
  };

  scanCounts(verdictLine);
  if (counts.P0 === null || counts.P1 === null || counts.P2 === null) {
    scanCounts(summaryBlock);
  }

  // Fallback to section item headings only when verdict is not PASS.
  if (verdict !== "PASS") {
    const seen = { P0: new Set(), P1: new Set(), P2: new Set() };
    const headingRe = /^#{3,4}\s+\[?(P[012])-(\d+)\]?/gm;
    let m;
    while ((m = headingRe.exec(markdown)) !== null) {
      seen[m[1]].add(m[2]);
    }
    for (const lvl of ["P0", "P1", "P2"]) {
      if (counts[lvl] === null) {
        counts[lvl] = seen[lvl].size;
      }
    }
  } else {
    for (const lvl of ["P0", "P1", "P2"]) {
      if (counts[lvl] === null) counts[lvl] = 0;
    }
  }

  if (!verdict && counts.P0 === 0 && counts.P1 === 0 && counts.P2 === 0) return null;
  return {
    verdict,
    p0: counts.P0 ?? 0,
    p1: counts.P1 ?? 0,
    p2: counts.P2 ?? 0,
  };
}

export function parseFinalMeta(markdown) {
  if (!markdown || typeof markdown !== "string") {
    return { retroRecommended: null, retroReason: null };
  }
  const retroMatch = markdown.match(/retro_recommended\s*[:：]\s*[`*]*\s*(yes|no)/i);
  const reasonMatch = markdown.match(/reason\s*[:：]\s*(.+)/i);
  return {
    retroRecommended: retroMatch ? retroMatch[1].toLowerCase() === "yes" : null,
    retroReason: reasonMatch ? reasonMatch[1].trim() : null,
  };
}

export function checkArtifactWarnings(fileNames) {
  const set = new Set(fileNames);
  const warnings = [];
  for (const name of fileNames) {
    const m = name.match(ROUND_FILE_RE);
    if (!m) continue;
    const actor = m[1];
    const isPrompt = Boolean(m[2]);
    const round = m[3];
    if (!isPrompt) {
      const expected = `${actor}-prompt-r${round}.md`;
      if (!set.has(expected)) {
        warnings.push(`missing ${expected} for ${name}`);
      }
    }
  }
  return warnings;
}

export function classifyBlockedKind(terminal) {
  if (!terminal || terminal.status !== "blocked") return null;
  const raw = `${terminal.report?.reason ?? ""} ${terminal.report?.msg ?? ""}`.toLowerCase();
  if (raw.includes("auth") || raw.includes("login")) return "auth";
  if (raw.includes("permission") || raw.includes("approve") || raw.includes("confirm")) return "permission";
  return "other";
}

function actorOrder(actor) {
  if (actor in ROLE_ORDER) return ROLE_ORDER[actor];
  if (actor.startsWith("worker-")) return 50;
  return 60;
}

function shortSessionLabel(rawId) {
  if (!rawId) return "未绑定";
  const s = String(rawId).trim();
  if (!s) return "未绑定";
  return s.length > 10 ? s.slice(0, 10) : s;
}

/**
 * Resolve real session identifier for a given actor & round.
 * Never fabricates a fake session ID when none is present in live terminals or sessions.json.
 */
function resolveSessionForRound(actor, roundNum) {
  if (!actor) return null;
  const list = Array.isArray(actor.sessions) ? actor.sessions : [];
  if (list.length) {
    const exact = list.find((s) => Number(s.round) === roundNum);
    if (exact) {
      return exact.terminal_id || exact.session_id || exact.id || null;
    }
    if (list.length === 1) {
      return list[0].terminal_id || list[0].session_id || list[0].id || null;
    }
  }
  return actor.terminalId || null;
}

function mapUnifiedStatus({ rawStatus, hasOutput, verdict, isReview = false }) {
  if (rawStatus === "blocked") return "等待人工确认";
  if (rawStatus === "working") return "进行中";
  if (rawStatus === "error" || rawStatus === "exited-no-output") return "异常";
  if (verdict === "PASS") return "PASS";
  if (verdict === "FAIL" || verdict === "CHANGES_REQUESTED") return "FAIL";
  if (isReview && hasOutput && !verdict) return "异常";
  if (hasOutput || rawStatus === "done" || rawStatus === "done-alive") return "完成";
  return "进行中";
}

function formatCountsText(rs) {
  if (!rs) return null;
  const parts = [
    rs.p0 > 0 ? `${rs.p0}P0` : null,
    rs.p1 > 0 ? `${rs.p1}P1` : null,
    rs.p2 > 0 ? `${rs.p2}P2` : null,
  ].filter(Boolean);
  if (parts.length) return parts.join(" ");
  return rs.verdict === "PASS" ? "0P0 0P1" : null;
}

function resolveWorkingStart(terminal, workingSinceMap) {
  if (!terminal) return null;
  const tracked = terminal.address ? workingSinceMap?.[terminal.address] : null;
  if (typeof tracked === "number" && Number.isFinite(tracked) && tracked > 0) {
    return tracked;
  }
  for (const key of ["started_ms", "created_ms"]) {
    const v = terminal[key];
    if (typeof v === "number" && Number.isFinite(v) && v > 0) return v;
  }
  for (const key of ["started_at", "created_at"]) {
    const raw = terminal[key];
    if (typeof raw === "string" && raw.trim()) {
      const ts = Date.parse(raw);
      if (Number.isFinite(ts) && ts > 0) return ts;
    }
  }
  return null;
}

export function buildTaskModel({
  taskId,
  runDir,
  fileNames = [],
  contents = {},
  meta = null,
  sessionsJson = null,
  tasksJson = null,
  liveTerminals = [],
  blockedSinceMap = {},
  workingSinceMap = {},
  now = Date.now(),
}) {
  const artifactWarnings = checkArtifactWarnings(fileNames);
  const hasFinal = Boolean(contents["final.md"] && contents["final.md"].trim());
  const finalMeta = parseFinalMeta(contents["final.md"]);

  const actorsMap = new Map();
  const ensureActor = (actorId) => {
    if (!actorsMap.has(actorId)) {
      actorsMap.set(actorId, {
        id: actorId,
        role: actorId.startsWith("worker-") ? "worker" : actorId,
        readOnly: actorId === "review",
        terminal: null,
        session: null,
        sessions: [],
        rounds: new Map(),
        hasCoordPrompt: false,
      });
    }
    return actorsMap.get(actorId);
  };

  if (fileNames.includes("coord-prompt.md")) {
    const c = ensureActor("coord");
    c.hasCoordPrompt = true;
  }

  for (const name of fileNames) {
    const m = name.match(ROUND_FILE_RE);
    if (!m) continue;
    const actorId = m[1];
    const isPrompt = Boolean(m[2]);
    const roundNum = Number(m[3]);
    const actor = ensureActor(actorId);
    if (!actor.rounds.has(roundNum)) {
      actor.rounds.set(roundNum, {
        round: roundNum,
        inFile: null,
        outFile: null,
        reviewSummary: null,
        missingPrompt: false,
      });
    }
    const r = actor.rounds.get(roundNum);
    if (isPrompt) {
      r.inFile = name;
    } else {
      r.outFile = name;
      if (actorId === "review") {
        r.reviewSummary = parseReviewSummary(contents[name]);
      }
    }
  }

  // Single-shot `fix` mode may write `fix-prompt.md` paired with `dev-r1.md`
  if (fileNames.includes("fix-prompt.md")) {
    const devActor = actorsMap.get("dev");
    const r1 = devActor?.rounds.get(1);
    if (r1 && !r1.inFile) {
      r1.inFile = "fix-prompt.md";
    }
  }

  // Merge historical sessions.json if present
  const sessions = Array.isArray(sessionsJson?.sessions) ? sessionsJson.sessions : [];
  for (const s of sessions) {
    if (!s?.role || s.role === "session") continue;
    const actorId = s.worker ? `worker-${s.worker}` : s.role;
    const actor = ensureActor(actorId);
    actor.session = s;
    const sid = s.terminal_id || s.session_id || s.id || null;
    if (sid && !actor.sessions.some((x) => (x.terminal_id || x.session_id || x.id) === sid && x.round === s.round)) {
      actor.sessions.push(s);
    }
  }

  // Fallback-merge spawned terminal records from meta.json when sessions.json is absent
  const metaTerminals = Array.isArray(meta?.terminals) ? meta.terminals : [];
  for (const mt of metaTerminals) {
    if (!mt?.role) continue;
    const actorId = mt.worker ? `worker-${mt.worker}` : mt.role;
    const actor = ensureActor(actorId);
    if (!actor.session) {
      actor.session = {
        terminal_id: mt.terminal_id || null,
        role: mt.role,
        agent: mt.model || mt.cli || "",
        cwd: mt.cwd || null,
      };
    }
    const sid = mt.terminal_id || null;
    if (sid && !actor.sessions.some((x) => (x.terminal_id || x.session_id || x.id) === sid)) {
      actor.sessions.push({
        terminal_id: sid,
        role: mt.role,
        model: mt.model || null,
        round: mt.round ?? null,
      });
    }
  }

  // Merge live herdr-core terminals matching hm.task (compat hc.task) === taskId
  const taskTerminals = liveTerminals.filter(
    (t) => t?.state === "live" && readCompatLabel(t?.labels, "hm.task") === taskId
  );
  for (const t of taskTerminals) {
    const role = readCompatLabel(t.labels, "hm.role") || "dev";
    const worker = readCompatLabel(t.labels, "hm.worker");
    const actorId = worker ? `worker-${worker}` : role;
    const actor = ensureActor(actorId);
    actor.terminal = t;
    if (t.address) {
      const roundTag = Number(readCompatLabel(t.labels, "hm.round")) || null;
      if (!actor.sessions.some((x) => (x.terminal_id || x.address) === t.address && (x.round ?? null) === roundTag)) {
        actor.sessions.push({ terminal_id: t.address, role, round: roundTag });
      }
    }
  }

  // Attach unlabeled live child terminals whose parent belongs to this task's terminal tree
  const knownTaskAddrs = new Set();
  for (const t of taskTerminals) {
    if (t.address) knownTaskAddrs.add(t.address);
  }
  for (const mt of metaTerminals) {
    if (mt?.terminal_id) knownTaskAddrs.add(mt.terminal_id);
  }
  for (const s of sessions) {
    if (s?.terminal_id) knownTaskAddrs.add(s.terminal_id);
  }
  const auxTerminals = [];
  const auxSeen = new Set();
  let expanded = true;
  while (expanded) {
    expanded = false;
    for (const t of liveTerminals) {
      if (!t || t.state !== "live" || !t.address) continue;
      if (readCompatLabel(t.labels, "hm.task")) continue;
      if (auxSeen.has(t.address)) continue;
      if (t.parent && knownTaskAddrs.has(t.parent)) {
        auxSeen.add(t.address);
        knownTaskAddrs.add(t.address);
        auxTerminals.push(t);
        expanded = true;
      }
    }
  }

  let latestReview = null;
  let maxRound = 0;

  const actors = [...actorsMap.values()]
    .sort((a, b) => actorOrder(a.id) - actorOrder(b.id) || a.id.localeCompare(b.id))
    .map((actor) => {
      const rounds = [...actor.rounds.values()]
        .sort((a, b) => a.round - b.round)
        .map((r) => {
          if (r.round > maxRound) maxRound = r.round;
          const missingPrompt = Boolean(r.outFile && !r.inFile);
          if (actor.id === "review" && r.reviewSummary) {
            latestReview = { round: r.round, ...r.reviewSummary };
          }
          return {
            ...r,
            missingPrompt,
            hasOutput: Boolean(r.outFile && contents[r.outFile]?.trim()),
          };
        });

      const lastRound = rounds.at(-1) || null;
      const t = actor.terminal;
      let status = "idle";
      let blockedKind = null;
      let blockedDebounced = false;

      if (t) {
        const rawStatus = t.status || "idle";
        if (rawStatus === "blocked") {
          blockedKind = classifyBlockedKind(t);
          const since = blockedSinceMap[t.address] ?? now;
          if (blockedKind === "auth" && now - since < 4000) {
            status = "working";
            blockedDebounced = true;
          } else {
            status = "blocked";
          }
        } else if (rawStatus === "working") {
          status = "working";
        } else if (rawStatus === "error") {
          status = "error";
        } else {
          const delivered =
            (actor.id === "coord" && hasFinal) ||
            Boolean(lastRound?.hasOutput);
          status = delivered ? "done-alive" : "idle";
        }
      } else {
        if (actor.id === "coord") {
          status = hasFinal ? "done" : actor.hasCoordPrompt ? "exited-no-output" : "idle";
        } else if (lastRound) {
          status = lastRound.hasOutput ? "done" : "exited-no-output";
        } else {
          status = "idle";
        }
      }

      const terminalId = t?.address || actor.session?.terminal_id || null;
      const modelLabel =
        t?.template ||
        t?.program?.name ||
        actor.session?.agent ||
        actor.session?.model ||
        "";
      const startedAt = status === "working" ? resolveWorkingStart(t, workingSinceMap) : null;

      return {
        id: actor.id,
        role: actor.role,
        readOnly: actor.readOnly,
        terminalId,
        sessions: actor.sessions || [],
        isLive: Boolean(t),
        terminal: t,
        cwd: t?.cwd || actor.session?.cwd || meta?.workdir || runDir,
        modelLabel,
        status,
        startedAt,
        blockedKind,
        blockedDebounced,
        reportMsg: t?.report?.msg || "",
        rounds,
      };
    });

  // Only count non-coord task actors for flow summary, keeping coord accessible for Phase 2 Scheme A.
  const coordActor = actors.find((a) => a.id === "coord") || null;

  const auxNodes = auxTerminals.map((t) => {
    const raw = t.status || "idle";
    let status = "完成";
    let blockedKind = null;
    if (raw === "blocked") {
      blockedKind = classifyBlockedKind(t);
      const since = blockedSinceMap[t.address] ?? now;
      status = blockedKind === "auth" && now - since < 4000 ? "进行中" : "等待人工确认";
    } else if (raw === "working") {
      status = "进行中";
    } else if (raw === "error") {
      status = "异常";
    }
    return {
      node_id: `aux-${t.address}`,
      task_id: `aux-${t.address}`,
      title: t.name || t.program?.name || t.address,
      subtitle: `parent: ${t.parent}`,
      type: "AUX",
      round: null,
      depends_on: [],
      session: t.address,
      sessionLabel: shortSessionLabel(t.address),
      sessionColorIdx: null,
      sessionReused: false,
      status,
      rawStatus: raw,
      startedAt: status === "进行中" ? resolveWorkingStart(t, workingSinceMap) : null,
      isAlive: true,
      liveOnly: true,
      terminalId: t.address,
      parentTerminalId: t.parent,
      actorId: null,
      readOnly: false,
      cwd: t.cwd || meta?.workdir || runDir || null,
      modelLabel: t.program?.name || "",
      blockedKind,
      reportMsg: t.report?.msg || "",
      reviewSummary: null,
      countsText: null,
      missingPrompt: false,
      groupId: null,
      content: { in: null, out: null, inFile: null, outFile: null },
    };
  });

  const model = {
    taskId,
    runDir,
    meta,
    tasksJson,
    hasFinal,
    finalMeta,
    artifactWarnings,
    latestReview,
    maxRound,
    actors,
    coordActor,
    auxNodes,
    counts: {
      total: 0,
      done: 0,
      working: 0,
      blocked: 0,
      error: 0,
    },
  };

  model.flow = buildWorkflowGraph(model, contents);
  model.flow.auxNodes = auxNodes;

  // Compute node-level counts (excluding synthetic task/final anchor nodes)
  const taskNodes = model.flow.nodes.filter((n) => n.type !== "TASK" && n.type !== "FINAL");
  model.counts = {
    total: taskNodes.length,
    done: taskNodes.filter((n) => n.status === "完成" || n.status === "PASS").length,
    working: taskNodes.filter((n) => n.status === "进行中").length,
    blocked: taskNodes.filter((n) => n.status === "等待人工确认").length,
    error: taskNodes.filter((n) => n.status === "异常").length,
  };

  return model;
}

/**
 * Build unified horizontal task flow graph.
 * - Never draws COORD.
 * - Never draws tasks that have not occurred yet.
 * - Assigns deterministic color index to each real session ID so reused sessions share identity & color.
 * - Single-worker mode: task -> DEV -> REVIEW <-> FIX -> final.
 * - Compatible with future Phase 2 parallel DAG when tasksJson defines >1 subtasks.
 */
function buildWorkflowGraph(model, contents) {
  const nodes = [];
  const edges = [];
  const roundBuckets = new Map(); // roundNum -> { round, nodes: [], verdict, hasFail, hasActive }

  const ensureRoundBucket = (r) => {
    if (!roundBuckets.has(r)) {
      roundBuckets.set(r, {
        round: r,
        nodes: [],
        verdict: null,
        hasFail: false,
        hasActive: false,
      });
    }
    return roundBuckets.get(r);
  };

  const actorMap = new Map(model.actors.map((a) => [a.id, a]));
  const reviewActor = actorMap.get("review") || null;
  const implActors = model.actors.filter((a) => a.id !== "coord" && a.id !== "review");

  // 1. Task entry node (only when task.md exists or any work has started)
  const hasTaskFile = Boolean(contents["task.md"]);
  if (hasTaskFile || implActors.length || reviewActor || model.hasFinal) {
    nodes.push({
      node_id: "task",
      task_id: "task",
      title: "task",
      subtitle: model.meta?.task_id || model.taskId,
      type: "TASK",
      round: null,
      depends_on: [],
      session: null,
      sessionLabel: "",
      sessionColorIdx: null,
      sessionReused: false,
      status: "完成",
      rawStatus: "done",
      isAlive: false,
      terminalId: null,
      actorId: null,
      readOnly: false,
      cwd: model.meta?.workdir || model.runDir || null,
      modelLabel: "",
      blockedKind: null,
      reportMsg: "",
      reviewSummary: null,
      countsText: null,
      missingPrompt: false,
      groupId: null,
      content: {
        in: hasTaskFile ? joinPath(model.runDir, "task.md") : null,
        out: null,
        inFile: hasTaskFile ? "task.md" : null,
        outFile: null,
      },
    });
  }

  // Determine rounds that actually occurred (from files or active live terminals without files yet)
  let effectiveMaxRound = model.maxRound || 0;
  const hasLiveImplWithoutRounds = implActors.some(
    (a) => a.isLive && a.rounds.length === 0 && (a.status === "working" || a.status === "blocked" || a.status === "error")
  );
  const hasLiveReviewWithoutRounds = Boolean(
    reviewActor?.isLive &&
      reviewActor.rounds.length === 0 &&
      (reviewActor.status === "working" || reviewActor.status === "blocked" || reviewActor.status === "error")
  );
  if (effectiveMaxRound === 0 && (hasLiveImplWithoutRounds || hasLiveReviewWithoutRounds)) {
    effectiveMaxRound = 1;
  }

  let prevNode = nodes[0] || null;
  let prevReviewNode = null;

  for (let r = 1; r <= effectiveMaxRound; r++) {
    const bucket = ensureRoundBucket(r);

    // Implementation nodes in round r (DEV for r===1, FIX for r>=2 or actor.id === "fix")
    const roundImplActors = implActors.filter(
      (a) =>
        a.rounds.some((x) => x.round === r) ||
        (r === 1 && a.rounds.length === 0 && a.isLive && (a.status === "working" || a.status === "blocked" || a.status === "error"))
    );

    for (const a of roundImplActors) {
      const rObj = a.rounds.find((x) => x.round === r) || null;
      const isLastForActor = !a.rounds.length || r === a.rounds.at(-1).round;
      const isFix = a.id === "fix" || r >= 2;
      const nodeType = isFix ? "FIX" : "DEV";
      const taskNodeId = `${a.id === "dev" ? (isFix ? "fix" : "dev") : a.id}-r${r}`;

      const rawStatus = rObj?.hasOutput
        ? a.isLive && isLastForActor
          ? "done-alive"
          : "done"
        : isLastForActor
        ? a.status
        : "exited-no-output";

      const status = mapUnifiedStatus({
        rawStatus,
        hasOutput: Boolean(rObj?.hasOutput),
        verdict: null,
      });

      const session = resolveSessionForRound(a, r);
      const dependsOn = prevNode ? [prevNode.task_id] : [];

      const node = {
        node_id: taskNodeId,
        task_id: taskNodeId,
        title: a.id.startsWith("worker-") ? `${nodeType} · ${a.id.replace(/^worker-/, "")}` : nodeType,
        subtitle: rObj?.outFile || rObj?.inFile || (a.isLive ? "执行中…" : ""),
        type: nodeType,
        round: r,
        depends_on: dependsOn,
        session,
        sessionLabel: shortSessionLabel(session),
        sessionColorIdx: null,
        sessionReused: false,
        status,
        rawStatus,
        startedAt: status === "进行中" && isLastForActor ? a.startedAt : null,
        isAlive: Boolean(a.isLive && isLastForActor),
        terminalId: session || a.terminalId,
        actorId: a.id,
        readOnly: a.readOnly,
        cwd: a.cwd,
        modelLabel: a.modelLabel,
        blockedKind: isLastForActor ? a.blockedKind : null,
        reportMsg: isLastForActor ? a.reportMsg : "",
        reviewSummary: null,
        countsText: null,
        missingPrompt: Boolean(rObj?.missingPrompt),
        groupId: null,
        content: {
          in: rObj?.inFile ? joinPath(model.runDir, rObj.inFile) : null,
          out: rObj?.outFile ? joinPath(model.runDir, rObj.outFile) : null,
          inFile: rObj?.inFile || null,
          outFile: rObj?.outFile || null,
        },
      };

      // Edge from previous node
      if (prevNode) {
        const isFailLoop =
          prevReviewNode &&
          prevNode.task_id === prevReviewNode.task_id &&
          prevReviewNode.status === "FAIL";
        edges.push({
          id: `edge-${prevNode.task_id}-to-${node.task_id}`,
          from: prevNode.task_id,
          to: node.task_id,
          kind: isFailLoop ? "fail" : "normal",
          label: isFailLoop
            ? `FAIL${prevReviewNode.countsText ? ` · ${prevReviewNode.countsText}` : ""} · 点击查看评审意见`
            : r === 1
            ? "开始实现"
            : `进入 R${r}`,
          reviewTaskId: isFailLoop ? prevReviewNode.task_id : null,
          reviewRound: isFailLoop ? prevReviewNode.round : null,
        });
      }

      nodes.push(node);
      bucket.nodes.push(node);
      if (status === "进行中" || status === "等待人工确认") bucket.hasActive = true;
      prevNode = node;
    }

    // REVIEW node in round r
    const revRound = reviewActor?.rounds.find((x) => x.round === r) || null;
    const revLiveNoFile = Boolean(
      reviewActor &&
        !revRound &&
        r === 1 &&
        reviewActor.rounds.length === 0 &&
        reviewActor.isLive &&
        (reviewActor.status === "working" || reviewActor.status === "blocked" || reviewActor.status === "error")
    );

    if (reviewActor && (revRound || revLiveNoFile)) {
      const isLastRev = !reviewActor.rounds.length || r === reviewActor.rounds.at(-1).round;
      const verdict = revRound?.reviewSummary?.verdict || null;
      const countsText = formatCountsText(revRound?.reviewSummary);
      const rawStatus = revRound?.hasOutput
        ? reviewActor.isLive && isLastRev
          ? "done-alive"
          : "done"
        : isLastRev
        ? reviewActor.status
        : "exited-no-output";

      const status = mapUnifiedStatus({
        rawStatus,
        hasOutput: Boolean(revRound?.hasOutput),
        verdict,
        isReview: true,
      });
      const unparsedReviewVerdict = Boolean(revRound?.hasOutput && !verdict);

      const session = resolveSessionForRound(reviewActor, r);
      const dependsOn = prevNode ? [prevNode.task_id] : [];

      const revNode = {
        node_id: `review-r${r}`,
        task_id: `review-r${r}`,
        title: "REVIEW",
        subtitle: unparsedReviewVerdict
          ? "未解析出结论，请查看原文"
          : countsText || revRound?.outFile || revRound?.inFile || "评审中…",
        type: "REVIEW",
        round: r,
        depends_on: dependsOn,
        session,
        sessionLabel: shortSessionLabel(session),
        sessionColorIdx: null,
        sessionReused: false,
        status,
        rawStatus,
        startedAt: status === "进行中" && isLastRev ? reviewActor.startedAt : null,
        unparsedReviewVerdict,
        isAlive: Boolean(reviewActor.isLive && isLastRev),
        terminalId: session || reviewActor.terminalId,
        actorId: "review",
        readOnly: true,
        cwd: reviewActor.cwd,
        modelLabel: reviewActor.modelLabel,
        blockedKind: isLastRev ? reviewActor.blockedKind : null,
        reportMsg: isLastRev ? reviewActor.reportMsg : "",
        reviewSummary: revRound?.reviewSummary || null,
        countsText,
        missingPrompt: Boolean(revRound?.missingPrompt),
        groupId: null,
        content: {
          in: revRound?.inFile ? joinPath(model.runDir, revRound.inFile) : null,
          out: revRound?.outFile ? joinPath(model.runDir, revRound.outFile) : null,
          inFile: revRound?.inFile || null,
          outFile: revRound?.outFile || null,
        },
      };

      if (prevNode) {
        edges.push({
          id: `edge-${prevNode.task_id}-to-${revNode.task_id}`,
          from: prevNode.task_id,
          to: revNode.task_id,
          kind: "normal",
          label: r === 1 ? "提交评审" : "提交复审",
          reviewTaskId: null,
          reviewRound: null,
        });
      }

      nodes.push(revNode);
      bucket.nodes.push(revNode);
      bucket.verdict = status === "PASS" || status === "FAIL" ? status : null;
      if (status === "FAIL") bucket.hasFail = true;
      if (status === "进行中" || status === "等待人工确认") bucket.hasActive = true;
      prevNode = revNode;
      prevReviewNode = revNode;
    }
  }

  // 3. Final delivery node (only when final.md exists and is non-empty)
  if (model.hasFinal) {
    const finalNode = {
      node_id: "final",
      task_id: "final",
      title: "final",
      subtitle: "final.md",
      type: "FINAL",
      round: null,
      depends_on: prevNode ? [prevNode.task_id] : [],
      session: null,
      sessionLabel: "",
      sessionColorIdx: null,
      sessionReused: false,
      status: prevReviewNode?.status === "PASS" ? "PASS" : "完成",
      rawStatus: "done",
      isAlive: false,
      terminalId: null,
      actorId: null,
      readOnly: false,
      cwd: model.meta?.workdir || model.runDir || null,
      modelLabel: "",
      blockedKind: null,
      reportMsg: "",
      reviewSummary: null,
      countsText: null,
      missingPrompt: false,
      groupId: null,
      content: {
        in: null,
        out: joinPath(model.runDir, "final.md"),
        inFile: null,
        outFile: "final.md",
      },
    };

    if (prevNode) {
      const isPass = prevReviewNode && prevNode.task_id === prevReviewNode.task_id && prevReviewNode.status === "PASS";
      const isFail = prevReviewNode && prevNode.task_id === prevReviewNode.task_id && prevReviewNode.status === "FAIL";
      edges.push({
        id: `edge-${prevNode.task_id}-to-final`,
        from: prevNode.task_id,
        to: "final",
        kind: isPass ? "pass" : isFail ? "fail" : "normal",
        label: isPass
          ? "PASS · 结项交付"
          : isFail
          ? "FAIL · 终止/升级交付 · 点击查看评审意见"
          : "结项交付",
        reviewTaskId: isFail ? prevReviewNode.task_id : null,
        reviewRound: isFail ? prevReviewNode.round : null,
      });
    }

    nodes.push(finalNode);
  }

  // 4. Assign stable session color indices & reuse flags (only for real non-null sessions;
  //    mark reuse `↺` starting from the 2nd occurrence of the same session)
  const sessionCounts = new Map();
  const sessionColorMap = new Map();
  const sessionSeen = new Map();
  for (const n of nodes) {
    if (!n.session) continue;
    sessionCounts.set(n.session, (sessionCounts.get(n.session) || 0) + 1);
    if (!sessionColorMap.has(n.session)) {
      sessionColorMap.set(n.session, sessionColorMap.size);
    }
  }
  for (const n of nodes) {
    if (!n.session) continue;
    const occ = (sessionSeen.get(n.session) || 0) + 1;
    sessionSeen.set(n.session, occ);
    n.sessionColorIdx = sessionColorMap.get(n.session);
    n.sessionOccurrence = occ;
    n.sessionReused = occ >= 2;
  }

  // Filter out empty round buckets
  const rounds = [...roundBuckets.values()]
    .filter((b) => b.nodes.length > 0)
    .sort((a, b) => a.round - b.round);

  const edgeByTarget = new Map(edges.map((e) => [e.to, e]));

  return {
    mode: "single",
    nodes,
    edges,
    edgeByTarget,
    rounds,
    sessions: [...sessionColorMap.entries()].map(([id, colorIdx]) => ({
      id,
      label: shortSessionLabel(id),
      colorIdx,
      count: sessionCounts.get(id) || 0,
      reused: (sessionCounts.get(id) || 0) > 1,
    })),
  };
}

export function shortNodeLabel(node) {
  if (!node) return "";
  if (node.type === "TASK") return "task";
  if (node.type === "FINAL") return "final";
  if (node.type === "AUX") {
    const raw = String(node.title || node.terminalId || "aux");
    return raw.length > 8 ? `${raw.slice(0, 7)}…` : raw;
  }
  const prefix =
    node.type === "DEV"
      ? "D"
      : node.type === "FIX"
      ? "F"
      : node.type === "REVIEW"
      ? "R"
      : node.type;
  return `${prefix}${node.round || ""}`;
}

export function formatRoundRangeLabel(nodes) {
  const rounds = (nodes || [])
    .map((n) => Number(n?.round))
    .filter((r) => Number.isFinite(r) && r > 0);
  if (!rounds.length) return "…";
  const minR = Math.min(...rounds);
  const maxR = Math.max(...rounds);
  return minR === maxR ? `R${minR}` : `R${minR}–R${maxR}`;
}

function estimateTextPx(text) {
  let w = 0;
  for (const ch of String(text || "")) {
    w += /[\u4e00-\u9fff]/.test(ch) ? 11.5 : 6.8;
  }
  return w;
}

function estimateStepperItemPx(item) {
  if (item.kind === "merged") {
    return estimateTextPx(item.label) + 18;
  }
  const hasGlyph = item.node.type !== "TASK";
  return estimateTextPx(shortNodeLabel(item.node)) + (hasGlyph ? 14 : 0) + 18;
}

function calcStepperWidth(items, gap = 4) {
  if (!items.length) return 0;
  return items.reduce((sum, it) => sum + estimateStepperItemPx(it), 0) + (items.length - 1) * gap;
}

/**
 * Compute single-line stepper items for narrow panes (< 640px).
 * - Never wraps or overflows `availableWidth`.
 * - Prioritizes the selected node and adjacent rounds.
 * - Folds omitted rounds at whole-round boundaries (DEV/FIX + REVIEW fold together)
 *   to avoid splitting a round in half.
 */
export function computeNarrowStepperItems(nodes, selectedNodeId, availableWidth) {
  const list = Array.isArray(nodes) ? nodes : [];
  if (!list.length) return [];

  const maxW = Math.max(80, Number(availableWidth) || 0);
  const allItems = list.map((node) => ({ kind: "node", node }));
  if (calcStepperWidth(allItems) <= maxW) {
    return allItems;
  }

  // Group nodes into atomic units: TASK anchor, each whole round r, FINAL anchor
  const groups = [];
  for (const node of list) {
    const r = Number(node.round);
    if (Number.isFinite(r) && r > 0) {
      const last = groups.at(-1);
      if (last && last.kind === "round" && last.round === r) {
        last.nodes.push(node);
      } else {
        groups.push({ kind: "round", round: r, nodes: [node] });
      }
    } else {
      groups.push({ kind: "anchor", round: null, nodes: [node] });
    }
  }

  let selGroupIdx = groups.findIndex((g) => g.nodes.some((n) => n.task_id === selectedNodeId));
  if (selGroupIdx < 0) selGroupIdx = groups.length - 1;

  const makeMergedItem = (side, omittedNodes) => {
    const hasRound = omittedNodes.some((n) => Number(n.round) > 0);
    const label = hasRound ? formatRoundRangeLabel(omittedNodes) : "…";
    return {
      kind: "merged",
      side,
      label,
      count: omittedNodes.length,
      nodes: omittedNodes,
    };
  };

  const buildFromGroupRange = (sG, eG) => {
    const items = [];
    if (sG > 0) {
      const leftNodes = groups.slice(0, sG).flatMap((g) => g.nodes);
      items.push(makeMergedItem("left", leftNodes));
    }
    for (let g = sG; g <= eG; g++) {
      for (const n of groups[g].nodes) {
        items.push({ kind: "node", node: n });
      }
    }
    if (eG < groups.length - 1) {
      const rightNodes = groups.slice(eG + 1).flatMap((g) => g.nodes);
      items.push(makeMergedItem("right", rightNodes));
    }
    return items;
  };

  let startG = selGroupIdx;
  let endG = selGroupIdx;

  // Ultra-narrow fallback: if even the selected whole round + merged pills exceeds maxW,
  // show only the selected single node + omitted ranges so the bar never overflows.
  if (calcStepperWidth(buildFromGroupRange(startG, endG)) > maxW) {
    const selIdx = Math.max(
      0,
      list.findIndex((n) => n.task_id === selectedNodeId)
    );
    const fallback = [];
    if (selIdx > 0) {
      fallback.push(makeMergedItem("left", list.slice(0, selIdx)));
    }
    fallback.push({ kind: "node", node: list[selIdx] });
    if (selIdx < list.length - 1) {
      fallback.push(makeMergedItem("right", list.slice(selIdx + 1)));
    }
    if (calcStepperWidth(fallback) <= maxW) return fallback;
    return [{ kind: "node", node: list[selIdx] }];
  }

  // Greedily expand outward by whole round/anchor units
  const preferRightFirst = true;
  for (;;) {
    let expanded = false;
    const dirs = preferRightFirst ? ["right", "left"] : ["left", "right"];
    for (const dir of dirs) {
      if (dir === "right" && endG < groups.length - 1) {
        if (calcStepperWidth(buildFromGroupRange(startG, endG + 1)) <= maxW) {
          endG += 1;
          expanded = true;
          break;
        }
      }
      if (dir === "left" && startG > 0) {
        if (calcStepperWidth(buildFromGroupRange(startG - 1, endG)) <= maxW) {
          startG -= 1;
          expanded = true;
          break;
        }
      }
    }
    if (!expanded) break;
  }

  return buildFromGroupRange(startG, endG);
}

/**
 * Build segmented horizontal flow blocks for wide panes (>= 640px).
 * - Rounds > foldThreshold default to 'tail' (fold older rounds, keep recent/active rounds).
 * - Clicking the head fold capsule switches to 'head' (expand older rounds, fold later rounds).
 * - Clicking "全部展开" switches to 'all'.
 * - Groups same-round nodes into round-group blocks so wrapping never splits DEV/FIX and REVIEW.
 */
export function buildWideFlowBlocks(flow, { windowMode = "tail", onlyActive = false, foldThreshold = 3 } = {}) {
  const nodes = flow?.nodes || [];
  const rounds = flow?.rounds || [];
  const isNodeActive = (n) =>
    n.status === "进行中" || n.status === "等待人工确认" || n.status === "异常";

  if (onlyActive) {
    const activeNodes = nodes.filter(isNodeActive);
    return {
      canFold: false,
      effectiveMode: "all",
      blocks: activeNodes.map((node) => ({ kind: "node", node })),
      headRounds: [],
      tailRounds: [],
    };
  }

  const totalRounds = rounds.length;
  const canFold = totalRounds > foldThreshold;

  // Partition into contiguous headRounds (older) and tailRounds (recent 2 + any active)
  let splitIdx = Math.max(0, totalRounds - 2);
  if (canFold) {
    const firstActiveIdx = rounds.findIndex((b) => b.hasActive);
    if (firstActiveIdx >= 0 && firstActiveIdx < splitIdx) {
      splitIdx = firstActiveIdx;
    }
  }
  const headRounds = canFold && splitIdx > 0 ? rounds.slice(0, splitIdx) : [];
  const tailRounds = canFold && splitIdx > 0 ? rounds.slice(splitIdx) : rounds;
  const effectiveCanFold = canFold && headRounds.length > 0 && tailRounds.length > 0;
  const effectiveMode = effectiveCanFold ? windowMode : "all";

  const makeFoldBlock = (targetMode, bucketList) => {
    const flatNodes = bucketList.flatMap((b) => b.nodes);
    const rangeLabel = formatRoundRangeLabel(flatNodes);
    return {
      kind: "fold",
      targetMode,
      rounds: bucketList,
      nodeCount: flatNodes.length,
      hasFail: bucketList.some((b) => b.hasFail),
      hasActive: bucketList.some((b) => b.hasActive),
      label: `${rangeLabel} (${flatNodes.length}节点) ▸`,
      firstNodeId: flatNodes[0]?.task_id || null,
    };
  };

  const blocks = [];
  const taskNode = nodes.find((n) => n.type === "TASK");
  if (taskNode) blocks.push({ kind: "anchor", node: taskNode });

  if (effectiveMode === "all") {
    for (const bucket of rounds) {
      blocks.push({ kind: "round-group", round: bucket.round, nodes: bucket.nodes, bucket });
    }
  } else if (effectiveMode === "head") {
    for (const bucket of headRounds) {
      blocks.push({ kind: "round-group", round: bucket.round, nodes: bucket.nodes, bucket });
    }
    blocks.push(makeFoldBlock("tail", tailRounds));
  } else {
    blocks.push(makeFoldBlock("head", headRounds));
    for (const bucket of tailRounds) {
      blocks.push({ kind: "round-group", round: bucket.round, nodes: bucket.nodes, bucket });
    }
  }

  const finalNode = nodes.find((n) => n.type === "FINAL");
  if (finalNode) blocks.push({ kind: "anchor", node: finalNode });

  return {
    canFold: effectiveCanFold,
    effectiveMode,
    blocks,
    headRounds,
    tailRounds,
  };
}

/**
 * Find another node (not the currently selected one) in blocked or error state
 * for displaying the non-intrusive alert banner in narrow/wide layouts.
 */
export function findOtherAlertNode(flow, selectedNodeId) {
  const all = [...(flow?.nodes || []), ...(flow?.auxNodes || [])];
  const others = all.filter((n) => n.task_id !== selectedNodeId);
  const blocked = [...others].reverse().find((n) => n.status === "等待人工确认");
  if (blocked) return blocked;
  const errored = [...others].reverse().find((n) => n.status === "异常");
  return errored || null;
}
