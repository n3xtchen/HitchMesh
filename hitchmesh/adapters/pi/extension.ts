// hitchmesh-session extension for pi (pi-coding-agent).
// Records the current pi session id for the enclosing herdr-core (hc) terminal.
// @ts-nocheck

import { execFileSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

function resolveSocket(): string {
  if (process.env.HC_TERMINAL_SOCKET) {
    return process.env.HC_TERMINAL_SOCKET;
  }
  if (process.env.HC_SOCKET) {
    return process.env.HC_SOCKET;
  }
  const base =
    process.env.XDG_RUNTIME_DIR ||
    process.env.XDG_STATE_HOME ||
    path.join(os.homedir(), ".local", "state");
  const session = process.env.HC_SESSION || "default";
  return path.join(base, "herdr-core", session, "default.sock");
}

function getCacheDir(): string {
  const xdgCache = process.env.XDG_CACHE_HOME || path.join(os.homedir(), ".cache");
  return process.env.HM_SESSION_CACHE_DIR || path.join(xdgCache, "hitchmesh", "sessions");
}

function logError(msg: string): void {
  const cacheDir = getCacheDir();
  const logFile = path.join(cacheDir, "error.log");
  try {
    fs.mkdirSync(cacheDir, { recursive: true });
    const ts = new Date().toISOString();
    fs.appendFileSync(logFile, `${ts} [pi-ext] ${msg}\n`, "utf8");
  } catch {
    // Never break pi.
  }
}

function recordPath(cacheDir: string, terminalId: string, socketVal: string): string {
  const sockHash = crypto.createHash("sha256").update(socketVal, "utf8").digest("hex").slice(0, 16);
  const safeTid = terminalId.replace(/[^A-Za-z0-9._-]/g, "_");
  return path.join(cacheDir, `${sockHash}__${safeTid}.json`);
}

function isPidAlive(pid: number): boolean {
  if (!Number.isInteger(pid) || pid <= 0) {
    return false;
  }
  try {
    process.kill(pid, 0);
    return true;
  } catch (err: any) {
    // EPERM means the process exists but is owned by another user.
    return err?.code === "EPERM";
  }
}

function isDescendant(pid: number, ancestorPid: number): boolean {
  let cur = pid;
  for (let depth = 0; depth < 32; depth += 1) {
    try {
      const out = execFileSync("ps", ["-o", "ppid=", "-p", String(cur)], {
        encoding: "utf8",
        stdio: ["ignore", "pipe", "ignore"],
        timeout: 1000,
      }).trim();
      const ppid = Number.parseInt(out, 10);
      if (!Number.isInteger(ppid) || ppid <= 1) {
        return false;
      }
      if (ppid === ancestorPid) {
        return true;
      }
      cur = ppid;
    } catch {
      return false;
    }
  }
  return false;
}

function isNestedUnderLiveAncestor(cacheDir: string, terminalId: string, socketVal: string): boolean {
  const target = recordPath(cacheDir, terminalId, socketVal);
  const myPid = process.pid;
  try {
    if (fs.existsSync(target)) {
      const existing = JSON.parse(fs.readFileSync(target, "utf8"));
      const existingPid = Number(existing?.pid);
      if (
        Number.isInteger(existingPid) &&
        existingPid > 0 &&
        existingPid !== myPid &&
        isPidAlive(existingPid) &&
        isDescendant(myPid, existingPid)
      ) {
        return true;
      }
    }
  } catch (err: any) {
    logError(`read existing record failed: ${err?.message ?? err}`);
  }
  return false;
}

function isSymlinkPath(filePath: string): boolean {
  try {
    return fs.lstatSync(filePath).isSymbolicLink();
  } catch (err: any) {
    if (err?.code === "ENOENT") {
      return false;
    }
    throw err;
  }
}

function readSafePointer(runDirReal: string, pointerPath: string): { status: "missing" | "invalid" | "ok"; target: string | null } {
  let lstat: fs.Stats;
  try {
    lstat = fs.lstatSync(pointerPath);
  } catch (err: any) {
    if (err?.code === "ENOENT") {
      return { status: "missing", target: null };
    }
    logError(`failed to stat review pointer ${pointerPath}: ${err?.message ?? err}`);
    return { status: "invalid", target: null };
  }
  if (lstat.isSymbolicLink()) {
    logError(`rejected symlink review pointer: ${pointerPath}`);
    return { status: "invalid", target: null };
  }
  if (!lstat.isFile()) {
    return { status: "missing", target: null };
  }
  let raw = "";
  try {
    raw = fs.readFileSync(pointerPath, "utf8");
  } catch (err: any) {
    logError(`failed to read review pointer ${pointerPath}: ${err?.message ?? err}`);
    return { status: "invalid", target: null };
  }
  const firstLine = raw
    .split(/\r?\n/)
    .map((line) => line.trim())
    .find((line) => line.length > 0);
  if (!firstLine) {
    return { status: "missing", target: null };
  }
  if (
    firstLine === "." ||
    firstLine === ".." ||
    firstLine.includes("/") ||
    firstLine.includes("\\") ||
    firstLine.includes("\0") ||
    path.basename(firstLine) !== firstLine
  ) {
    logError(`rejected unsafe review pointer target: ${firstLine}`);
    return { status: "invalid", target: null };
  }
  const candidate = path.join(runDirReal, firstLine);
  try {
    if (isSymlinkPath(candidate)) {
      logError(`rejected symlink review target: ${candidate}`);
      return { status: "invalid", target: null };
    }
  } catch (err: any) {
    logError(`failed to inspect review target ${candidate}: ${err?.message ?? err}`);
    return { status: "invalid", target: null };
  }
  const resolved = path.resolve(candidate);
  if (path.dirname(resolved) !== runDirReal) {
    logError(`rejected escaped review target: ${resolved}`);
    return { status: "invalid", target: null };
  }
  return { status: "ok", target: resolved };
}

function resolveReviewTarget(runDir: string, terminalId: string): string | null {
  let runDirReal: string;
  try {
    runDirReal = fs.realpathSync(runDir);
    if (!fs.statSync(runDirReal).isDirectory()) {
      return null;
    }
  } catch {
    return null;
  }

  // Scan review-prompt-r<N>.md for max round N and its mtime.
  let maxRound = -1;
  let maxPromptMtimeMs = -1;
  try {
    for (const name of fs.readdirSync(runDirReal)) {
      const m = /^review-prompt-r(\d+)\.md$/.exec(name);
      if (!m) {
        continue;
      }
      const roundNum = Number.parseInt(m[1], 10);
      if (Number.isInteger(roundNum) && roundNum > maxRound) {
        const full = path.join(runDirReal, name);
        try {
          const st = fs.statSync(full);
          if (st.isFile()) {
            maxRound = roundNum;
            maxPromptMtimeMs = st.mtimeMs;
          }
        } catch {
          // Ignore transient stat error.
        }
      }
    }
  } catch (err: any) {
    logError(`failed to scan runDir ${runDirReal}: ${err?.message ?? err}`);
  }

  const safeTid = terminalId.replace(/[^A-Za-z0-9._-]/g, "_");
  const tidPointerPath = path.join(runDirReal, `.review-target.${safeTid}`);
  const tidPointer = readSafePointer(runDirReal, tidPointerPath);
  if (tidPointer.status === "ok" && tidPointer.target) {
    const rm = /^review-r(\d+)\.md$/.exec(path.basename(tidPointer.target));
    if (rm && maxRound > Number.parseInt(rm[1], 10)) {
      let ptrMtimeMs = -1;
      try {
        ptrMtimeMs = fs.statSync(tidPointerPath).mtimeMs;
      } catch {
        ptrMtimeMs = -1;
      }
      if (maxPromptMtimeMs > ptrMtimeMs) {
        const nextTarget = path.join(runDirReal, `review-r${maxRound}.md`);
        try {
          if (isSymlinkPath(nextTarget)) {
            logError(`rejected symlink review target: ${nextTarget}`);
            return null;
          }
        } catch (err: any) {
          logError(`failed to inspect review target ${nextTarget}: ${err?.message ?? err}`);
          return null;
        }
        return nextTarget;
      }
    }
    return tidPointer.target;
  }
  if (tidPointer.status === "invalid") {
    return null;
  }

  if (maxRound >= 0) {
    const nextTarget = path.join(runDirReal, `review-r${maxRound}.md`);
    try {
      if (isSymlinkPath(nextTarget)) {
        logError(`rejected symlink review target: ${nextTarget}`);
        return null;
      }
    } catch (err: any) {
      logError(`failed to inspect review target ${nextTarget}: ${err?.message ?? err}`);
      return null;
    }
    return nextTarget;
  }

  // Secondary compatibility fallback: generic .review-target pointer.
  const genericPointer = readSafePointer(runDirReal, path.join(runDirReal, ".review-target"));
  if (genericPointer.status === "ok") {
    return genericPointer.target;
  }
  return null;
}

function extractTextFromContent(content: any): string {
  if (typeof content === "string") {
    return content.trim();
  }
  if (!Array.isArray(content)) {
    return "";
  }
  const texts: string[] = [];
  for (const part of content) {
    if (part && typeof part === "object" && part.type === "text" && typeof part.text === "string") {
      if (part.text.trim().length > 0) {
        texts.push(part.text);
      }
    }
  }
  return texts.join("\n\n").trim();
}

function extractLastAssistantFromMessages(messages: any[]): string | null {
  if (!Array.isArray(messages) || messages.length === 0) {
    return null;
  }
  let lastUserIdx = -1;
  for (let i = 0; i < messages.length; i += 1) {
    const raw = messages[i];
    const msg = raw?.type === "message" && raw?.message ? raw.message : raw;
    if (msg && typeof msg === "object" && msg.role === "user") {
      lastUserIdx = i;
    }
  }
  const start = lastUserIdx >= 0 ? lastUserIdx + 1 : 0;
  for (let i = messages.length - 1; i >= start; i -= 1) {
    const raw = messages[i];
    const msg = raw?.type === "message" && raw?.message ? raw.message : raw;
    if (!msg || typeof msg !== "object" || msg.role !== "assistant") {
      continue;
    }
    const text = extractTextFromContent(msg.content);
    if (text.length > 0) {
      return text;
    }
  }
  return null;
}

function extractLastAssistantText(event: any, ctx: any): string | null {
  // When event.messages is present and non-empty, treat it as authoritative for this turn
  // so an empty/failed latest turn never falls back to a stale session file on disk.
  if (Array.isArray(event?.messages) && event.messages.length > 0) {
    return extractLastAssistantFromMessages(event.messages);
  }
  try {
    const branch = ctx?.sessionManager?.getBranch?.();
    if (Array.isArray(branch)) {
      const fromBranch = extractLastAssistantFromMessages(branch);
      if (fromBranch) {
        return fromBranch;
      }
    }
  } catch {
    // Ignore sessionManager branch errors.
  }
  try {
    const entries = ctx?.sessionManager?.getEntries?.();
    if (Array.isArray(entries)) {
      const fromEntries = extractLastAssistantFromMessages(entries);
      if (fromEntries) {
        return fromEntries;
      }
    }
  } catch {
    // Ignore sessionManager entries errors.
  }
  try {
    const sessionFile = ctx?.sessionManager?.getSessionFile?.();
    if (typeof sessionFile === "string" && sessionFile.length > 0 && fs.existsSync(sessionFile)) {
      const lines = fs.readFileSync(sessionFile, "utf8").split(/\r?\n/);
      const parsed: any[] = [];
      for (const line of lines) {
        const trimmed = line.trim();
        if (!trimmed) {
          continue;
        }
        try {
          const obj = JSON.parse(trimmed);
          if (obj && typeof obj === "object" && obj.type === "message") {
            parsed.push(obj);
          }
        } catch {
          // Ignore malformed JSONL lines.
        }
      }
      const fromFile = extractLastAssistantFromMessages(parsed);
      if (fromFile) {
        return fromFile;
      }
    }
  } catch (err: any) {
    logError(`read session file failed: ${err?.message ?? err}`);
  }
  return null;
}

function writeReviewDumpAtomic(targetPath: string, text: string): void {
  const dir = path.dirname(targetPath);
  const tmp = path.join(
    dir,
    `.review.tmp.${process.pid}.${Date.now()}.${Math.random().toString(36).slice(2)}`,
  );
  const payload = text.endsWith("\n") ? text : `${text}\n`;
  try {
    fs.writeFileSync(tmp, payload, { encoding: "utf8", mode: 0o644 });
    fs.renameSync(tmp, targetPath);
  } catch (err: any) {
    try {
      fs.unlinkSync(tmp);
    } catch {
      // Ignore cleanup failure.
    }
    logError(`review atomic write failed (${targetPath}): ${err?.message ?? err}`);
  }
}

function writeSessionRecord(terminalId: string, socketVal: string, ctx: any): void {
  if (!terminalId) {
    return;
  }

  let sessionId: unknown;
  try {
    sessionId = ctx?.sessionManager?.getSessionId?.();
  } catch (err: any) {
    logError(`getSessionId failed: ${err?.message ?? err}`);
    return;
  }

  if (typeof sessionId !== "string" || sessionId.length === 0) {
    return;
  }

  const cacheDir = getCacheDir();
  const target = recordPath(cacheDir, terminalId, socketVal);
  const myPid = process.pid;

  // Nested-call guard: do not overwrite a live ancestor agent's record.
  if (isNestedUnderLiveAncestor(cacheDir, terminalId, socketVal)) {
    return;
  }

  let cwd = process.cwd();
  try {
    const smCwd = ctx?.sessionManager?.getCwd?.();
    if (typeof smCwd === "string" && smCwd.length > 0) {
      cwd = smCwd;
    }
  } catch {
    // Fallback to process.cwd().
  }

  const payload = `${JSON.stringify(
    {
      agent: "pi",
      session_id: sessionId,
      terminal_id: terminalId,
      pid: myPid,
      cwd,
      updated_at: new Date().toISOString().replace(/\.\d{3}Z$/, "Z"),
    },
    null,
    2,
  )}\n`;

  const tmp = path.join(
    cacheDir,
    `.tmp.${myPid}.${Date.now()}.${Math.random().toString(36).slice(2)}`,
  );
  try {
    fs.mkdirSync(cacheDir, { recursive: true });
    fs.writeFileSync(tmp, payload, { encoding: "utf8", mode: 0o600 });
    fs.renameSync(tmp, target);
  } catch (err: any) {
    try {
      fs.unlinkSync(tmp);
    } catch {
      // Ignore cleanup failure.
    }
    logError(`atomic write failed: ${err?.message ?? err}`);
  }
}

export default function (pi: any) {
  const terminalId = process.env.HC_TERMINAL_ID || "";
  if (!terminalId) {
    return;
  }
  const socketVal = resolveSocket();

  // session_start fires for "startup", "reload", "new", "resume", and "fork".
  pi.on("session_start", (_event: any, ctx: any) => {
    try {
      // Ignore headless modes (print/json/rpc) so nested sub-invocations do not overwrite TUI.
      if (ctx?.mode ? ctx.mode !== "tui" : ctx?.hasUI === false) {
        return;
      }
      writeSessionRecord(terminalId, socketVal, ctx);
    } catch (err: any) {
      logError(`session_start handler error: ${err?.message ?? err}`);
    }
  });

  // agent_end fires at the end of an agent turn. Strictly gated to read-only review workers.
  pi.on("agent_end", (event: any, ctx: any) => {
    try {
      if (ctx?.mode ? ctx.mode !== "tui" : ctx?.hasUI === false) {
        return;
      }
      if (process.env.HM_ROLE !== "review") {
        return;
      }
      const runDir = (process.env.HM_RUN_DIR || "").trim();
      if (!runDir) {
        return;
      }
      const cacheDir = getCacheDir();
      if (isNestedUnderLiveAncestor(cacheDir, terminalId, socketVal)) {
        return;
      }
      const targetPath = resolveReviewTarget(runDir, terminalId);
      if (!targetPath) {
        return;
      }
      const text = extractLastAssistantText(event, ctx);
      if (!text) {
        return;
      }
      writeReviewDumpAtomic(targetPath, text);
    } catch (err: any) {
      logError(`agent_end handler error: ${err?.message ?? err}`);
    }
  });
}
