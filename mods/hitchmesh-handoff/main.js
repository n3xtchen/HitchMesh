// HitchMesh responsive task workflow dashboard for herdr-app.
// Wide (>= 640px): top horizontal segmented flow + resizable bottom detail panel.
// Narrow (< 640px): detail-first layout with single-line stepper, overflow menu, dynamic bottom bar, and vertical overlay.
import { View, div, svg } from "gpui-kit";
import {
  v_flex,
  h_flex,
  v_resizable,
  resizable_panel,
  TextView,
  InputState,
  Input,
  ScrollHandle,
} from "gpui-base";
import {
  terminals,
  spaces,
  panes,
  focused,
  theme,
  run,
  hc,
  exec,
  home,
  readTextFile,
  watchFolder,
  checking,
  window,
  nextCommand,
  props,
} from "herdr";
import {
  buildTaskModel,
  shortNodeLabel,
  computeNarrowStepperItems,
  buildWideFlowBlocks,
  findOtherAlertNode,
  PROJECT_RUNS_DIRNAME,
  RUNS_DIR_NAMES,
  INDEX_REL,
  INDEX_DIR_REL,
  readCompatLabel,
  isRunsContainerStatus,
  isRunDirUnderFolder,
  getIndexRels,
} from "./parser.js";

const NARROW_WIDTH_THRESHOLD = 640;
const AUTO_FOLD_ROUND_THRESHOLD = 3;

function joinPath(base, name) {
  return `${base.endsWith("/") ? base.slice(0, -1) : base}/${name}`;
}

// Use exec("ls") instead of fs.readdir because fs/promises is restricted to home() (~) and fails on /tmp.
async function listDirFiles(dirPath) {
  if (!dirPath) return [];
  try {
    const r = await exec("ls", ["-1", dirPath]);
    if (r.code !== 0) return [];
    return r.stdout
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter((name) => name && (name.endsWith(".md") || name.endsWith(".json")))
      .sort();
  } catch {
    return [];
  }
}

async function listSubdirs(dirPath) {
  if (!dirPath) return [];
  try {
    const r = await exec("sh", [
      "-c",
      'for d in "$1"/*/; do [ -d "$d" ] && basename "$d"; done',
      "_",
      dirPath,
    ]);
    if (r.code !== 0) return [];
    return r.stdout
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter((name) => name && !name.startsWith("."))
      .sort();
  } catch {
    return [];
  }
}

function expandHomePath(p) {
  const trimmed = String(p || "").trim().replace(/\/+$/, "");
  if (!trimmed) return "";
  if (trimmed === "~") return home();
  if (trimmed.startsWith("~/")) return joinPath(home(), trimmed.slice(2));
  return trimmed;
}

function resolveBuiltInFixturesDir() {
  try {
    const url = import.meta?.url;
    if (typeof url === "string" && url.startsWith("file://")) {
      const filePath = decodeURIComponent(url.slice("file://".length));
      const idx = filePath.lastIndexOf("/");
      if (idx > 0) return `${filePath.slice(0, idx)}/fixtures`;
    }
  } catch {}
  return joinPath(home(), ".config/herdr-app/mods/hitchmesh-handoff/fixtures");
}

function baseName(p) {
  const clean = String(p || "").replace(/\/+$/, "");
  const idx = clean.lastIndexOf("/");
  return idx >= 0 ? clean.slice(idx + 1) : clean;
}

function normPath(p) {
  const raw = String(p || "").trim();
  if (!raw) return "";
  const isAbs = raw.startsWith("/");
  const parts = raw.split("/");
  const stack = [];
  for (const part of parts) {
    if (!part || part === ".") continue;
    if (part === "..") {
      if (stack.length && stack[stack.length - 1] !== "..") {
        stack.pop();
      } else if (!isAbs) {
        stack.push("..");
      }
    } else {
      stack.push(part);
    }
  }
  const joined = stack.join("/");
  return isAbs ? `/${joined}` : joined;
}

function shortHomePath(p) {
  const clean = normPath(p);
  if (!clean) return "";
  const h = normPath(home());
  if (h && clean === h) return "~";
  if (h && clean.startsWith(`${h}/`)) return `~${clean.slice(h.length)}`;
  return clean;
}

function formatElapsed(startedAt, now = Date.now()) {
  if (!startedAt || typeof startedAt !== "number") return "";
  const totalSec = Math.max(0, Math.floor((now - startedAt) / 1000));
  if (totalSec < 60) return `${totalSec}s`;
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  if (mins < 60) return `${mins}m${String(secs).padStart(2, "0")}s`;
  const hrs = Math.floor(mins / 60);
  const remMins = mins % 60;
  return `${hrs}h${String(remMins).padStart(2, "0")}m`;
}

function withAlpha(color, alphaHex) {
  if (typeof color !== "string" || !color.startsWith("#")) return color;
  const hex = color.slice(1);
  if (hex.length === 3) {
    const r = hex[0] + hex[0];
    const g = hex[1] + hex[1];
    const b = hex[2] + hex[2];
    return `#${r}${g}${b}${alphaHex}`;
  }
  if (hex.length === 6 || hex.length === 8) {
    return `#${hex.slice(0, 6)}${alphaHex}`;
  }
  return color;
}

function pathEquals(a, b) {
  const na = normPath(a);
  const nb = normPath(b);
  return Boolean(na && nb && na === nb);
}

function runDirDirectlyUnder(runDir, folder) {
  const r = normPath(runDir);
  const f = normPath(folder);
  return isRunDirUnderFolder(r, f);
}

export default class HitchMeshHandoff extends View {
  init(initProps, cx) {
    this.handle = cx.focus_handle();
    this.flowScroll = ScrollHandle.new();
    this.narrowFlowScroll = ScrollHandle.new();

    const rawProps = (typeof props === "function" ? props() : null) || initProps || {};
    this.demoMode = Boolean(rawProps?.demo || rawProps?.demoDir);
    this.demoDir =
      typeof rawProps?.demoDir === "string" && rawProps.demoDir.trim()
        ? expandHomePath(rawProps.demoDir)
        : resolveBuiltInFixturesDir();

    this.runs = [];
    this.selectedTaskId = null;
    this.model = null;
    this.contents = {};
    this.fileNames = [];
    this.meta = null;
    this.sessionsJson = null;
    this.tasksJson = null;

    // Selection & detail state
    this.selectedNodeId = null;
    this.highlightedSessionId = null;
    this.hasPickedManually = false;
    this.activeTab = "out";
    this.compactGraphCollapsed = false;
    this.narrowFlowOpen = false;
    this.narrowFocusNodeId = null;
    this.pendingScrollNarrowToSelected = false;
    this.showOverflowMenu = false;
    this.rootWidth = 0;
    this.rootHeight = 0;

    // Filters & pickers
    this.onlyActive = false;
    this.runScope = "space"; // "space" | "all"
    this.showRunPicker = false;
    this.customRunsBySpace = {};
    this.customPathText = "";
    this.pickerNotice = null;
    this.lastSpaceKey = null;

    // Wide segmented round folding: 'tail' (default) | 'head' | 'all'
    this.wideWindowMode = "tail";

    // New-node auto-follow / notice state
    this.knownNodeIds = new Set();
    this.hasNewNodesNotice = false;
    this.pendingScrollToBottom = false;
    this.pendingScrollToSelected = false;
    this.renderedFlowItemCount = 0;

    // Live terminal interaction state
    this.showSend = false;
    this.sendText = "";
    this.sendNotice = null;
    this.liveOutput = "";
    this.liveTerminalId = null;
    this.blockedPreview = {};
    this.blockedSince = {};
    this.workingSince = {};
    this.wasWindowVisible = true;

    this.loading = false;
    this.error = null;
    this.indexError = null;
    this.indexWatch = null;
    this.runWatch = null;
    this.watchedRunDir = null;

    this.sendInput = InputState.new({ placeholder: "输入纠偏或补充指令，回车发送到活终端…" });
    this.sendInput.on("change", (_e, cx) => {
      this.sendText = this.sendInput.value();
      cx.notify();
    });
    this.sendInput.on("submit", (_e, cx) => this.submitSend(cx));

    this.pathInput = InputState.new({ placeholder: `输入 ${PROJECT_RUNS_DIRNAME}/<task-id>、${PROJECT_RUNS_DIRNAME} 或仓库路径，回车加载…` });
    this.pathInput.on("change", (_e, cx) => {
      this.customPathText = this.pathInput.value();
      cx.notify();
    });
    this.pathInput.on("submit", (_e, cx) => this.addCustomRunPath(cx));

    // Guard all filesystem, watchFolder, hc, and timer side effects during `herdr-app check`.
    if (checking()) return;

    cx.spawn(async (cx) => {
      for (;;) {
        const cmd = await nextCommand();
        if (cmd === "focus") this.handle.focus();
        cx.notify();
      }
    });

    if (!this.demoMode) this.startIndexWatch(cx);
    this.reloadAll(cx);
    cx.timer.every(3000, (cx) => {
      if (window()?.visible === false) {
        this.wasWindowVisible = false;
        return;
      }
      this.pollBlockedPreviews(cx);
      const hasWorking = Boolean(
        this.model?.counts?.working > 0 ||
          (this.model?.flow?.auxNodes || []).some((n) => n.status === "进行中")
      );
      if (hasWorking) cx.notify();
    });
  }

  async close() {
    this.indexWatch?.cancel();
    this.runWatch?.cancel();
    this.flowScroll?.release();
    this.narrowFlowScroll?.release();
    this.sendInput?.release();
    this.pathInput?.release();
  }

  isNarrow() {
    return this.rootWidth > 0 && this.rootWidth < NARROW_WIDTH_THRESHOLD;
  }

  indexDir() {
    return joinPath(home(), INDEX_DIR_REL);
  }

  indexPath() {
    return joinPath(home(), INDEX_REL);
  }

  startIndexWatch(cx) {
    this.indexWatch?.cancel();
    const dir = this.indexDir();
    cx.spawn(async (cx) => {
      try {
        for (;;) {
          this.indexWatch = watchFolder(dir);
          const changed = await this.indexWatch;
          if (!changed.length) return;
          this.reloadAll(cx);
        }
      } catch {
        this.indexWatch = null;
      }
    });
  }

  watchRunDir(dir, cx) {
    if (!dir || this.watchedRunDir === dir) return;
    this.runWatch?.cancel();
    this.watchedRunDir = dir;
    cx.spawn(async (cx) => {
      try {
        while (this.watchedRunDir === dir) {
          this.runWatch = watchFolder(dir);
          const changed = await this.runWatch;
          if (!changed.length || this.watchedRunDir !== dir) return;
          this.reloadSelectedRun(cx);
        }
      } catch {
        if (this.watchedRunDir === dir) this.runWatch = null;
      }
    });
  }

  async probeRunEntry(runDir, source, fallbackTaskId = "") {
    if (!runDir) return null;
    const metaRaw = await readTextFile(joinPath(runDir, "meta.json"));
    if (metaRaw) {
      try {
        const meta = JSON.parse(metaRaw);
        return {
          task_id: meta.task_id || fallbackTaskId || baseName(runDir),
          repo: meta.repo_root || meta.workdir || "",
          run_dir: runDir,
          root_terminal: meta.parent_id || null,
          status: source,
          source,
          created_at: meta.created_at || "",
          updated_at: meta.updated_at || meta.created_at || "",
        };
      } catch {
        // Fall through to file check.
      }
    }
    const files = await listDirFiles(runDir);
    if (!files.length) return null;
    return {
      task_id: fallbackTaskId || baseName(runDir),
      repo: "",
      run_dir: runDir,
      root_terminal: null,
      status: source,
      source,
      created_at: "",
      updated_at: "",
    };
  }

  async scanRunsContainer(containerDir, source, repoHint = "") {
    const subdirs = await listSubdirs(containerDir);
    const found = [];
    for (const sub of subdirs) {
      const entry = await this.probeRunEntry(joinPath(containerDir, sub), source, sub);
      if (entry) {
        if (!entry.repo && repoHint) entry.repo = repoHint;
        found.push(entry);
      }
    }
    return found;
  }

  currentSpace() {
    const all = spaces() || [];
    return all.find((s) => s.active) || all[0] || null;
  }

  collectSpaceFolders(sp = this.currentSpace()) {
    const dirs = new Set();
    if (!sp) return [];
    if (sp.folder) dirs.add(normPath(sp.folder));
    const tabIds = new Set((sp.tabs || []).map((t) => t.id));
    for (const p of panes() || []) {
      if (p?.cwd && tabIds.has(p.tab)) dirs.add(normPath(p.cwd));
    }
    const f = focused();
    if (f?.cwd && (!sp.id || f.space === sp.id)) dirs.add(normPath(f.cwd));
    for (const t of terminals() || []) {
      if (t?.state === "live" && t?.cwd && sp.id && t?.labels?.["herdr.space"] === sp.id) {
        dirs.add(normPath(t.cwd));
      }
    }
    return [...dirs].filter(Boolean).sort();
  }

  currentSpaceKey() {
    if (this.demoMode) return "__demo__";
    const sp = this.currentSpace();
    if (!sp) return "";
    return `${sp.id || ""}|${this.collectSpaceFolders(sp).join(",")}`;
  }

  belongsToSpace(entry, sp, spaceFolders) {
    if (!sp) return true;
    if (entry.space_id && sp.id && entry.space_id === sp.id) return true;
    for (const folder of spaceFolders) {
      if (pathEquals(entry.repo, folder)) return true;
      if (runDirDirectlyUnder(entry.run_dir, folder)) return true;
    }
    return false;
  }

