#!/bin/sh
# hitchmesh-session hook for agy (Antigravity CLI)
# Registered under ~/.gemini/config/hooks.json for SessionStart, PreInvocation, and Stop.
# Contract: always output exactly "{}" on stdout and exit 0.

finish() {
    printf '{}\n'
    exit 0
}

# Fast path: skip silently when not inside an hc terminal.
if [ -z "${HC_TERMINAL_ID:-}" ]; then
    finish
fi

CACHE_DIR="${HM_SESSION_CACHE_DIR:-${XDG_CACHE_HOME:-${HOME}/.cache}/hitchmesh/sessions}"
LOG_FILE="${CACHE_DIR}/error.log"

log_err() {
    ts="$(date -u '+%Y-%m-%dT%H:%M:%SZ' 2>/dev/null || printf 'unknown')"
    mkdir -p "$CACHE_DIR" 2>/dev/null || return 0
    printf '%s [agy-hook] %s\n' "$ts" "$1" >> "$LOG_FILE" 2>/dev/null || :
}

# Resolve agent PID. hooks.json passes HM_SESSION_AGENT_PID="$PPID" from sh -c.
AGENT_PID="${HM_SESSION_AGENT_PID:-$PPID}"
case "$AGENT_PID" in
    ''|0*|*[!0-9]*)
        log_err "invalid agent pid: $AGENT_PID"
        finish
        ;;
esac

if ! command -v python3 >/dev/null 2>&1; then
    log_err "python3 not found"
    finish
fi

if ! AGENT_PID="$AGENT_PID" \
    CACHE_DIR="$CACHE_DIR" \
    LOG_FILE="$LOG_FILE" \
    python3 -c '
import datetime, hashlib, json, os, re, subprocess, sys, tempfile

def log_err(msg):
    try:
        os.makedirs(os.environ["CACHE_DIR"], exist_ok=True)
        ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with open(os.environ["LOG_FILE"], "a", encoding="utf-8") as f:
            f.write(f"{ts} [agy-hook] {msg}\n")
    except Exception:
        pass

def resolve_socket():
    for key in ("HC_TERMINAL_SOCKET", "HC_SOCKET"):
        val = os.environ.get(key)
        if val:
            return val
    base = (
        os.environ.get("XDG_RUNTIME_DIR")
        or os.environ.get("XDG_STATE_HOME")
        or os.path.join(os.path.expanduser("~"), ".local", "state")
    )
    session = os.environ.get("HC_SESSION") or "default"
    return os.path.join(base, "herdr-core", session, "default.sock")

def is_pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True

def is_descendant(pid, ancestor_pid):
    cur = pid
    for _ in range(32):
        try:
            proc = subprocess.run(
                ["ps", "-o", "ppid=", "-p", str(cur)],
                capture_output=True, text=True, timeout=2, check=False,
            )
            raw = proc.stdout.strip()
            if proc.returncode != 0 or not raw.isdigit():
                return False
            ppid = int(raw)
            if ppid <= 1:
                return False
            if ppid == ancestor_pid:
                return True
            cur = ppid
        except Exception:
            return False
    return False

raw_in = sys.stdin.read()
if not raw_in.strip():
    sys.exit(0)
try:
    data = json.loads(raw_in)
except Exception:
    sys.exit(0)
if not isinstance(data, dict):
    sys.exit(0)

agent_pid = int(os.environ["AGENT_PID"])
terminal_id = os.environ["HC_TERMINAL_ID"]
cache_dir = os.environ["CACHE_DIR"]

sock_hash = hashlib.sha256(resolve_socket().encode("utf-8")).hexdigest()[:16]
safe_tid = re.sub(r"[^A-Za-z0-9._-]", "_", terminal_id)
target = os.path.join(cache_dir, f"{sock_hash}__{safe_tid}.json")