  async loadRunsIndex(sp = this.currentSpace()) {
    const byKey = new Map();
    const addRun = (entry) => {
      if (!entry?.task_id) return;
      const runDir = normPath(entry.run_dir);
      const repo = normPath(entry.repo);
      const normalized = { ...entry, run_dir: runDir, repo, isLive: Boolean(entry.isLive) };
      const key = runDir || `live:${entry.task_id}`;
      if (!byKey.has(key)) {
        byKey.set(key, normalized);
      } else {
        const cur = byKey.get(key);
        if (normalized.isLive) cur.isLive = true;
        if (
          normalized.status &&
          (!cur.status || isRunsContainerStatus(cur.status))
        ) {
          cur.status = normalized.status;
        }
        if (normalized.updated_at && !cur.updated_at) cur.updated_at = normalized.updated_at;
      }
    };

    const spaceId = sp?.id || null;
    const spaceFolders = this.collectSpaceFolders(sp);
    const spaceKey = this.demoMode ? "__demo__" : sp ? `${sp.id || ""}|${spaceFolders.join(",")}` : "";

    if (this.demoMode) {
      this.indexError = null;
      const demoRuns = await this.scanRunsContainer(this.demoDir, "demo");
      for (const item of demoRuns) addRun(item);

      const customDirs = this.customRunsBySpace[spaceKey] || [];
      for (const customPath of customDirs) {
        const direct = await this.probeRunEntry(customPath, "custom");
        if (direct) {
          addRun(direct);
        } else {
          const asContainer = await this.scanRunsContainer(customPath, "custom");
          for (const item of asContainer) addRun(item);
        }
      }

      const runs = [...byKey.values()];
      runs.sort((a, b) =>
        String(b.updated_at || b.created_at || "").localeCompare(
          String(a.updated_at || a.created_at || "")
        )
      );
      return runs;
    }

    // 1. Auto-scan active space folders (exact directories only; never walk up to parent Git repos)
    for (const folder of spaceFolders) {
      for (const dirName of RUNS_DIR_NAMES) {
        const scanned = await this.scanRunsContainer(joinPath(folder, dirName), dirName, folder);
        for (const item of scanned) addRun(item);
      }
    }

    // 2. Global index (~/.local/state/hitchmesh/index.json, with legacy read fallback), filtered to current space unless runScope === "all"
    const includeAllSpaces = this.runScope === "all";
    let raw = null;
    for (const rel of getIndexRels()) {
      raw = await readTextFile(joinPath(home(), rel));
      if (raw) break;
    }
    if (raw) {
      try {
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === "object" && Array.isArray(parsed.runs)) {
          this.indexError = null;
          for (const r of parsed.runs) {
            if (!r?.task_id) continue;
            if (includeAllSpaces || this.belongsToSpace(r, sp, spaceFolders)) {
              const key = normPath(r.run_dir) || `index:${r.task_id}`;
              if (byKey.has(key)) {
                const cur = byKey.get(key);
                if (r.status) cur.status = r.status;
                if (r.updated_at && !cur.updated_at) cur.updated_at = r.updated_at;
              } else {
                addRun({ ...r, source: r.source || "index" });
              }
            }
          }
        } else {
          this.indexError = "index.json 格式异常（缺少 runs 数组），已跳过自动索引；仍可手动加载目录";
        }
      } catch {
        this.indexError = "index.json 格式损坏，已跳过自动索引；仍可手动加载目录";
      }
    } else {
      this.indexError = null;
    }

    // 3. Live terminals with hm.task (legacy fallback via parser.js) belonging to current space (or all spaces when runScope === "all")
    const liveTerms = terminals() || [];
    const liveTaskMap = new Map();
    for (const t of liveTerms) {
      const tid = t?.state === "live" ? readCompatLabel(t?.labels, "hm.task") : null;
      if (!tid) continue;
      const inSpace =
        includeAllSpaces ||
        !sp ||
        (spaceId && t?.labels?.["herdr.space"] === spaceId) ||
        spaceFolders.some((f) => pathEquals(t?.cwd, f));
      if (!inSpace) continue;
      if (!liveTaskMap.has(tid)) liveTaskMap.set(tid, t);
    }
    for (const [tid, t] of liveTaskMap.entries()) {
      let matchedExisting = false;
      for (const existing of byKey.values()) {
        if (existing.task_id === tid) {
          existing.isLive = true;
          matchedExisting = true;
        }
      }
      if (!matchedExisting) {
        let entry = null;
        const probeDirs = [t.cwd, ...spaceFolders].filter(Boolean);
        for (const baseDir of probeDirs) {
          for (const dirName of RUNS_DIR_NAMES) {
            entry = await this.probeRunEntry(joinPath(joinPath(baseDir, dirName), tid), "live", tid);
            if (entry) break;
          }
          if (entry) break;
        }
        if (entry) {
          entry.isLive = true;
          addRun(entry);
        } else {
          addRun({
            task_id: tid,
            repo: t.cwd || spaceFolders[0] || "",
            run_dir: "",
            root_terminal: readCompatLabel(t.labels, "hm.parent") || null,
            status: "live",
            source: "live",
            isLive: true,
            created_at: "",
            updated_at: "",
          });
        }
      }
    }

    // 4. User-added custom paths scoped to current space
    const customDirs = this.customRunsBySpace[spaceKey] || [];
    for (const customPath of customDirs) {
      const direct = await this.probeRunEntry(customPath, "custom");
      if (direct) {
        addRun(direct);
      } else {
        const asContainer = await this.scanRunsContainer(customPath, "custom");
        for (const item of asContainer) addRun(item);
        for (const dirName of RUNS_DIR_NAMES) {
          const nested = await this.scanRunsContainer(joinPath(customPath, dirName), "custom", customPath);
          for (const item of nested) addRun(item);
        }
      }
    }

    const runs = [...byKey.values()];
    runs.sort((a, b) => {
      if (a.isLive !== b.isLive) return a.isLive ? -1 : 1;
      const aCleaned = a.status === "cleaned";
      const bCleaned = b.status === "cleaned";
      if (aCleaned !== bCleaned) return aCleaned ? 1 : -1;
      return String(b.updated_at || b.created_at || "").localeCompare(
        String(a.updated_at || a.created_at || "")
      );
    });
    return runs;
  }

  selectRun(entry, cx) {
    if (!entry) return;
    this.selectedTaskId = entry.task_id;
    this.hasPickedManually = false;
    this.selectedNodeId = null;
    this.highlightedSessionId = null;
    this.showRunPicker = false;
    this.showOverflowMenu = false;
    this.narrowFlowOpen = false;
    this.narrowFocusNodeId = null;
    this.pickerNotice = null;
    this.wideWindowMode = "tail";
    this.knownNodeIds = new Set();
    this.hasNewNodesNotice = false;
    this.pendingScrollToBottom = false;
    this.pendingScrollToSelected = true;
    this.reloadSelectedRun(cx);
  }

  addCustomRunPath(cx, overridePath = null) {
    const target = expandHomePath(overridePath ?? this.customPathText);
    if (!target) return;
    const spaceKey = this.currentSpaceKey();
    cx.spawn(async (cx) => {
      const direct = await this.probeRunEntry(target, "custom");
      const container = direct ? [] : await this.scanRunsContainer(target, "custom");
      let nested = [];
      if (!direct && !container.length) {
        for (const dirName of RUNS_DIR_NAMES) {
          const foundNested = await this.scanRunsContainer(joinPath(target, dirName), "custom", target);
          if (foundNested.length) {
            nested = foundNested;
            break;
          }
        }
      }
      const found = direct ? [direct] : container.length ? container : nested;
      if (!found.length) {
        this.pickerNotice = `未在 ${target} 找到可识别的 hm run（需包含 meta.json 或 .md 产物）`;
        cx.notify();
        return;
      }
      const list = (this.customRunsBySpace[spaceKey] ||= []);
      if (!list.includes(target)) list.push(target);
      if (!overridePath) {
        this.customPathText = "";
        this.pathInput.set_value("");
      }
      this.pickerNotice = null;
      this.runs = await this.loadRunsIndex();
      this.selectRun(found[0], cx);
    });
  }

  reloadAll(cx) {
    const sp = this.currentSpace();
    const spaceKey = this.currentSpaceKey();
    this.lastSpaceKey = spaceKey;
    this.loading = true;
    cx.spawn(async (cx) => {
      try {
        const nextRuns = await this.loadRunsIndex(sp);
        if (this.lastSpaceKey !== spaceKey) return;
        this.runs = nextRuns;
        if (!this.selectedTaskId || !this.runs.some((r) => r.task_id === this.selectedTaskId)) {
          this.selectedTaskId = this.runs[0]?.task_id || null;
          this.selectedNodeId = null;
          this.hasPickedManually = false;
          this.knownNodeIds = new Set();
        }
        await this.loadSelectedRunData(cx);
        this.error = null;
      } catch (e) {
        this.error = String(e);
      } finally {
        if (this.lastSpaceKey === spaceKey) this.loading = false;
        cx.notify();
      }
    });
  }

  reloadSelectedRun(cx) {
    cx.spawn(async (cx) => {
      try {
        await this.loadSelectedRunData(cx);
        this.error = null;
      } catch (e) {
        this.error = String(e);
      } finally {
        cx.notify();
      }
    });
  }

  async loadSelectedRunData(cx) {
    const entry = this.runs.find((r) => r.task_id === this.selectedTaskId);
    if (!entry) {
      this.model = null;
      this.contents = {};
      return;
    }

    if (entry.run_dir) this.watchRunDir(entry.run_dir, cx);
    const fileNames = entry.run_dir ? await listDirFiles(entry.run_dir) : [];
    const contents = {};
    await Promise.all(
      fileNames.map(async (name) => {
        const text = await readTextFile(joinPath(entry.run_dir, name));
        if (text !== null) contents[name] = text;
      })
    );

    let meta = null;
    if (contents["meta.json"]) {
      try { meta = JSON.parse(contents["meta.json"]); } catch {}
    }
    let sessionsJson = null;
    if (contents["sessions.json"]) {
      try { sessionsJson = JSON.parse(contents["sessions.json"]); } catch {}
    }
    let tasksJson = null;
    if (contents["tasks.json"]) {
      try { tasksJson = JSON.parse(contents["tasks.json"]); } catch {}
    }

    this.contents = contents;
    this.fileNames = fileNames;
    this.meta = meta;
    this.sessionsJson = sessionsJson;
    this.tasksJson = tasksJson;
    this.rebuildModel();

    // Default initial selection ONLY when nothing is selected yet; never override user selection on updates.
    // Prioritize nodes awaiting human confirmation or in error state; otherwise select the latest node.
    if (!this.hasPickedManually && !this.selectedNodeId && this.model?.flow?.nodes?.length) {
      const nodes = this.model.flow.nodes;
      const attentionNode = [...nodes]
        .reverse()
        .find((n) => n.status === "等待人工确认" || n.status === "异常");
      const target = attentionNode || nodes.at(-1);
      if (target) {
        this.selectedNodeId = target.task_id;
        this.activeTab = target.type === "TASK" ? "in" : "out";
        this.pendingScrollToSelected = true;
      }
    }
  }

  isFlowAtBottom() {
    try {
      const cs = this.flowScroll.content_size();
      const vp = this.flowScroll.viewport_size();
      const off = this.flowScroll.offset();
      if (!cs || cs.height <= 0 || !vp || vp.height <= 0) return true;
      return off.y + vp.height >= cs.height - 28;
    } catch {
      return true;
    }
  }

  scrollFlowToBottom(cx) {
    this.hasNewNodesNotice = false;
    this.pendingScrollToBottom = false;
    try {
      if (typeof this.flowScroll.scroll_to_bottom === "function") {
        this.flowScroll.scroll_to_bottom();
      } else if (this.renderedFlowItemCount > 0) {
        this.flowScroll.scroll_to_item(this.renderedFlowItemCount - 1);
      }
    } catch {}
    if (cx) cx.notify();
  }

  rebuildModel() {
    const entry = this.runs.find((r) => r.task_id === this.selectedTaskId);
    if (!entry) {
      this.model = null;
      return;
    }
    const live = terminals();
    const now = Date.now();
    const liveAddrs = new Set();
    for (const t of live) {
      if (t.address) liveAddrs.add(t.address);
      if (t.status === "blocked") {
        if (!this.blockedSince[t.address]) this.blockedSince[t.address] = now;
      } else {
        delete this.blockedSince[t.address];
        delete this.blockedPreview[t.address];
      }
      if (t.state === "live" && t.status === "working") {
        if (!this.workingSince[t.address]) this.workingSince[t.address] = now;
      } else if (t.address) {
        delete this.workingSince[t.address];
      }
    }
    for (const addr of Object.keys(this.workingSince)) {
      if (!liveAddrs.has(addr)) delete this.workingSince[addr];
    }

    this.model = buildTaskModel({
      taskId: entry.task_id,
      runDir: entry.run_dir,
      fileNames: this.fileNames || [],
      contents: this.contents || {},
      meta: this.meta,
      sessionsJson: this.sessionsJson,
      tasksJson: this.tasksJson,
      liveTerminals: live,
      blockedSinceMap: this.blockedSince,
      workingSinceMap: this.workingSince,
      now,
    });

    // Detect newly appended nodes without altering current selection or open detail
    const nextNodes = this.model?.flow?.nodes || [];
    if (this.knownNodeIds.size === 0) {
      for (const n of nextNodes) this.knownNodeIds.add(n.task_id);
    } else {
      let hasAdded = false;
      for (const n of nextNodes) {
        if (!this.knownNodeIds.has(n.task_id)) {
          this.knownNodeIds.add(n.task_id);
          hasAdded = true;
        }
      }
      if (hasAdded) {
        if (this.isFlowAtBottom()) {
          this.pendingScrollToBottom = true;
          this.hasNewNodesNotice = false;
        } else {
          this.hasNewNodesNotice = true;
        }
      }
    }
  }

  pollBlockedPreviews(cx) {
    if (!this.model) return;
    const allNodes = [
      ...(this.model.flow?.nodes || []),
      ...(this.model.flow?.auxNodes || []),
    ];
    const blockedNodes = allNodes.filter(
      (n) => n.status === "等待人工确认" && n.isAlive && n.terminalId
    );
    if (!blockedNodes.length) return;
    cx.spawn(async (cx) => {
      for (const n of blockedNodes) {
        try {
          const r = await hc(["read", n.terminalId, "--lines", "15"]);
          if (r.code === 0) this.blockedPreview[n.terminalId] = r.stdout.trim();
        } catch {}
      }
      cx.notify();
    });
  }

  fetchLiveTerminal(terminalId, lines, cx) {
    if (!terminalId) return;
    this.liveTerminalId = terminalId;
    this.liveOutput = "正在读取终端输出…";
    cx.notify();
    cx.spawn(async (cx) => {
      try {
        const r = await hc(["read", terminalId, "--lines", String(lines)]);
        this.liveOutput = r.code === 0 ? (r.stdout || "(空输出)") : (r.stderr || "读取失败");
      } catch (e) {
        this.liveOutput = `读取失败: ${String(e)}`;
      }
      cx.notify();
    });
  }

  submitSend(cx) {
    const node = this.selectedNode();
    const text = this.sendText.trim();
    if (!node?.isAlive || !node.terminalId || !text) return;
    const targetId = node.terminalId;
    cx.spawn(async (cx) => {
      try {
        const r = await hc(["send", targetId, text]);
        if (r.code === 0) {
          this.sendNotice = `已发送到 ${targetId}`;
          this.sendText = "";
          this.sendInput.set_value("");
          this.showSend = false;
        } else {
          this.sendNotice = `发送失败: ${r.stderr || r.stdout}`;
        }
      } catch (e) {
        this.sendNotice = `发送异常: ${String(e)}`;
      }
      cx.notify();
    });
  }

  findNodeById(nodeId) {
    if (!nodeId || !this.model?.flow) return null;
    return (
      (this.model.flow.nodes || []).find((n) => n.task_id === nodeId) ||
      (this.model.flow.auxNodes || []).find((n) => n.task_id === nodeId) ||
      null
    );
  }

  selectedNode() {
    return this.findNodeById(this.selectedNodeId);
  }

  selectNode(node, cx, preferredTab = null) {
    if (!node) return;
    this.hasPickedManually = true;
    this.selectedNodeId = node.task_id;
    this.showSend = false;
    this.sendNotice = null;
    if (preferredTab) {
      this.activeTab = preferredTab;
    } else if (node.liveOnly) {
      this.activeTab = "live";
    } else if (node.type === "TASK") {
      this.activeTab = "in";
    } else if (node.type === "FINAL") {
      this.activeTab = "out";
    } else if (this.activeTab === "live" && !node.isAlive) {
      this.activeTab = "out";
    }
    if (this.activeTab === "live" && node.isAlive && node.terminalId) {
      this.fetchLiveTerminal(node.terminalId, 120, cx);
      return;
    }
    cx.notify();
  }

  openReviewFromFailEdge(edge, cx) {
    if (!edge?.reviewTaskId) return;
    const revNode = this.findNodeById(edge.reviewTaskId);
    if (!revNode) return;
    // Ensure the target review round is visible if currently folded
    if (revNode.round && this.model?.flow) {
      const seg = buildWideFlowBlocks(this.model.flow, {
        windowMode: this.wideWindowMode,
        onlyActive: this.onlyActive,
        foldThreshold: AUTO_FOLD_ROUND_THRESHOLD,
      });
      if (seg.canFold) {
        const inHead = seg.headRounds.some((b) => b.round === revNode.round);
        const inTail = seg.tailRounds.some((b) => b.round === revNode.round);
        if (inHead && this.wideWindowMode === "tail") this.wideWindowMode = "head";
        else if (inTail && this.wideWindowMode === "head") this.wideWindowMode = "tail";
      }
    }
    this.selectNode(revNode, cx, "out");
  }

  openNarrowFlow(cx) {
    this.narrowFlowOpen = true;
    this.showOverflowMenu = false;
    this.showRunPicker = false;
    this.narrowFocusNodeId = this.selectedNodeId;
    this.pendingScrollNarrowToSelected = true;
    this.handle.focus();
    cx.notify();
  }

  closeNarrowFlow(cx) {
    this.narrowFlowOpen = false;
    this.narrowFocusNodeId = null;
    cx.notify();
  }

  narrowFlowNodes() {
    const flow = this.model?.flow;
    if (!flow) return [];
    const base = flow.nodes || [];
    const visible = this.onlyActive
      ? base.filter((n) => n.status === "进行中" || n.status === "等待人工确认" || n.status === "异常")
      : base;
    const aux = flow.auxNodes || [];
    return [...visible, ...aux];
  }

  handleKeyDown(event, cx) {
    const key = event?.key || "";
    if (this.showOverflowMenu && key === "escape") {
      this.showOverflowMenu = false;
      cx.stop_propagation();
      cx.notify();
      return;
    }
    if (this.showRunPicker && key === "escape") {
      this.showRunPicker = false;
      cx.stop_propagation();
      cx.notify();
      return;
    }
    if (!this.isNarrow() || !this.narrowFlowOpen) return;

    const list = this.narrowFlowNodes();
    if (!list.length) {
      if (key === "escape") {
        this.closeNarrowFlow(cx);
        cx.stop_propagation();
      }
      return;
    }

    if (key === "escape") {
      this.closeNarrowFlow(cx);
      cx.stop_propagation();
      return;
    }

    const curId = this.narrowFocusNodeId || this.selectedNodeId || list.at(-1)?.task_id;
    let idx = list.findIndex((n) => n.task_id === curId);
    if (idx < 0) idx = list.length - 1;

    if (key === "up") {
      const nextIdx = Math.max(0, idx - 1);
      this.narrowFocusNodeId = list[nextIdx].task_id;
      this.pendingScrollNarrowToSelected = true;
      cx.stop_propagation();
      cx.notify();
    } else if (key === "down") {
      const nextIdx = Math.min(list.length - 1, idx + 1);
      this.narrowFocusNodeId = list[nextIdx].task_id;
      this.pendingScrollNarrowToSelected = true;
      cx.stop_propagation();
      cx.notify();
    } else if (key === "enter") {
      const target = list[idx];
      if (target) {
        this.narrowFlowOpen = false;
        this.narrowFocusNodeId = null;
        this.selectNode(target, cx, target.liveOnly ? "live" : target.type === "TASK" ? "in" : "out");
      }
      cx.stop_propagation();
    }
  }

  resolveMarkdownForTab(node) {
    const c = this.contents || {};
    if (!node) {
      return { title: "", text: "_请选择上方任务节点_" };
    }
    if (node.liveOnly) {
      return {
        title: `${node.title} (${node.terminalId || ""})`,
        text: `_无标签临时子终端（parent: \`${node.parentTerminalId || "未知"}\`），无磁盘交接产物，请切换到「终端 (Live)」Tab 查看实时输出。_`,
      };
    }
    if (node.type === "TASK") {
      return {
        title: node.content.inFile || "task.md",
        text: c["task.md"] || "_尚无 task.md_",
      };
    }
    if (node.type === "FINAL") {
      return {
        title: node.content.outFile || "final.md",
        text: c["final.md"] || "_尚无结项报告 final.md_",
      };
    }
    if (this.activeTab === "in") {
      const f = node.content.inFile;
      return {
        title: f || `${node.actorId || node.type.toLowerCase()}-prompt-r${node.round || 1}.md`,
        text: f ? c[f] || "_空文件_" : "_缺失本轮输入 Prompt 文件_",
      };
    }
    const f = node.content.outFile;
    return {
      title: f || `${node.actorId || node.type.toLowerCase()}-r${node.round || 1}.md`,
      text: f ? c[f] || "_空文件_" : "_本轮尚未产出报告_",
    };
  }

  sessionPaletteColor(t, colorIdx) {
    // Dedicated session colors distinct from status semantic colors (accent/success/warning/error)
    const palette = [
      "#a78bfa",
      "#f472b6",
      "#38bdf8",
      "#c084fc",
      "#fb7185",
      "#2dd4bf",
    ];
    if (colorIdx === null || colorIdx === undefined) return t.dim;
    return palette[colorIdx % palette.length];
  }

  statusStyle(t, status) {
    switch (status) {
      case "进行中":
        return { fg: t.accent || t.working, bg: "#00000000", border: t.accent || t.working };
      case "PASS":
      case "完成":
        return { fg: t.done, bg: "#00000000", border: t.done };
      case "等待人工确认":
        return { fg: t.ansi3 || "#e5c07b", bg: "#00000000", border: t.ansi3 || "#e5c07b" };
      case "FAIL":
      case "异常":
        return { fg: t.ansi1 || t.blocked, bg: "#00000000", border: t.ansi1 || t.blocked };
      default:
        return { fg: t.muted, bg: "#00000000", border: t.border };
    }
  }

  statusBadge(t, node) {
    const st = this.statusStyle(t, node.status);
    const elapsed = node.status === "进行中" && node.startedAt ? formatElapsed(node.startedAt) : "";
    return h_flex()
      .flex_none()
      .px(4)
      .py(1)
      .gap(4)
      .items_center()
      .when(node.status === "进行中", (el) =>
        el.child(svg("mods/workspace-chrome/spinner.svg").size(10).flex_none().text_color(st.fg).spin(900))
      )
      .child(
        div()
          .text_size(11)
          .font_semibold()
          .text_color(st.fg)
          .child(node.status)
      )
      .when(Boolean(elapsed), (el) =>
        el.child(
          div()
            .text_size(9.5)
            .text_color(t.muted)
            .child(elapsed)
        )
      )
      .when(node.rawStatus === "done-alive", (el) =>
        el.child(
          div()
            .text_size(9.5)
            .text_color(t.dim)
            .child("·活")
        )
      );
  }

  pill(t, text, fg, bg) {
    return div()
      .px(6)
      .py(2)
      .rounded(5)
      .bg(bg)
      .text_size(11)
      .font_medium()
      .text_color(fg)
      .flex_none()
      .child(text);
  }

  statusGlyph(status) {
    switch (status) {
      case "PASS":
      case "完成":
        return "✓";
      case "FAIL":
        return "✗";
      case "等待人工确认":
      case "异常":
        return "!";
      case "进行中":
        return "·";
      default:
        return "";
    }
  }

  renderTaskPickerTrigger(t, activeRun, { fullFlex = false } = {}) {
    return h_flex()
      .id("btn-run-picker")
      .min_w(0)
      .when(fullFlex, (el) => el.flex_1())
      .px(8)
      .py(4)
      .rounded(6)
      .gap(5)
      .items_center()
      .cursor_pointer()
      .bg(this.showRunPicker ? t.selected : t.raised)
      .hover((s) => s.bg(t.hover))
      .on_click((_e, cx) => {
        this.showRunPicker = !this.showRunPicker;
        this.showOverflowMenu = false;
        if (this.showRunPicker) this.pathInput.focus();
        cx.notify();
      })
      .when(Boolean(activeRun?.isLive), (el) =>
        el.child(div().size(7).rounded(4).bg(t.done).flex_none())
      )
      .child(
        div()
          .min_w(0)
          .truncate()
          .text_size(12)
          .font_semibold()
          .text_color(activeRun ? t.foreground : t.muted)
          .child(activeRun?.task_id || "当前 Space 暂无 run")
      )
      .child(
        div()
          .flex_none()
          .px(5)
          .py(1)
          .rounded(4)
          .bg(t.background)
          .text_size(10.5)
          .text_color(t.muted)
          .child(`${this.runs.length}`)
      )
      .child(
        div()
          .flex_none()
          .text_size(11)
          .text_color(t.muted)
          .child(this.showRunPicker ? "▴" : "▾")
      );
  }

  renderNarrowOverflowMenuContent(t) {
    const m = this.model;
    const rev = m?.latestReview;
    const node = this.selectedNode();
    const canOperate = Boolean(node?.isAlive && node?.terminalId);
    const errCol = t.ansi1 || t.blocked;
    const warnCol = t.ansi3 || t.blocked;

    const menuRow = (id, label, rightText, rightColor, onClick, disabled = false) =>
      h_flex()
        .id(id)
        .w_full()
        .px(8)
        .py(6)
        .rounded(5)
        .gap(8)
        .items_center()
        .justify_between()
        .when(!disabled, (el) =>
          el
            .cursor_pointer()
            .hover((s) => s.bg(t.hover))
            .on_click(onClick)
        )
        .child(
          div()
            .text_size(11.5)
            .font_medium()
            .text_color(disabled ? t.dim : t.foreground)
            .child(label)
        )
        .when(Boolean(rightText), (el) =>
          el.child(
            div()
              .flex_none()
              .text_size(10.5)
              .text_color(disabled ? t.dim : rightColor || t.muted)
              .child(rightText)
          )
        );

    return v_flex()
      .id("narrow-overflow-panel")
      .flex_none()
      .w_full()
      .px(10)
      .py(8)
      .gap(4)
      .bg(t.chrome)
      .border_b(1)
      .border_color(t.border)
      // Task-level signals section
      .child(
        v_flex()
          .w_full()
          .px(8)
          .py(7)
          .gap(4)
          .rounded(6)
          .bg(t.background)
          .border_1()
          .border_color(t.border)
          .child(
            div()
              .text_size(10)
              .font_semibold()
              .text_color(t.muted)
              .child("任务级信号")
          )
          .when(Boolean(rev), (el) =>
            el.child(
              h_flex()
                .gap(8)
                .items_center()
                .child(
                  div()
                    .text_size(11)
                    .font_semibold()
                    .text_color(rev.verdict === "PASS" ? t.done : errCol)
                    .child(`R${rev.round} ${rev.verdict === "CHANGES_REQUESTED" ? "FAIL" : rev.verdict || ""}`)
                )
                .child(div().text_size(11).font_semibold().text_color(errCol).child(`P0:${rev.p0}`))
                .child(div().text_size(11).font_semibold().text_color(warnCol).child(`P1:${rev.p1}`))
                .child(div().text_size(11).font_semibold().text_color(t.accent).child(`P2:${rev.p2}`))
            )
          )
          .when(!rev, (el) =>
            el.child(div().text_size(10.5).text_color(t.dim).child("暂无评审结论"))
          )
          .when(Boolean(m?.artifactWarnings?.length), (el) =>
            el.child(
              div()
                .text_size(10.5)
                .text_color(warnCol)
                .child(`⚠ ${m.artifactWarnings.length} 项缺配对：${m.artifactWarnings[0]}`)
            )
          )
          .when(!m?.artifactWarnings?.length, (el) =>
            el.child(div().text_size(10.5).text_color(t.dim).child("无 artifact_warnings"))
          )
          .when(m?.finalMeta?.retroRecommended === true, (el) =>
            el.child(
              div()
                .text_size(10.5)
                .text_color(t.accent)
                .child(`! retro：${m.finalMeta.retroReason || "建议复盘"}`)
            )
          )
      )
      .child(
        menuRow(
          "menu-filter-active",
          "列表筛选",
          this.onlyActive ? "仅活跃" : "全部",
          t.accent,
          (_e, cx) => {
            this.onlyActive = !this.onlyActive;
            this.showOverflowMenu = false;
            cx.notify();
          }
        )
      )
      .child(
        menuRow("menu-refresh", "手动刷新", null, null, (_e, cx) => {
          this.showOverflowMenu = false;
          this.reloadAll(cx);
        })
      )
      .child(div().w_full().h(1).my(2).bg(t.border))
      .child(
        menuRow(
          "menu-keep",
          "Keep 保活终端",
          canOperate ? node.terminalId : "无活终端",
          t.muted,
          (_e, cx) => {
            this.showOverflowMenu = false;
            run("terminal.keep", { terminal: node.terminalId, place: "right" });
            cx.notify();
          },
          !canOperate
        )
      )
      .child(
        menuRow(
          "menu-capture",
          "Capture 采集输出",
          canOperate ? "300行" : "无活终端",
          t.muted,
          (_e, cx) => {
            this.showOverflowMenu = false;
            this.narrowFlowOpen = false;
            this.activeTab = "live";
            this.fetchLiveTerminal(node.terminalId, 300, cx);
          },
          !canOperate
        )
      );
  }

  renderTopBar(t, otherAlertNode = null) {
    const m = this.model;
    const rev = m?.latestReview;
    const sp = this.currentSpace();
    const activeRun = this.runs.find((r) => r.task_id === this.selectedTaskId) || null;
    const narrow = this.isNarrow();

    if (narrow) {
      const hasSignals = Boolean(
        m && (m.counts.blocked > 0 || m.artifactWarnings.length > 0 || m.finalMeta.retroRecommended === true)
      );
      const trigger = h_flex()
        .id("btn-overflow-menu")
        .flex_none()
        .w(28)
        .h(28)
        .rounded(6)
        .items_center()
        .justify_center()
        .cursor_pointer()
        .bg(this.showOverflowMenu ? t.selected : t.raised)
        .border_1()
        .border_color(hasSignals ? withAlpha(t.ansi3 || t.accent, "88") : t.border)
        .hover((s) => s.bg(t.hover))
        .on_click((_e, cx) => {
          this.showOverflowMenu = !this.showOverflowMenu;
          this.showRunPicker = false;
          cx.notify();
        })
        .child(
          div()
            .text_size(14)
            .font_bold()
            .text_color(this.showOverflowMenu ? t.foreground : t.muted)
            .child("⋯")
        );

      return h_flex()
        .h(38)
        .flex_none()
        .px(10)
        .gap(8)
        .items_center()
        .bg(t.chrome)
        .border_b(1)
        .border_color(t.border)
        .child(
          h_flex()
            .flex_1()
            .min_w(0)
            .gap(6)
            .items_center()
            .when(this.demoMode, (el) =>
              el.child(this.pill(t, "DEMO", t.accent, withAlpha(t.accent, "24")))
            )
            .child(this.renderTaskPickerTrigger(t, activeRun))
        )
        .child(trigger);
    }

    const errCol = t.ansi1 || t.blocked;
    const warnCol = t.ansi3 || t.blocked;

    return h_flex()
      .h(38)
      .flex_none()
      .px(10)
      .gap(6)
      .items_center()
      .bg(t.chrome)
      .border_b(1)
      .border_color(t.border)
      .when(this.demoMode, (el) =>
        el.child(this.pill(t, "DEMO", t.accent, withAlpha(t.accent, "24")))
      )
      .when(!this.demoMode && this.rootWidth >= 840 && Boolean(sp?.name), (el) =>
        el.child(this.pill(t, `Space: ${sp.name}`, t.muted, t.background))
      )
      .child(this.renderTaskPickerTrigger(t, activeRun))
      .child(div().flex_1().min_w(4))
      .when(Boolean(m), (el) =>
        el.child(
          h_flex()
            .gap(5)
            .items_center()
            .flex_none()
            .when(Boolean(rev), (e2) =>
              e2.child(
                this.pill(
                  t,
                  `R${rev.round} ${rev.verdict === "CHANGES_REQUESTED" ? "FAIL" : rev.verdict || ""} · P0:${rev.p0} P1:${rev.p1} P2:${rev.p2}`,
                  rev.verdict === "PASS" ? t.done : errCol,
                  withAlpha(rev.verdict === "PASS" ? t.done : errCol, "22")
                )
              )
            )
            .when(Boolean(otherAlertNode), (e2) =>
              e2.child(
                div()
                  .id("wide-alert-jump")
                  .flex_none()
                  .px(6)
                  .py(2)
                  .rounded(5)
                  .cursor_pointer()
                  .bg(withAlpha(warnCol, "26"))
                  .text_size(11)
                  .font_medium()
                  .text_color(warnCol)
                  .hover((s) => s.bg(withAlpha(warnCol, "38")))
                  .on_click((_e, cx) => {
                    this.selectNode(
                      otherAlertNode,
                      cx,
                      otherAlertNode.status === "等待人工确认" || otherAlertNode.liveOnly ? "live" : "out"
                    );
                  })
                  .child(
                    `! ${otherAlertNode.task_id} ${otherAlertNode.status === "等待人工确认" ? "待确认" : "异常"}`
                  )
              )
            )
            .when(m.artifactWarnings.length > 0, (e2) =>
              e2.child(this.pill(t, `${m.artifactWarnings.length} 缺配对`, warnCol, withAlpha(warnCol, "24")))
            )
            .when(m.finalMeta.retroRecommended === true, (e2) =>
              e2.child(this.pill(t, "! retro", t.accent, withAlpha(t.accent, "24")))
            )
        )
      )
      .child(
        div()
          .id("btn-filter-active")
          .flex_none()
          .px(7)
          .py(3)
          .rounded(6)
          .cursor_pointer()
          .text_size(11)
          .bg(this.onlyActive ? t.selected : t.raised)
          .text_color(this.onlyActive ? t.foreground : t.muted)
          .hover((s) => s.bg(t.hover))
          .on_click((_e, cx) => {
            this.onlyActive = !this.onlyActive;
            cx.notify();
          })
          .child(this.onlyActive ? "仅活跃" : "全部")
      )
      .when(Boolean(m), (el) =>
        el.child(
          div()
            .id("btn-compact-graph-toggle")
            .flex_none()
            .px(7)
            .py(3)
            .rounded(6)
            .cursor_pointer()
            .text_size(11)
            .bg(this.compactGraphCollapsed ? t.selected : t.raised)
            .text_color(this.compactGraphCollapsed ? t.foreground : t.muted)
            .hover((s) => s.bg(t.hover).text_color(t.foreground))
            .on_click((_e, cx) => {
              this.compactGraphCollapsed = !this.compactGraphCollapsed;
              cx.notify();
            })
            .child(this.compactGraphCollapsed ? "展开" : "收起")
        )
      )
      .child(
        div()
          .id("btn-refresh")
          .flex_none()
          .px(7)
          .py(3)
          .rounded(6)
          .cursor_pointer()
          .text_size(11)
          .bg(t.raised)
          .text_color(t.muted)
          .hover((s) => s.bg(t.hover).text_color(t.foreground))
          .on_click((_e, cx) => this.reloadAll(cx))
          .child("刷新")
      );
  }

  renderNarrowAlertBanner(t, otherAlertNode) {
    if (!otherAlertNode) return null;
    const isBlocked = otherAlertNode.status === "等待人工确认";
    const tint = isBlocked ? t.ansi3 || t.blocked : t.ansi1 || t.blocked;
    return h_flex()
      .flex_none()
      .px(10)
      .py(6)
      .gap(8)
      .items_center()
      .justify_between()
      .bg(withAlpha(tint, "1c"))
      .border_b(1)
      .border_color(withAlpha(tint, "66"))
      .child(
        h_flex()
          .flex_1()
          .min_w(0)
          .gap(6)
          .items_center()
          .child(div().flex_none().text_size(11.5).font_bold().text_color(tint).child("!"))
          .child(
            div()
              .min_w(0)
              .truncate()
              .text_size(11.5)
              .font_medium()
              .text_color(tint)
              .child(
                `${otherAlertNode.task_id} ${isBlocked ? "等待人工确认 (blocked)" : "执行异常"}`
              )
          )
      )
      .child(
        div()
          .id("btn-narrow-alert-jump")
          .flex_none()
          .px(8)
          .py(2)
          .rounded(4)
          .cursor_pointer()
          .bg(withAlpha(tint, "2c"))
          .border_1()
          .border_color(withAlpha(tint, "88"))
          .text_size(11)
          .font_semibold()
          .text_color(tint)
          .hover((s) => s.bg(withAlpha(tint, "40")))
          .on_click((_e, cx) => {
            this.selectNode(
              otherAlertNode,
              cx,
              isBlocked || otherAlertNode.liveOnly ? "live" : "out"
            );
          })
          .child("查看")
      );
  }

  renderNarrowStepperBar(t) {
    const nodes = this.narrowFlowNodes();
    if (!nodes.length) {
      return h_flex()
        .h(36)
        .flex_none()
        .px(10)
        .items_center()
        .justify_between()
        .bg(t.chrome)
        .border_b(1)
        .border_color(t.border)
        .child(
          div()
            .text_size(11)
            .text_color(t.dim)
            .child(this.onlyActive ? "当前无进行中或待确认节点" : "暂无已发生的任务节点")
        )
        .child(
          div()
            .id("btn-open-narrow-flow-empty")
            .flex_none()
            .px(7)
            .py(3)
            .rounded(4)
            .cursor_pointer()
            .bg(t.raised)
            .text_size(11)
            .text_color(t.accent)
            .hover((s) => s.bg(t.hover))
            .on_click((_e, cx) => this.openNarrowFlow(cx))
            .child("全流程 ▾")
        );
    }

    let selIdx = nodes.findIndex((n) => n.task_id === this.selectedNodeId);
    if (selIdx < 0) selIdx = nodes.length - 1;
    const canPrev = selIdx > 0;
    const canNext = selIdx < nodes.length - 1;

    const ultraCompact = this.rootWidth > 0 && this.rootWidth < 380;
    const reserved = ultraCompact ? 116 : 162;
    const availableWidth = Math.max(96, (this.rootWidth || 420) - reserved);
    const items = computeNarrowStepperItems(nodes, nodes[selIdx]?.task_id, availableWidth);

    const arrowBtn = (id, label, enabled, onClick) =>
      h_flex()
        .id(id)
        .flex_none()
        .w(24)
        .h(24)
        .rounded(4)
        .items_center()
        .justify_center()
        .border_1()
        .border_color(enabled ? t.border : withAlpha(t.border, "55"))
        .bg(t.background)
        .text_size(12)
        .text_color(enabled ? t.foreground : t.dim)
        .when(enabled, (el) => el.cursor_pointer().hover((s) => s.bg(t.hover)).on_click(onClick))
        .child(label);

    return h_flex()
      .h(36)
      .flex_none()
      .w_full()
      .min_w(0)
      .px(8)
      .gap(6)
      .items_center()
      .justify_between()
      .overflow_hidden()
      .whitespace_nowrap()
      .bg(t.chrome)
      .border_b(1)
      .border_color(t.border)
      .child(
        h_flex()
          .flex_1()
          .min_w(0)
          .gap(4)
          .items_center()
          .overflow_hidden()
          .child(
            arrowBtn("btn-step-prev", "‹", canPrev, (_e, cx) => {
              if (canPrev) this.selectNode(nodes[selIdx - 1], cx);
            })
          )
          .child(
            h_flex()
              .min_w(0)
              .gap(4)
              .items_center()
              .overflow_hidden()
              .children(
                items.map((item, idx) => {
                  if (item.kind === "merged") {
                    return div()
                      .id(`stepper-merged-${item.side}-${idx}`)
                      .flex_none()
                      .px(6)
                      .py(2)
                      .rounded(4)
                      .cursor_pointer()
                      .border_1()
                      .border_dashed()
                      .border_color(t.border)
                      .text_size(10.5)
                      .text_color(t.muted)
                      .hover((s) => s.bg(t.hover).text_color(t.foreground))
                      .on_click((_e, cx) => this.openNarrowFlow(cx))
                      .child(item.label);
                  }
                  const n = item.node;
                  const isSel = n.task_id === this.selectedNodeId;
                  const st = this.statusStyle(t, n.status);
                  const glyph = n.type === "TASK" ? "" : this.statusGlyph(n.status);
                  return h_flex()
                    .id(`stepper-node-${n.task_id}`)
                    .flex_none()
                    .px(6)
                    .py(2)
                    .rounded(4)
                    .gap(3)
                    .items_center()
                    .cursor_pointer()
                    .when(isSel, (el) => el.border_2().border_color(t.accent || t.foreground))
                    .when(!isSel, (el) => el.border_1().border_color(t.border))
                    .bg(isSel ? t.selected : t.background)
                    .hover((s) => s.bg(t.hover))
                    .on_click((_e, cx) => this.selectNode(n, cx))
                    .child(
                      div()
                        .text_size(10.5)
                        .font_semibold()
                        .text_color(isSel ? t.foreground : t.muted)
                        .child(shortNodeLabel(n))
                    )
                    .when(Boolean(glyph), (el) =>
                      el.child(
                        div()
                          .text_size(10.5)
                          .font_bold()
                          .text_color(st.fg)
                          .child(glyph)
                      )
                    );
                })
              )
          )
          .child(
            arrowBtn("btn-step-next", "›", canNext, (_e, cx) => {
              if (canNext) this.selectNode(nodes[selIdx + 1], cx);
            })
          )
      )
      .child(
        h_flex()
          .id("btn-open-narrow-flow")
          .flex_none()
          .h(24)
          .px(ultraCompact ? 6 : 8)
          .rounded(4)
          .gap(4)
          .items_center()
          .cursor_pointer()
          .bg(withAlpha(t.accent, "1c"))
          .border_1()
          .border_color(withAlpha(t.accent, "66"))
          .hover((s) => s.bg(withAlpha(t.accent, "30")))
          .on_click((_e, cx) => this.openNarrowFlow(cx))
          .when(!ultraCompact, (el) =>
            el.child(div().text_size(10.5).font_medium().text_color(t.accent).child("全流程"))
          )
          .child(div().text_size(10.5).font_bold().text_color(t.accent).child("▾"))
      );
  }

  renderNarrowFlowOverlay(t) {
    const flow = this.model?.flow;
    const nodes = this.narrowFlowNodes();
    const realSessions = flow?.sessions || [];
    const edgeByTarget = flow?.edgeByTarget || new Map();
    const spotlight = this.highlightedSessionId || null;
    const errCol = t.ansi1 || t.blocked;
    const warnCol = t.ansi3 || t.blocked;

    const focusTargetId = this.narrowFocusNodeId || this.selectedNodeId;
    const showJumpCurrent = nodes.length > 6;

    // Build flat direct children list for ScrollHandle.scroll_to_item accuracy
    const chainChildren = [];
    let scrollTargetChildIdx = -1;

    for (let i = 0; i < nodes.length; i++) {
      const n = nodes[i];
      const isSelected = n.task_id === this.selectedNodeId;
      const isKbFocused = Boolean(this.narrowFocusNodeId && this.narrowFocusNodeId === n.task_id);
      if (n.task_id === focusTargetId) {
        scrollTargetChildIdx = chainChildren.length;
      }

      const sessColor = this.sessionPaletteColor(t, n.sessionColorIdx);
      const shortTag = n.session ? `S${n.sessionColorIdx + 1}` : "--";
      const isHit = Boolean(spotlight && n.session && n.session === spotlight);
      const isDimmed = Boolean(spotlight && (!n.session || n.session !== spotlight));
      const isEmphasis =
        n.status === "FAIL" ||
        n.status === "等待人工确认" ||
        n.status === "异常" ||
        n.status === "进行中";

      const badgeBg = n.session
        ? withAlpha(sessColor, isHit ? "3e" : isDimmed ? "10" : "24")
        : t.raised;
      const badgeFg = n.session
        ? isDimmed
          ? withAlpha(sessColor, "55")
          : sessColor
        : t.dim;
      const cardBorder = isSelected || isKbFocused
        ? t.foreground
        : n.session
        ? isHit
          ? sessColor
          : isDimmed
          ? withAlpha(t.border, "44")
          : withAlpha(sessColor, "88")
        : isDimmed
        ? withAlpha(t.border, "44")
        : t.border;
      const cardBg = isHit
        ? withAlpha(sessColor, "1c")
        : isSelected
        ? t.selected
        : isDimmed
        ? withAlpha(t.background, "88")
        : isEmphasis
        ? t.raised
        : t.background;

      const cardTitle =
        n.type === "TASK" || n.type === "FINAL"
          ? n.title.toUpperCase()
          : n.type === "AUX"
          ? `AUX · ${n.title}`
          : `${n.title}${n.round ? ` R${n.round}` : ""}`;

      const revSum = n.reviewSummary;
      const hasFailSub = n.status === "FAIL" && Boolean(revSum);
      const hasBlockedSub = n.status === "等待人工确认";
      const hasRunningSub = n.status === "进行中";
      const hasErrorSub = n.status === "异常";

      chainChildren.push(
        h_flex()
          .id(`vflow-card-${n.task_id}`)
          .w_full()
          .max_w(420)
          .flex_none()
          .rounded(7)
          .overflow_hidden()
          .items_stretch()
          .cursor_pointer()
          .when(isSelected || isKbFocused, (el) => el.border_2())
          .when(!isSelected && !isKbFocused, (el) => el.border_1())
          .border_color(cardBorder)
          .bg(cardBg)
          .hover((s) => s.bg(t.hover))
          .on_click((_e, cx) => {
            this.narrowFlowOpen = false;
            this.narrowFocusNodeId = null;
            this.selectNode(n, cx, n.liveOnly ? "live" : n.type === "TASK" ? "in" : "out");
          })
          // Left 30px fixed colored Session badge
          .child(
            v_flex()
              .w(30)
              .py(5)
              .flex_none()
              .items_center()
              .justify_center()
              .gap(1)
              .bg(badgeBg)
              .border_r(1)
              .border_color(n.session ? withAlpha(sessColor, isHit ? "aa" : isDimmed ? "22" : "44") : t.border)
              .child(
                div()
                  .text_size(10.5)
                  .font_bold()
                  .text_color(badgeFg)
                  .child(shortTag)
              )
              .when(n.sessionReused, (el) =>
                el.child(div().text_size(9).text_color(badgeFg).child("↺"))
              )
          )
          // Right card body
          .child(
            v_flex()
              .flex_1()
              .min_w(0)
              .px(10)
              .py(isEmphasis ? 8 : 6)
              .gap(4)
              .child(
                h_flex()
                  .w_full()
                  .min_w(0)
                  .gap(6)
                  .items_center()
                  .justify_between()
                  .child(
                    div()
                      .min_w(0)
                      .truncate()
                      .text_size(11.5)
                      .font_semibold()
                      .text_color(isDimmed ? t.dim : isSelected || isEmphasis ? t.foreground : t.muted)
                      .child(`${isSelected ? "› " : ""}${cardTitle}`)
                  )
                  .child(this.statusBadge(t, n))
              )
              .when(hasFailSub, (el) =>
                el.child(
                  h_flex()
                    .w_full()
                    .min_w(0)
                    .gap(8)
                    .items_center()
                    .justify_between()
                    .child(
                      h_flex()
                        .gap(8)
                        .items_center()
                        .flex_none()
                        .child(div().text_size(10.5).font_semibold().text_color(isDimmed ? t.dim : errCol).child(`P0:${revSum.p0}`))
                        .child(div().text_size(10.5).font_semibold().text_color(isDimmed ? t.dim : warnCol).child(`P1:${revSum.p1}`))
                        .child(div().text_size(10.5).font_semibold().text_color(isDimmed ? t.dim : t.accent).child(`P2:${revSum.p2}`))
                    )
                    .child(
                      div()
                        .min_w(0)
                        .truncate()
                        .text_size(10)
                        .text_color(t.dim)
                        .child(n.content?.outFile || "")
                    )
                )
              )
              .when(hasBlockedSub, (el) =>
                el.child(
                  h_flex()
                    .w_full()
                    .min_w(0)
                    .gap(8)
                    .items_center()
                    .justify_between()
                    .child(
                      div()
                        .min_w(0)
                        .truncate()
                        .text_size(10.5)
                        .text_color(isDimmed ? t.dim : warnCol)
                        .child(n.reportMsg || "终端等待确认 · 需人工处理")
                    )
                    .when(Boolean(n.session), (e2) =>
                      e2.child(div().flex_none().text_size(10).text_color(t.dim).child(n.sessionLabel))
                    )
                )
              )
              .when(hasRunningSub, (el) =>
                el.child(
                  h_flex()
                    .w_full()
                    .min_w(0)
                    .gap(8)
                    .items_center()
                    .justify_between()
                    .child(
                      div()
                        .min_w(0)
                        .truncate()
                        .text_size(10.5)
                        .text_color(t.dim)
                        .child(n.liveOnly ? `parent: ${n.parentTerminalId}` : "正在执行中 · 点击查看详情或 Live")
                    )
                    .when(Boolean(n.session), (e2) =>
                      e2.child(div().flex_none().text_size(10).text_color(t.dim).child(n.sessionLabel))
                    )
                )
              )
              .when(hasErrorSub, (el) =>
                el.child(
                  div()
                    .w_full()
                    .min_w(0)
                    .truncate()
                    .text_size(10.5)
                    .text_color(isDimmed ? t.dim : errCol)
                    .child(
                      n.unparsedReviewVerdict
                        ? "评审报告未解析出结论 · 点击查看原文"
                        : "终端异常或退出无产出"
                    )
                )
              )
          )
      );

      // Connector to next node (rework annotated inline on downward arrow, never a backward loop)
      if (i < nodes.length - 1) {
        const nextNode = nodes[i + 1];
        const edgeToNext = edgeByTarget.get(nextNode.task_id);
        const isRework =
          edgeToNext?.kind === "fail" ||
          (n.status === "FAIL" && nextNode.type === "FIX" && nextNode.round);
        const isAuxBreak = !n.liveOnly && nextNode.liveOnly;

        chainChildren.push(
          h_flex()
            .id(`vflow-conn-${i}`)
            .w_full()
            .max_w(420)
            .flex_none()
            .py(3)
            .gap(6)
            .items_center()
            .justify_center()
            .when(isAuxBreak, (el) =>
              el.child(div().text_size(10).text_color(t.dim).child("── 临时子终端 ──"))
            )
            .when(!isAuxBreak, (el) =>
              el
                .child(div().text_size(11).text_color(isRework ? errCol : t.dim).child("↓"))
                .when(isRework, (e2) =>
                  e2.child(
                    div()
                      .px(6)
                      .py(1)
                      .rounded(4)
                      .bg(withAlpha(errCol, "1c"))
                      .border_1()
                      .border_color(withAlpha(errCol, "55"))
                      .text_size(10)
                      .font_semibold()
                      .text_color(errCol)
                      .child(`返修 R${nextNode.round || ""}`)
                  )
                )
            )
        );
      }
    }

    if (this.pendingScrollNarrowToSelected && scrollTargetChildIdx >= 0) {
      this.pendingScrollNarrowToSelected = false;
      try {
        this.narrowFlowScroll.scroll_to_item(scrollTargetChildIdx);
      } catch {}
    }

    return v_flex()
      .flex_1()
      .w_full()
      .min_h(0)
      .min_w(0)
      .bg(t.chrome)
      // Single-line legend bar
      .child(
        h_flex()
          .flex_none()
          .w_full()
          .min_w(0)
          .px(10)
          .py(6)
          .gap(6)
          .items_center()
          .justify_between()
          .bg(t.chrome)
          .border_b(1)
          .border_color(t.border)
          .child(
            h_flex()
              .flex_1()
              .min_w(0)
              .gap(5)
              .items_center()
              .overflow_hidden()
              .whitespace_nowrap()
              .child(div().flex_none().text_size(10.5).text_color(t.dim).child("Session:"))
              .when(realSessions.length === 0, (el) =>
                el.child(div().text_size(10.5).text_color(t.dim).child("无绑定"))
              )
              .children(
                realSessions.map((s) => {
                  const col = this.sessionPaletteColor(t, s.colorIdx);
                  const isLocked = this.highlightedSessionId === s.id;
                  return h_flex()
                    .id(`narrow-sess-legend-${s.colorIdx}-${s.id}`)
                    .flex_none()
                    .px(6)
                    .py(2)
                    .rounded(4)
                    .gap(4)
                    .items_center()
                    .cursor_pointer()
                    .border_1()
                    .border_color(isLocked ? col : withAlpha(col, "44"))
                    .bg(withAlpha(col, isLocked ? "36" : "14"))
                    .hover((st) => st.bg(withAlpha(col, "2a")))
                    .on_click((_e, cx) => {
                      this.highlightedSessionId = this.highlightedSessionId === s.id ? null : s.id;
                      cx.notify();
                    })
                    .child(div().size(6).rounded(3).flex_none().bg(col))
                    .child(
                      div()
                        .text_size(10)
                        .font_semibold()
                        .text_color(isLocked ? t.foreground : col)
                        .child(`S${s.colorIdx + 1}${this.rootWidth >= 420 ? ` ${s.label}` : ""}${s.reused ? ` ×${s.count}` : ""}`)
                    );
                })
              )
          )
          .child(
            h_flex()
              .flex_none()
              .gap(5)
              .items_center()
              .when(showJumpCurrent && scrollTargetChildIdx >= 0, (el) =>
                el.child(
                  div()
                    .id("btn-narrow-jump-current")
                    .flex_none()
                    .px(6)
                    .py(3)
                    .rounded(4)
                    .cursor_pointer()
                    .bg(t.raised)
                    .text_size(10.5)
                    .text_color(t.accent)
                    .hover((s) => s.bg(t.hover))
                    .on_click((_e, cx) => {
                      this.narrowFocusNodeId = this.selectedNodeId;
                      this.pendingScrollNarrowToSelected = true;
                      cx.notify();
                    })
                    .child("回当前")
                )
              )
              .child(
                div()
                  .id("btn-close-narrow-flow")
                  .flex_none()
                  .px(8)
                  .py(3)
                  .rounded(4)
                  .cursor_pointer()
                  .bg(t.raised)
                  .border_1()
                  .border_color(t.border)
                  .text_size(10.5)
                  .font_medium()
                  .text_color(t.foreground)
                  .hover((s) => s.bg(t.hover))
                  .on_click((_e, cx) => this.closeNarrowFlow(cx))
                  .child("收起 ▴")
              )
          )
      )
      // Vertical chain scroll container (direct children so scroll_to_item hits exact card index)
      .child(
        v_flex()
          .id("narrow-flow-scroll")
          .track_scroll(this.narrowFlowScroll)
          .flex_1()
          .w_full()
          .min_h(0)
          .min_w(0)
          .overflow_y_scrollbar()
          .px(12)
          .py(10)
          .items_center()
          .children(
            chainChildren.length
              ? chainChildren
              : [
                  div()
                    .py(16)
                    .text_size(12)
                    .text_color(t.dim)
                    .child("暂无可展示的任务节点"),
                ]
          )
      );
  }

  renderNarrowBottomBar(t, node) {
    if (!node?.isAlive || !node?.terminalId) return null;
    const isBlocked = node.status === "等待人工确认";
    const warnCol = t.ansi3 || t.blocked;

    return v_flex()
      .flex_none()
      .w_full()
      .when(this.showSend, (el) =>
        el.child(
          h_flex()
            .flex_none()
            .px(10)
            .py(6)
            .gap(6)
            .items_center()
            .bg(t.chrome)
            .border_t(1)
            .border_color(t.border)
            .child(
              Input.new(this.sendInput)
                .flex_1()
                .min_w(0)
                .h(28)
                .px(8)
                .rounded(5)
                .border_1()
                .border_color(t.accent)
                .bg(t.background)
                .text_size(12)
                .text_color(t.foreground)
            )
            .child(
              div()
                .id("narrow-send-go")
                .flex_none()
                .px(10)
                .py(5)
                .rounded(5)
                .cursor_pointer()
                .bg(t.accent)
                .text_size(11.5)
                .font_semibold()
                .text_color(t.background)
                .on_click((_e, cx) => this.submitSend(cx))
                .child("发送")
            )
            .child(
              div()
                .id("narrow-send-cancel")
                .flex_none()
                .px(6)
                .py(4)
                .rounded(4)
                .cursor_pointer()
                .text_size(11.5)
                .text_color(t.muted)
                .hover((s) => s.bg(t.hover).text_color(t.foreground))
                .on_click((_e, cx) => {
                  this.showSend = false;
                  cx.notify();
                })
                .child("✕")
            )
        )
      )
      .when(isBlocked, (el) =>
        el.child(
          h_flex()
            .flex_none()
            .px(10)
            .py(7)
            .gap(8)
            .items_center()
            .justify_between()
            .bg(withAlpha(warnCol, "1a"))
            .border_t(1)
            .border_color(withAlpha(warnCol, "66"))
            .child(
              div()
                .flex_1()
                .min_w(0)
                .truncate()
                .text_size(11.5)
                .font_medium()
                .text_color(warnCol)
                .child("终端等待人工确认")
            )
            .child(
              div()
                .id("narrow-act-peek-blocked")
                .flex_none()
                .px(14)
                .py(6)
                .rounded(5)
                .cursor_pointer()
                .bg(warnCol)
                .text_size(11.5)
                .font_semibold()
                .text_color(t.background)
                .hover((s) => s.bg(withAlpha(warnCol, "dd")))
                .on_click(() => run("terminal.peek", { terminal: node.terminalId }))
                .child("Peek 终端")
            )
        )
      )
      .when(!isBlocked, (el) =>
        el.child(
          h_flex()
            .flex_none()
            .px(10)
            .py(7)
            .gap(8)
            .items_center()
            .bg(t.chrome)
            .border_t(1)
            .border_color(t.border)
            .child(
              h_flex()
                .id("narrow-act-send")
                .flex_1()
                .py(6)
                .rounded(5)
                .items_center()
                .justify_center()
                .cursor_pointer()
                .bg(this.showSend ? t.selected : t.raised)
                .border_1()
                .border_color(t.border)
                .text_size(11.5)
                .font_medium()
                .text_color(t.foreground)
                .hover((s) => s.bg(t.hover))
                .on_click((_e, cx) => {
                  this.showSend = !this.showSend;
                  if (this.showSend) this.sendInput.focus();
                  cx.notify();
                })
                .child("Send")
            )
            .child(
              h_flex()
                .id("narrow-act-peek")
                .flex_1()
                .py(6)
                .rounded(5)
                .items_center()
                .justify_center()
                .cursor_pointer()
                .bg(withAlpha(t.accent, "24"))
                .border_1()
                .border_color(withAlpha(t.accent, "66"))
                .text_size(11.5)
                .font_semibold()
                .text_color(t.accent)
                .hover((s) => s.bg(withAlpha(t.accent, "36")))
                .on_click(() => run("terminal.peek", { terminal: node.terminalId }))
                .child("Peek")
            )
        )
      );
  }

  renderRunPicker(t) {
    const sp = this.currentSpace();
    const spaceLabel = sp?.name || "当前工作区";
    const isAllScope = this.runScope === "all";
    return v_flex()
      .flex_none()
      .px(12)
      .py(10)
      .gap(8)
      .bg(t.chrome)
      .border_b(1)
      .border_color(t.border)
      .child(
        h_flex()
          .items_center()
          .gap(6)
          .child(
            div()
              .flex_1()
              .min_w(0)
              .truncate()
              .text_size(11.5)
              .font_semibold()
              .text_color(t.muted)
              .child(
                this.demoMode
                  ? `内置示例（${this.runs.length} 个）`
                  : isAllScope
                  ? `全部仓库的 hm run（${this.runs.length} 个）`
                  : `${spaceLabel} 的 hm run（${this.runs.length} 个）`
              )
          )
          .when(!this.demoMode, (el) =>
            el
              .child(
                div()
                  .id("btn-scope-space")
                  .flex_none()
                  .px(7)
                  .py(2)
                  .rounded(5)
                  .cursor_pointer()
                  .bg(!isAllScope ? t.selected : t.raised)
                  .text_size(10.5)
                  .text_color(!isAllScope ? t.foreground : t.muted)
                  .hover((s) => s.bg(t.hover).text_color(t.foreground))
                  .on_click((_e, cx) => {
                    if (this.runScope !== "space") {
                      this.runScope = "space";
                      this.reloadAll(cx);
                    }
                  })
                  .child("当前 Space")
              )
              .child(
                div()
                  .id("btn-scope-all")
                  .flex_none()
                  .px(7)
                  .py(2)
                  .rounded(5)
                  .cursor_pointer()
                  .bg(isAllScope ? t.selected : t.raised)
                  .text_size(10.5)
                  .text_color(isAllScope ? t.foreground : t.muted)
                  .hover((s) => s.bg(t.hover).text_color(t.foreground))
                  .on_click((_e, cx) => {
                    if (this.runScope !== "all") {
                      this.runScope = "all";
                      this.reloadAll(cx);
                    }
                  })
                  .child("全部")
              )
          )
          .child(
            div()
              .id("btn-picker-close")
              .flex_none()
              .px(7)
              .py(2)
              .rounded(5)
              .cursor_pointer()
              .bg(t.raised)
              .text_size(11)
              .text_color(t.muted)
              .hover((s) => s.bg(t.hover).text_color(t.foreground))
              .on_click((_e, cx) => {
                this.showRunPicker = false;
                cx.notify();
              })
              .child("收起")
          )
      )
      .child(
        v_flex()
          .id("run-picker-list")
          .max_h(190)
          .overflow_y_scrollbar()
          .gap(4)
          .children(
            this.runs.length
              ? this.runs.map((r, idx) => {
                  const on = r.task_id === this.selectedTaskId;
                  const isCleaned = r.status === "cleaned";
                  const isDone = r.status === "done";
                  const srcText = r.isLive
                    ? "LIVE"
                    : isCleaned
                    ? "cleaned"
                    : isDone
                    ? "done"
                    : r.status || r.source || "run";
                  const srcColor = r.isLive
                    ? t.done
                    : isCleaned
                    ? t.dim
                    : isDone
                    ? t.done
                    : t.accent;
                  return h_flex()
                    .id(`pick-run-${idx}-${r.task_id}`)
                    .px(10)
                    .py(6)
                    .rounded(6)
                    .gap(8)
                    .items_center()
                    .cursor_pointer()
                    .bg(on ? t.selected : t.background)
                    .hover((s) => s.bg(t.hover))
                    .on_click((_e, cx) => this.selectRun(r, cx))
                    .child(this.pill(t, srcText, srcColor, withAlpha(srcColor, "22")))
                    .child(
                      div()
                        .flex_none()
                        .text_size(12)
                        .font_semibold()
                        .text_color(isCleaned ? t.muted : t.foreground)
                        .child(r.task_id)
                    )
                    .child(
                      div()
                        .flex_1()
                        .min_w(0)
                        .truncate()
                        .text_size(11)
                        .text_color(t.dim)
                        .child(shortHomePath(r.run_dir || r.repo) || "（仅活终端，暂无落盘目录）")
                    )
                    .when(on, (el) =>
                      el.child(div().flex_none().text_size(11).text_color(t.accent).child("当前"))
                    );
                })
              : [
                  div()
                    .text_size(11.5)
                    .text_color(t.dim)
                    .child("未自动发现任何 hm run，可在下方输入目录路径手动加载"),
                ]
          )
      )
      .child(
        h_flex()
          .gap(8)
          .items_center()
          .child(
            Input.new(this.pathInput)
              .flex_1()
              .min_w(0)
              .h(30)
              .px(8)
              .rounded(6)
              .border_1()
              .border_color(t.border)
              .bg(t.background)
              .text_size(12)
              .text_color(t.foreground)
          )
          .child(
            div()
              .id("btn-load-custom-path")
              .flex_none()
              .px(10)
              .py(5)
              .rounded(6)
              .cursor_pointer()
              .bg(t.raised)
              .text_size(11.5)
              .font_medium()
              .text_color(t.foreground)
              .hover((s) => s.bg(t.hover))
              .on_click((_e, cx) => this.addCustomRunPath(cx))
              .child("加载路径")
          )
      )
      .when(Boolean(this.pickerNotice), (el) =>
        el.child(div().text_size(11).text_color(t.blocked).child(this.pickerNotice))
      );
  }

  renderConnector(t, edge) {
    if (!edge) return null;
    const isFail = edge.kind === "fail";
    const isPass = edge.kind === "pass";
    const errColor = t.ansi1 || t.blocked;
    const lineColor = isFail ? errColor : isPass ? t.done : t.border;
    const textColor = isFail ? errColor : isPass ? t.done : t.dim;

    if (isFail) {
      return h_flex()
        .id(`edge-${edge.id}`)
        .flex_none()
        .px(6)
        .py(3)
        .rounded(5)
        .gap(3)
        .items_center()
        .bg(withAlpha(errColor, "18"))
        .border_1()
        .border_dashed()
        .border_color(errColor)
        .cursor_pointer()
        .hover((s) => s.bg(withAlpha(errColor, "2e")))
        .on_click((_e, cx) => this.openReviewFromFailEdge(edge, cx))
        .child(
          div()
            .flex_none()
            .text_size(10.5)
            .font_bold()
            .text_color(errColor)
            .child("↩ FAIL")
        );
    }

    return h_flex()
      .id(`edge-${edge.id}`)
      .flex_none()
      .px(2)
      .gap(2)
      .items_center()
      .child(div().w(10).h(2).bg(lineColor))
      .child(
        div()
          .flex_none()
          .text_size(11)
          .font_bold()
          .text_color(textColor)
          .child("→")
      );
  }

  renderAnchorNode(t, node, focusSessionId = null) {
    const isSelected = this.selectedNodeId === node.task_id;
    const isDimmed = Boolean(focusSessionId);
    const isFinal = node.type === "FINAL";
    const accentColor = isFinal
      ? node.status === "PASS"
        ? t.done
        : t.accent
      : t.foreground;

    return h_flex()
      .id(`node-${node.task_id}`)
      .flex_none()
      .px(10)
      .py(8)
      .rounded(7)
      .gap(6)
      .items_center()
      .cursor_pointer()
      .when(isSelected, (el) => el.border_2())
      .when(!isSelected, (el) => el.border_1())
      .border_color(
        isSelected
          ? t.foreground
          : isDimmed
          ? withAlpha(t.border, "44")
          : withAlpha(accentColor, "55")
      )
      .bg(isSelected ? t.selected : isDimmed ? withAlpha(t.background, "88") : t.raised)
      .hover((s) => s.bg(t.hover))
      .on_click((_e, cx) => this.selectNode(node, cx))
      .child(
        div()
          .flex_none()
          .px(6)
          .py(1)
          .rounded(4)
          .bg(withAlpha(accentColor, isDimmed ? "10" : "20"))
          .text_size(10.5)
          .font_bold()
          .text_color(isDimmed ? t.dim : accentColor)
          .child(node.title.toUpperCase())
      )
      .when(isFinal, (el) => el.child(this.statusBadge(t, node)));
  }

  renderTaskNode(t, node, focusSessionId = null) {
    const isSelected = this.selectedNodeId === node.task_id;
    const hasFocus = Boolean(focusSessionId);
    const isSameSession = Boolean(hasFocus && node.session && node.session === focusSessionId);
    const isDimmed = Boolean(hasFocus && !isSameSession);
    const sessColor = this.sessionPaletteColor(t, node.sessionColorIdx);
    const shortTag = node.session ? `S${node.sessionColorIdx + 1}` : "--";

    const blockBg = node.session
      ? withAlpha(sessColor, isSameSession ? "3e" : isDimmed ? "10" : "24")
      : t.raised;
    const blockFg = node.session
      ? isDimmed
        ? withAlpha(sessColor, "55")
        : sessColor
      : t.dim;
    // Border color belongs to session; selection is distinguished by thicker border (border_2)
    const cardBorder = isSelected
      ? node.session && !isDimmed
        ? sessColor
        : t.foreground
      : node.session
      ? isSameSession
        ? sessColor
        : isDimmed
        ? withAlpha(t.border, "44")
        : withAlpha(sessColor, "88")
      : isDimmed
      ? withAlpha(t.border, "44")
      : t.border;
    const cardBg = isSameSession
      ? withAlpha(sessColor, "1c")
      : isSelected
      ? t.selected
      : isDimmed
      ? withAlpha(t.background, "88")
      : t.background;

    return h_flex()
      .id(`node-${node.task_id}`)
      .flex_none()
      .w(184)
      .rounded(8)
      .overflow_hidden()
      .items_stretch()
      .cursor_pointer()
      .when(isSelected, (el) => el.border_2())
      .when(!isSelected, (el) => el.border_1())
      .border_color(cardBorder)
      .bg(cardBg)
      .hover((s) => s.bg(t.hover))
      .on_click((_e, cx) => this.selectNode(node, cx))
      // Left fixed 28px color-coded Session identity block (never shifts on status update)
      .child(
        v_flex()
          .w(28)
          .py(4)
          .flex_none()
          .items_center()
          .justify_center()
          .gap(2)
          .bg(blockBg)
          .border_r(1)
          .border_color(node.session ? withAlpha(sessColor, isSameSession ? "aa" : "44") : t.border)
          .child(
            div()
              .text_size(10.5)
              .font_bold()
              .text_color(blockFg)
              .child(shortTag)
          )
          .when(node.sessionReused, (el) =>
            el.child(
              div()
                .text_size(9)
                .text_color(blockFg)
                .child("↺")
            )
          )
      )
      // Right main task body
      .child(
        v_flex()
          .flex_1()
          .min_w(0)
          .px(8)
          .py(6)
          .gap(4)
          // Row 1: Task name + Round + Status text
          .child(
            h_flex()
              .w_full()
              .min_w(0)
              .gap(4)
              .items_center()
              .child(
                div()
                  .flex_none()
                  .text_size(11.5)
                  .font_bold()
                  .text_color(isDimmed ? t.muted : t.foreground)
                  .child(node.title)
              )
              .when(Boolean(node.round), (el) =>
                el.child(
                  div()
                    .flex_none()
                    .px(4)
                    .py(1)
                    .rounded(4)
                    .bg(t.raised)
                    .text_size(9.5)
                    .font_semibold()
                    .text_color(t.muted)
                    .child(`R${node.round}`)
                )
              )
              .child(div().flex_1().min_w(0))
              .child(this.statusBadge(t, node))
          )
          // Row 2: Session ID + subtitle/counts/warnings
          .child(
            h_flex()
              .w_full()
              .min_w(0)
              .gap(5)
              .items_center()
              .child(
                div()
                  .flex_none()
                  .text_size(10)
                  .font_medium()
                  .text_color(node.session ? blockFg : t.dim)
                  .child(node.session ? node.sessionLabel : "未绑定")
              )
              .child(
                div()
                  .flex_1()
                  .min_w(0)
                  .truncate()
                  .text_size(10)
                  .text_color(node.status === "FAIL" && !isDimmed ? t.ansi1 || t.blocked : t.dim)
                  .child(node.countsText || node.subtitle || "")
              )
              .when(node.missingPrompt, (el) =>
                el.child(this.pill(t, "缺P", t.ansi3 || t.blocked, withAlpha(t.ansi3 || t.blocked, "24")))
              )
          )
      );
  }

  renderFoldedSegmentPill(t, block) {
    const hasFail = block.hasFail;
    const borderCol = hasFail ? withAlpha(t.ansi1 || t.blocked, "88") : t.border;
    return h_flex()
      .id(`fold-seg-${block.targetMode}`)
      .flex_none()
      .px(10)
      .py(7)
      .rounded(7)
      .gap(5)
      .items_center()
      .cursor_pointer()
      .border_1()
      .border_dashed()
      .border_color(borderCol)
      .bg(t.background)
      .hover((s) => s.bg(t.hover))
      .on_click((_e, cx) => {
        this.wideWindowMode = block.targetMode;
        cx.notify();
      })
      .child(
        div()
          .flex_none()
          .text_size(11)
          .font_semibold()
          .text_color(hasFail ? t.ansi1 || t.blocked : t.muted)
          .child(block.label)
      );
  }

  renderEmptyState(t) {
    const sp = this.currentSpace();
    return v_flex()
      .size_full()
      .min_w(0)
      .min_h(0)
      .bg(t.chrome)
      .p(14)
      .gap(8)
      .child(
        div()
          .text_size(12.5)
          .font_semibold()
          .text_color(t.foreground)
          .child(this.error || `当前 Space（${sp?.name || "未命名"}）暂无 hm run`)
      )
      .when(Boolean(sp?.folder), (el) =>
        el.child(
          div()
            .text_size(11)
            .text_color(t.dim)
            .child(`已检查 ${joinPath(sp.folder, PROJECT_RUNS_DIRNAME)} 及本 Space 活终端`)
        )
      )
      .child(
        h_flex()
          .pt(4)
          .gap(6)
          .child(
            div()
              .id("btn-empty-open-picker")
              .px(8)
              .py(4)
              .rounded(6)
              .cursor_pointer()
              .bg(t.raised)
              .text_size(11.5)
              .text_color(t.foreground)
              .hover((s) => s.bg(t.hover))
              .on_click((_e, cx) => {
                this.showRunPicker = true;
                this.pathInput.focus();
                cx.notify();
              })
              .child("手动加载目录…")
          )
      );
  }

  renderWorkflowGraph(t) {
    const m = this.model;
    if (!m) return this.renderEmptyState(t);

    const flow = m.flow;
    const rounds = flow?.rounds || [];
    const totalRounds = rounds.length;
    const edgeByTarget = flow?.edgeByTarget || new Map();
    // Wide & narrow unified spotlight: only active when user locks a Session legend pill
    const focusSessionId = this.highlightedSessionId || null;

    const seg = buildWideFlowBlocks(flow, {
      windowMode: this.wideWindowMode,
      onlyActive: this.onlyActive,
      foldThreshold: AUTO_FOLD_ROUND_THRESHOLD,
    });

    const items = [];
    for (let bi = 0; bi < seg.blocks.length; bi++) {
      const blk = seg.blocks[bi];
      if (bi > 0) {
        const targetId =
          blk.kind === "anchor" || blk.kind === "node"
            ? blk.node.task_id
            : blk.kind === "round-group"
            ? blk.nodes[0]?.task_id
            : blk.firstNodeId;
        const incomingEdge = targetId ? edgeByTarget.get(targetId) : null;
        if (incomingEdge) {
          items.push(this.renderConnector(t, incomingEdge));
        } else {
          items.push(
            h_flex()
              .flex_none()
              .px(2)
              .gap(2)
              .items_center()
              .child(div().w(10).h(2).bg(t.border))
              .child(div().flex_none().text_size(11).font_bold().text_color(t.dim).child("→"))
          );
        }
      }

      if (blk.kind === "anchor") {
        items.push(this.renderAnchorNode(t, blk.node, focusSessionId));
      } else if (blk.kind === "node") {
        items.push(this.renderTaskNode(t, blk.node, focusSessionId));
      } else if (blk.kind === "fold") {
        items.push(this.renderFoldedSegmentPill(t, blk));
      } else if (blk.kind === "round-group") {
        const groupChildren = [];
        for (let ni = 0; ni < blk.nodes.length; ni++) {
          const n = blk.nodes[ni];
          if (ni > 0) {
            const innerEdge = edgeByTarget.get(n.task_id);
            if (innerEdge) groupChildren.push(this.renderConnector(t, innerEdge));
          }
          groupChildren.push(this.renderTaskNode(t, n, focusSessionId));
        }
        items.push(
          h_flex()
            .id(`round-group-r${blk.round}`)
            .flex_none()
            .px(4)
            .py(3)
            .rounded(8)
            .gap(4)
            .items_center()
            .bg(withAlpha(t.raised, "22"))
            .border_1()
            .border_color(withAlpha(t.border, "55"))
            .children(groupChildren)
        );
      }
    }

    if (!items.length) {
      const activeRun = this.runs.find((r) => r.task_id === this.selectedTaskId) || null;
      const emptyMsg = this.onlyActive
        ? "当前无进行中或待确认节点"
        : activeRun?.status === "cleaned"
        ? `该任务已清理（${shortHomePath(activeRun.run_dir || activeRun.repo)}），磁盘产物已移除`
        : "暂无已发生的任务节点";
      items.push(
        div()
          .px(8)
          .py(10)
          .text_size(12)
          .text_color(t.dim)
          .child(emptyMsg)
      );
    }

    const auxNodes = flow?.auxNodes || [];

    this.renderedFlowItemCount = 1;
    if (this.pendingScrollToBottom) {
      this.pendingScrollToBottom = false;
      this.pendingScrollToSelected = false;
      try {
        this.flowScroll.scroll_to_bottom?.();
      } catch {}
    }

    // Session color legend (only when there are real bound sessions)
    const realSessions = flow?.sessions || [];

    return v_flex()
      .size_full()
      .min_h(0)
      .min_w(0)
      .bg(t.chrome)
      .border_b(1)
      .border_color(t.border)
      // Single compact header bar combining summary + session legend + fold toggle
      .child(
        h_flex()
          .flex_none()
          .px(10)
          .py(5)
          .gap(8)
          .flex_wrap()
          .items_center()
          .justify_between()
          .border_b(1)
          .border_color(t.border)
          .child(
            h_flex()
              .gap(8)
              .flex_wrap()
              .items_center()
              .child(
                div()
                  .flex_none()
                  .text_size(11)
                  .font_semibold()
                  .text_color(t.muted)
                  .child(`流程图 · ${m.counts.done}/${m.counts.total}${totalRounds > 0 ? ` · ${totalRounds}轮` : ""}`)
              )
              .when(realSessions.length > 0, (el) =>
                el
                  .child(div().w(1).h(12).bg(t.border).flex_none())
                  .child(div().text_size(10).text_color(t.dim).child("Session:"))
                  .children(
                    realSessions.map((s) => {
                      const col = this.sessionPaletteColor(t, s.colorIdx);
                      const isLocked = this.highlightedSessionId === s.id;
                      return h_flex()
                        .id(`sess-legend-${s.colorIdx}-${s.id}`)
                        .px(6)
                        .py(1)
                        .rounded(4)
                        .gap(4)
                        .items_center()
                        .cursor_pointer()
                        .border_1()
                        .border_color(isLocked ? col : withAlpha(col, "33"))
                        .bg(withAlpha(col, isLocked ? "36" : "14"))
                        .hover((st) => st.bg(withAlpha(col, "2e")))
                        .on_click((_e, cx) => {
                          this.highlightedSessionId = this.highlightedSessionId === s.id ? null : s.id;
                          cx.notify();
                        })
                        .child(div().size(6).rounded(3).flex_none().bg(col))
                        .child(
                          div()
                            .text_size(10)
                            .font_semibold()
                            .text_color(isLocked ? t.foreground : col)
                            .child(`S${s.colorIdx + 1} ${s.label}${s.reused ? ` ×${s.count}` : ""}`)
                        );
                    })
                  )
                  .when(Boolean(this.highlightedSessionId), (e2) =>
                    e2.child(
                      div()
                        .id("sess-legend-clear")
                        .px(5)
                        .py(1)
                        .rounded(4)
                        .cursor_pointer()
                        .text_size(9.5)
                        .text_color(t.dim)
                        .hover((st) => st.bg(t.hover).text_color(t.foreground))
                        .on_click((_e, cx) => {
                          this.highlightedSessionId = null;
                          cx.notify();
                        })
                        .child("清除高亮")
                    )
                  )
              )
          )
          .when(seg.canFold, (el) =>
            el.child(
              div()
                .id("btn-wide-toggle-all")
                .flex_none()
                .px(7)
                .py(2)
                .rounded(5)
                .cursor_pointer()
                .bg(this.wideWindowMode === "all" ? t.selected : t.raised)
                .border_1()
                .border_color(t.border)
                .text_size(10.5)
                .text_color(this.wideWindowMode === "all" ? t.foreground : t.muted)
                .hover((s) => s.bg(t.hover).text_color(t.foreground))
                .on_click((_e, cx) => {
                  this.wideWindowMode = this.wideWindowMode === "all" ? "tail" : "all";
                  cx.notify();
                })
                .child(this.wideWindowMode === "all" ? "恢复分段折叠" : "全部展开")
            )
          )
      )
      // Horizontal wrapping flow canvas (strictly zero horizontal scroll; vertical scroll if many wraps)
      .child(
        v_flex()
          .id("workflow-graph-scroll")
          .track_scroll(this.flowScroll)
          .flex_1()
          .min_h(0)
          .min_w(0)
          .overflow_y_scrollbar()
          .px(10)
          .py(8)
          .child(
            v_flex()
              .w_full()
              .min_h_full()
              .justify_center()
              .items_center()
              .child(
                h_flex()
                  .w_full()
                  .min_w(0)
                  .flex_wrap()
                  .justify_center()
                  .items_center()
                  .gap_x(4)
                  .gap_y(8)
                  .children(items)
              )
              .when(auxNodes.length > 0, (el) =>
                el.child(
                  h_flex()
                    .w_full()
                    .min_w(0)
                    .pt(8)
                    .flex_wrap()
                    .justify_center()
                    .items_center()
                    .gap(6)
                    .child(
                      div()
                        .text_size(10)
                        .text_color(t.dim)
                        .child("临时子终端:")
                    )
                    .children(
                      auxNodes.map((an) => {
                        const on = this.selectedNodeId === an.task_id;
                        const st = this.statusStyle(t, an.status);
                        return h_flex()
                          .id(`aux-${an.task_id}`)
                          .flex_none()
                          .px(7)
                          .py(3)
                          .rounded(6)
                          .gap(5)
                          .items_center()
                          .cursor_pointer()
                          .when(on, (e2) => e2.border_2().border_color(t.foreground))
                          .when(!on, (e2) => e2.border_1().border_dashed().border_color(t.border))
                          .bg(on ? t.selected : t.background)
                          .hover((s) => s.bg(t.hover))
                          .on_click((_e, cx) => this.selectNode(an, cx, "live"))
                          .child(div().size(6).rounded(3).bg(st.fg).flex_none())
                          .child(
                            div()
                              .text_size(10.5)
                              .font_medium()
                              .text_color(t.foreground)
                              .child(an.title)
                          )
                          .child(
                            div()
                              .text_size(9.5)
                              .text_color(t.dim)
                              .child(`↳${an.parentTerminalId}`)
                          )
                          .child(this.statusBadge(t, an));
                      })
                    )
                )
              )
          )
      )
      // Floating bottom banner when new nodes arrive while user is scrolled up
      .when(this.hasNewNodesNotice, (el) =>
        el.child(
          h_flex()
            .id("btn-new-nodes-notice")
            .flex_none()
            .px(10)
            .py(5)
            .items_center()
            .justify_center()
            .cursor_pointer()
            .bg(withAlpha(t.accent, "24"))
            .border_t(1)
            .border_color(t.accent)
            .hover((s) => s.bg(withAlpha(t.accent, "36")))
            .on_click((_e, cx) => this.scrollFlowToBottom(cx))
            .child(
              div()
                .text_size(11)
                .font_semibold()
                .text_color(t.accent)
                .child("↓ 有新节点 · 点击跳转到底部")
            )
        )
      );
  }

  renderCompactProgressBar(t) {
    const m = this.model;
    const nodes = m?.flow?.nodes || [];
    const visibleNodes = this.onlyActive
      ? nodes.filter((n) => n.status === "进行中" || n.status === "等待人工确认" || n.status === "异常")
      : nodes;
    const focusSessionId = this.highlightedSessionId || null;

    const pillItems = [];
    for (let i = 0; i < visibleNodes.length; i++) {
      const n = visibleNodes[i];
      if (i > 0) {
        pillItems.push(
          div()
            .flex_none()
            .text_size(10.5)
            .text_color(t.dim)
            .child("›")
        );
      }
      const isSelected = this.selectedNodeId === n.task_id;
      const isSameSession = Boolean(focusSessionId && n.session && n.session === focusSessionId);
      const isDimmed = Boolean(focusSessionId && !isSameSession);
      const sessColor = this.sessionPaletteColor(t, n.sessionColorIdx);
      const st = this.statusStyle(t, n.status);
      const mark = n.type === "TASK" ? "" : this.statusGlyph(n.status);
      const borderCol = isSelected
        ? n.session && !isDimmed
          ? sessColor
          : t.foreground
        : n.session
        ? isSameSession
          ? sessColor
          : isDimmed
          ? withAlpha(t.border, "44")
          : withAlpha(sessColor, "88")
        : isDimmed
        ? withAlpha(t.border, "44")
        : t.border;

      pillItems.push(
        h_flex()
          .id(`compact-pill-${n.task_id}`)
          .flex_none()
          .px(6)
          .py(2)
          .rounded(5)
          .gap(3)
          .items_center()
          .cursor_pointer()
          .when(isSelected, (el) => el.border_2())
          .when(!isSelected, (el) => el.border_1())
          .border_color(borderCol)
          .bg(isSameSession ? withAlpha(sessColor, "20") : isSelected ? t.selected : t.background)
          .hover((s) => s.bg(t.hover))
          .on_click((_e, cx) => this.selectNode(n, cx))
          .when(Boolean(n.session), (el) =>
            el.child(
              div()
                .text_size(9.5)
                .font_bold()
                .text_color(isDimmed ? withAlpha(sessColor, "55") : sessColor)
                .child(`S${n.sessionColorIdx + 1}${n.sessionReused ? "↺" : ""}`)
            )
          )
          .child(
            div()
              .text_size(10.5)
              .font_semibold()
              .text_color(isDimmed ? t.dim : isSelected ? t.foreground : t.muted)
              .child(shortNodeLabel(n))
          )
          .when(Boolean(mark), (el) =>
            el.child(
              div()
                .text_size(10.5)
                .font_bold()
                .text_color(isDimmed ? t.dim : st.fg)
                .child(mark)
            )
          )
      );
    }

    return h_flex()
      .flex_none()
      .w_full()
      .min_w(0)
      .px(10)
      .py(6)
      .gap(4)
      .flex_wrap()
      .justify_center()
      .items_center()
      .bg(t.chrome)
      .border_b(1)
      .border_color(t.border)
      .children(
        pillItems.length
          ? pillItems
          : [div().text_size(11).text_color(t.dim).child("暂无节点")]
      );
  }

  renderDetailPanel(t, { narrow = false } = {}) {
    const node = this.selectedNode();
    const md = this.resolveMarkdownForTab(node);

    const actionBtn = (id, label, onClick, disabled = false) =>
      div()
        .id(id)
        .flex_none()
        .px(7)
        .py(3)
        .rounded(6)
        .text_size(11)
        .font_medium()
        .bg(t.raised)
        .text_color(disabled ? t.dim : t.foreground)
        .when(!disabled, (el) => el.cursor_pointer().hover((s) => s.bg(t.hover)).on_click(onClick))
        .child(label);

    const tabBtn = (id, label) => {
      const on = this.activeTab === id;
      return div()
        .id(`tab-${id}`)
        .flex_none()
        .px(narrow ? 7 : 9)
        .py(4)
        .rounded(6)
        .cursor_pointer()
        .text_size(11.5)
        .font_medium()
        .bg(on ? t.selected : t.background)
        .text_color(on ? t.foreground : t.muted)
        .hover((s) => s.bg(t.hover))
        .on_click((_e, cx) => {
          this.activeTab = id;
          if (id === "live" && node?.isAlive && node.terminalId) {
            this.fetchLiveTerminal(node.terminalId, 120, cx);
          }
          cx.notify();
        })
        .child(label);
    };

    const blockedText =
      node?.status === "等待人工确认" && node.terminalId
        ? this.blockedPreview[node.terminalId]
        : null;

    const sessionMeta = node?.session
      ? `S${node.sessionColorIdx + 1} · ${node.sessionLabel}`
      : "离线/未绑定";

    return v_flex()
      .flex_1()
      .h_full()
      .min_w(0)
      .min_h(0)
      .bg(t.background)
      // Wide node toolbar
      .when(!narrow, (el) =>
        el.child(
          h_flex()
            .flex_none()
            .px(10)
            .py(7)
            .gap(6)
            .flex_wrap()
            .items_center()
            .border_b(1)
            .border_color(t.border)
            .child(
              v_flex()
                .flex_1()
                .min_w(120)
                .gap(1)
                .child(
                  h_flex()
                    .w_full()
                    .min_w(0)
                    .gap(6)
                    .items_center()
                    .child(
                      div()
                        .min_w(0)
                        .truncate()
                        .text_size(12)
                        .font_semibold()
                        .text_color(t.foreground)
                        .child(
                          node
                            ? `${node.title}${node.round ? ` R${node.round}` : ""} · ${sessionMeta}`
                            : `${this.model?.taskId || ""}`
                        )
                    )
                    .when(Boolean(node), (e2) => e2.child(this.statusBadge(t, node)))
                )
                .when(Boolean(node?.cwd), (e2) =>
                  e2.child(
                    div()
                      .w_full()
                      .min_w(0)
                      .truncate()
                      .text_size(10)
                      .text_color(t.dim)
                      .child(`cwd: ${shortHomePath(node.cwd)}`)
                  )
                )
            )
            .when(Boolean(node?.isAlive && node.terminalId), (e2) =>
              e2
                .child(actionBtn("act-peek", "Peek", () => run("terminal.peek", { terminal: node.terminalId })))
                .child(actionBtn("act-keep", "Keep", () => run("terminal.keep", { terminal: node.terminalId, place: "right" })))
                .child(
                  actionBtn("act-send", "Send", (_e, cx) => {
                    this.showSend = !this.showSend;
                    if (this.showSend) this.sendInput.focus();
                    cx.notify();
                  })
                )
                .child(
                  actionBtn("act-capture", "Capture", (_e, cx) => {
                    this.activeTab = "live";
                    this.fetchLiveTerminal(node.terminalId, 300, cx);
                  })
                )
            )
        )
      )
      // Narrow compact single-line node meta header
      .when(narrow, (el) =>
        el.child(
          h_flex()
            .flex_none()
            .px(10)
            .py(6)
            .gap(6)
            .items_center()
            .justify_between()
            .bg(t.chrome)
            .border_b(1)
            .border_color(t.border)
            .child(
              h_flex()
                .flex_1()
                .min_w(0)
                .gap(5)
                .items_center()
                .child(
                  div()
                    .flex_none()
                    .text_size(11.5)
                    .font_semibold()
                    .text_color(t.foreground)
                    .child(node?.task_id || this.model?.taskId || "")
                )
                .child(div().flex_none().text_size(11).text_color(t.dim).child("·"))
                .child(
                  div()
                    .min_w(0)
                    .truncate()
                    .text_size(11)
                    .text_color(t.muted)
                    .child(sessionMeta)
                )
            )
            .when(Boolean(node), (e2) => e2.child(this.statusBadge(t, node)))
        )
      )
      .when(!narrow && this.showSend && Boolean(node?.isAlive), (el) =>
        el.child(
          h_flex()
            .flex_none()
            .px(10)
            .py(7)
            .gap(6)
            .items_center()
            .bg(t.chrome)
            .border_b(1)
            .border_color(t.border)
            .child(
              Input.new(this.sendInput)
                .flex_1()
                .min_w(0)
                .h(28)
                .px(8)
                .rounded(6)
                .border_1()
                .border_color(t.accent)
                .bg(t.background)
                .text_size(12)
                .text_color(t.foreground)
            )
            .child(actionBtn("send-go", "发送", (_e, cx) => this.submitSend(cx)))
            .child(
              actionBtn("send-cancel", "取消", (_e, cx) => {
                this.showSend = false;
                cx.notify();
              })
            )
        )
      )
      .when(Boolean(this.sendNotice), (el) =>
        el.child(
          div()
            .flex_none()
            .px(10)
            .py(4)
            .bg(t.raised)
            .text_size(11)
            .text_color(t.accent)
            .child(this.sendNotice)
        )
      )
      .when(node?.status === "等待人工确认", (el) =>
        el.child(
          v_flex()
            .flex_none()
            .px(10)
            .py(7)
            .gap(4)
            .bg(withAlpha(t.ansi3 || t.blocked, "18"))
            .border_b(1)
            .border_color(t.ansi3 || t.blocked)
            .child(
              div()
                .text_size(11.5)
                .font_semibold()
                .text_color(t.ansi3 || t.blocked)
                .child(`等待人工确认 (${node.blockedKind || "blocked"}): ${node.reportMsg || "请检查终端状态"}`)
            )
            .when(Boolean(blockedText), (e2) =>
              e2.child(div().text_size(11).text_color(t.foreground).child(blockedText))
            )
        )
      )
      .when(Boolean(node?.unparsedReviewVerdict), (el) =>
        el.child(
          div()
            .flex_none()
            .px(10)
            .py(6)
            .bg(withAlpha(t.ansi1 || t.blocked, "18"))
            .border_b(1)
            .border_color(t.ansi1 || t.blocked)
            .text_size(11.5)
            .font_medium()
            .text_color(t.ansi1 || t.blocked)
            .child("评审报告已落盘，但未解析出明确结论（PASS / FAIL），请查看下方原文。")
        )
      )
      // Content tab bar
      .child(
        h_flex()
          .h(34)
          .flex_none()
          .px(10)
          .gap(4)
          .items_center()
          .border_b(1)
          .border_color(t.border)
          .child(tabBtn("out", narrow ? "产出 Out" : "产出 (Out)"))
          .child(tabBtn("in", narrow ? "输入 In" : "输入 (In)"))
          .child(tabBtn("live", narrow ? "终端 Live" : "终端 (Live)"))
          .child(div().flex_1().min_w(0))
          .child(
            div()
              .min_w(0)
              .truncate()
              .text_size(10.5)
              .text_color(t.dim)
              .child(md.title || "")
          )
      )
      // Markdown / Live output body
      .child(
        v_flex()
          .id("detail-scroll")
          .flex_1()
          .min_h(0)
          .min_w(0)
          .overflow_y_scrollbar()
          .p(narrow ? 10 : 12)
          .when(this.activeTab !== "live", (el) =>
            el.child(
              TextView.markdown(
                `md-${this.selectedTaskId || "none"}-${node?.task_id || "root"}-${this.activeTab}`,
                md.text
              )
                .raw_html(false)
                .selectable(true)
            )
          )
          .when(this.activeTab === "live", (el) =>
            el.child(
              div()
                .text_size(12)
                .text_color(t.foreground)
                .child(
                  node?.isAlive
                    ? this.liveOutput || "点击此 Tab 或 Capture 加载活终端输出"
                    : "该节点当前无活终端（已退出或为归档样本）"
                )
            )
          )
      );
  }

  render(cx) {
    if (!checking()) {
      const isVisible = window()?.visible !== false;
      const resumedFromHidden = !this.wasWindowVisible && isVisible;
      this.wasWindowVisible = isVisible;

      const curKey = this.currentSpaceKey();
      if (this.lastSpaceKey !== curKey) {
        this.lastSpaceKey = curKey;
        this.selectedTaskId = null;
        this.selectedNodeId = null;
        this.hasPickedManually = false;
        this.wideWindowMode = "tail";
        this.narrowFlowOpen = false;
        this.narrowFocusNodeId = null;
        this.showOverflowMenu = false;
        this.knownNodeIds = new Set();
        this.hasNewNodesNotice = false;
        this.pendingScrollToSelected = true;
        this.runs = [];
        this.model = null;
        this.contents = {};
        this.reloadAll(cx);
      } else if (this.runs.length) {
        this.rebuildModel();
        if (resumedFromHidden) {
          this.reloadSelectedRun(cx);
          this.pollBlockedPreviews(cx);
        }
      }
    }

    const t = theme();
    const narrow = this.isNarrow();
    const selectedNode = this.selectedNode();
    const otherAlertNode = this.model
      ? findOtherAlertNode(this.model.flow, this.selectedNodeId)
      : null;
    const topGraphHeight = Math.max(122, Math.min(180, Math.round((this.rootHeight || 900) * 0.16)));
    const narrowAlertBanner =
      narrow && this.model && !this.narrowFlowOpen
        ? this.renderNarrowAlertBanner(t, otherAlertNode)
        : null;
    const narrowBottomBar =
      narrow && this.model && !this.narrowFlowOpen
        ? this.renderNarrowBottomBar(t, selectedNode)
        : null;

    return v_flex()
      .id("hitchmesh-handoff-root")
      .track_focus(this.handle)
      .on_key_down((event, cx) => this.handleKeyDown(event, cx))
      .on_size_change((size, cx) => {
        const prevNarrow = this.isNarrow();
        const wChanged = Boolean(size?.width && Math.abs(size.width - this.rootWidth) > 4);
        const hChanged = Boolean(size?.height && Math.abs(size.height - this.rootHeight) > 8);
        if (wChanged || hChanged) {
          if (size?.width) this.rootWidth = size.width;
          if (size?.height) this.rootHeight = size.height;
          if (prevNarrow !== this.isNarrow()) {
            this.showOverflowMenu = false;
            this.showRunPicker = false;
          }
          cx.notify();
        }
      })
      .size_full()
      .min_h(0)
      .min_w(0)
      .bg(t.background)
      .text_color(t.foreground)
      .text_size(13)
      .child(this.renderTopBar(t, otherAlertNode))
      .when(Boolean(this.indexError), (el) =>
        el.child(
          h_flex()
            .flex_none()
            .px(10)
            .py(5)
            .gap(8)
            .items_center()
            .bg(withAlpha(t.ansi3 || t.blocked, "1a"))
            .border_b(1)
            .border_color(t.ansi3 || t.blocked)
            .child(
              div()
                .flex_1()
                .min_w(0)
                .truncate()
                .text_size(11)
                .text_color(t.ansi3 || t.blocked)
                .child(this.indexError)
            )
            .child(
              div()
                .id("btn-index-error-load")
                .flex_none()
                .px(6)
                .py(2)
                .rounded(4)
                .cursor_pointer()
                .bg(t.raised)
                .text_size(10.5)
                .text_color(t.foreground)
                .hover((s) => s.bg(t.hover))
                .on_click((_e, cx) => {
                  this.showRunPicker = true;
                  this.pathInput.focus();
                  cx.notify();
                })
                .child("手动加载")
            )
        )
      )
      .when(this.showRunPicker, (el) => el.child(this.renderRunPicker(t)))
      .when(narrow && this.showOverflowMenu, (el) => el.child(this.renderNarrowOverflowMenuContent(t)))
      // Empty state (both wide and narrow)
      .when(!this.model, (el) =>
        el.child(
          v_flex()
            .flex_1()
            .w_full()
            .min_h(0)
            .min_w(0)
            .child(this.renderEmptyState(t))
        )
      )
      // Narrow layout (< 640px): detail-first or full vertical overlay (no resizable divider)
      .when(Boolean(this.model) && narrow && this.narrowFlowOpen, (el) =>
        el.child(this.renderNarrowFlowOverlay(t))
      )
      .when(Boolean(this.model) && narrow && !this.narrowFlowOpen, (el) =>
        el
          .when(Boolean(narrowAlertBanner), (e2) => e2.child(narrowAlertBanner))
          .child(this.renderNarrowStepperBar(t))
          .child(this.renderDetailPanel(t, { narrow: true }))
          .when(Boolean(narrowBottomBar), (e2) => e2.child(narrowBottomBar))
      )
      // Wide layout (>= 640px): collapsed progress bar + detail, or resizable flow + detail
      .when(Boolean(this.model) && !narrow && this.compactGraphCollapsed, (el) =>
        el.child(
          v_flex()
            .flex_1()
            .w_full()
            .min_h(0)
            .min_w(0)
            .child(this.renderCompactProgressBar(t))
            .child(this.renderDetailPanel(t, { narrow: false }))
        )
      )
      .when(Boolean(this.model) && !narrow && !this.compactGraphCollapsed, (el) =>
        el.child(
          v_resizable("hitchmesh-handoff-hflow-wide")
            .flex_1()
            .w_full()
            .min_h(0)
            .min_w(0)
            .child(
              resizable_panel()
                .size(topGraphHeight)
                .size_range(96, 420)
                .child(this.renderWorkflowGraph(t))
            )
            .child(
              resizable_panel()
                .size_range(200)
                .child(this.renderDetailPanel(t, { narrow: false }))
            )
        )
      );
  }
}