existing = None
if os.path.isfile(target):
    try:
        with open(target, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            existing = loaded
    except Exception:
        existing = None

if existing is not None:
    ex_pid = existing.get("pid")
    if isinstance(ex_pid, int) and not isinstance(ex_pid, bool) and ex_pid > 0 and ex_pid != agent_pid:
        if is_pid_alive(ex_pid) and is_descendant(agent_pid, ex_pid):
            sys.exit(0)

event_name = data.get("hookEventName")
if event_name == "Stop":
    if os.environ.get("HM_ROLE") != "review":
        sys.exit(0)
    term_reason = str(data.get("terminationReason") or "").strip().lower()
    if term_reason in ("aborted", "cancelled", "canceled", "error", "interrupted", "failed"):
        sys.exit(0)
    run_dir = (os.environ.get("HM_RUN_DIR") or "").strip()
    if not run_dir or not os.path.isdir(run_dir):
        sys.exit(0)
    run_dir_real = os.path.realpath(run_dir)
    if not os.path.isdir(run_dir_real):
        sys.exit(0)

    def read_safe_pointer(pointer_path):
        if os.path.islink(pointer_path):
            log_err(f"rejected symlink review pointer: {pointer_path}")
            return ("invalid", None)
        if not os.path.isfile(pointer_path):
            return ("missing", None)
        try:
            with open(pointer_path, "r", encoding="utf-8") as pf:
                raw_ptr = pf.read()
        except Exception as exc:
            log_err(f"failed to read review pointer {pointer_path}: {exc}")
            return ("invalid", None)
        first_line = ""
        for line in raw_ptr.splitlines():
            s = line.strip()
            if s:
                first_line = s
                break
        if not first_line:
            return ("missing", None)
        if (
            first_line in (".", "..")
            or "/" in first_line
            or "\\" in first_line
            or "\x00" in first_line
            or os.path.basename(first_line) != first_line
        ):
            log_err(f"rejected unsafe review pointer target: {first_line}")
            return ("invalid", None)
        cand = os.path.join(run_dir_real, first_line)
        if os.path.islink(cand):
            log_err(f"rejected symlink review target: {cand}")
            return ("invalid", None)
        resolved = os.path.realpath(cand)
        if os.path.dirname(resolved) != run_dir_real:
            log_err(f"rejected escaped review target: {resolved}")
            return ("invalid", None)
        return ("ok", resolved)

    def resolve_review_target():
        max_round = -1
        max_prompt_mtime = -1.0
        try:
            for name in os.listdir(run_dir_real):
                m = re.match(r"^review-prompt-r(\d+)\.md$", name)
                if not m:
                    continue
                full = os.path.join(run_dir_real, name)
                if os.path.isfile(full):
                    rnum = int(m.group(1))
                    if rnum > max_round:
                        max_round = rnum
                        try:
                            max_prompt_mtime = os.stat(full).st_mtime
                        except OSError:
                            max_prompt_mtime = -1.0
        except Exception as exc:
            log_err(f"failed to scan run_dir {run_dir_real}: {exc}")

        tid_ptr_path = os.path.join(run_dir_real, f".review-target.{safe_tid}")
        ptr_status, ptr_target = read_safe_pointer(tid_ptr_path)
        if ptr_status == "ok":
            m_round = re.match(r"^review-r(\d+)\.md$", os.path.basename(ptr_target))
            if m_round and max_round > int(m_round.group(1)):
                try:
                    ptr_mtime = os.stat(tid_ptr_path).st_mtime
                except OSError:
                    ptr_mtime = -1.0
                if max_prompt_mtime > ptr_mtime:
                    cand = os.path.join(run_dir_real, f"review-r{max_round}.md")
                    if os.path.islink(cand):
                        log_err(f"rejected symlink review target: {cand}")
                        return None
                    return cand
            return ptr_target
        if ptr_status == "invalid":
            return None
        if max_round >= 0:
            cand = os.path.join(run_dir_real, f"review-r{max_round}.md")
            if os.path.islink(cand):
                log_err(f"rejected symlink review target: {cand}")
                return None
            return cand
        gen_status, gen_target = read_safe_pointer(
            os.path.join(run_dir_real, ".review-target")
        )
        if gen_status == "ok":
            return gen_target
        return None

    def extract_last_assistant_from_jsonl(tpath):
        cands = []
        if os.path.basename(tpath) == "transcript.jsonl":
            full_sib = os.path.join(os.path.dirname(tpath), "transcript_full.jsonl")
            if os.path.isfile(full_sib):
                cands.append(full_sib)
        if os.path.isfile(tpath):
            cands.append(tpath)
        for cand in cands:
            steps = []
            try:
                with open(cand, "r", encoding="utf-8", errors="replace") as tf:
                    for raw_line in tf:
                        line = raw_line.strip()
                        if not line:
                            continue
                        try:
                            obj = json.loads(line)
                        except Exception:
                            continue
                        if isinstance(obj, dict):
                            steps.append(obj)
            except Exception as exc:
                log_err(f"failed to read transcript {cand}: {exc}")
                continue
            if not steps:
                continue
            last_user = -1
            for idx, st in enumerate(steps):
                if str(st.get("type") or "") == "USER_INPUT":
                    last_user = idx
            scope = steps[last_user + 1 :] if last_user >= 0 else steps
            for st in reversed(scope):
                if str(st.get("type") or "") != "PLANNER_RESPONSE":
                    continue
                content = st.get("content")
                if isinstance(content, str) and content.strip():
                    return content.strip()
            # Authoritative non-empty transcript parsed (e.g. transcript_full.jsonl):
            # do not fall back to older compact transcript on empty latest turn.
            return None
        return None

    review_target = resolve_review_target()
    if not review_target:
        sys.exit(0)
    transcript_path = data.get("transcriptPath") or data.get("transcript_path")
    if not isinstance(transcript_path, str) or not transcript_path.strip():
        sys.exit(0)
    text = extract_last_assistant_from_jsonl(transcript_path.strip())
    if not text:
        sys.exit(0)
    payload = text if text.endswith("\n") else text + "\n"
    fd, tmp_review = tempfile.mkstemp(dir=run_dir_real, prefix=".review.tmp.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as rf:
            rf.write(payload)
            rf.flush()
            os.fsync(rf.fileno())
        os.chmod(tmp_review, 0o644)
        os.replace(tmp_review, review_target)
    except Exception as exc:
        try:
            os.unlink(tmp_review)
        except OSError:
            pass
        log_err(f"review dump failed ({review_target}): {exc}")
    sys.exit(0)

sid = data.get("conversationId")
if not isinstance(sid, str) or not sid:
    sys.exit(0)

cwd = data.get("cwd")
if not isinstance(cwd, str) or not cwd:
    wps = data.get("workspacePaths")
    if isinstance(wps, list) and wps and isinstance(wps[0], str):
        cwd = wps[0]
    else:
        cwd = ""

if existing is not None:
    ex_pid = existing.get("pid")
    if (
        existing.get("agent") == "agy"
        and existing.get("session_id") == sid
        and ex_pid == agent_pid
        and existing.get("cwd") == cwd
    ):
        sys.exit(0)

updated_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
os.makedirs(cache_dir, exist_ok=True)
fd, tmp = tempfile.mkstemp(dir=cache_dir, prefix=".tmp.")
try:
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(
            {
                "agent": "agy",
                "session_id": sid,
                "terminal_id": terminal_id,
                "pid": agent_pid,
                "cwd": cwd,
                "updated_at": updated_at,
            },
            f,
            ensure_ascii=False,
        )
        f.write("\n")
    os.replace(tmp, target)
except Exception as exc:
    try:
        os.unlink(tmp)
    except OSError:
        pass
    log_err(f"write failed: {exc}")
' >/dev/null 2>&1; then
    log_err "python3 hook execution failed"
fi

finish
