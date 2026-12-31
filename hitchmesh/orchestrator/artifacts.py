"""Artifact freshness/profile validation and 3-tier review output extraction."""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import common, ports

LauncherError = common.LauncherError


def _parse_since_value(raw: str) -> Tuple[float, str]:
    """Parse --since value: 0 disables freshness check; accepts Unix epoch or ISO-8601."""
    text = raw.strip()
    if not text:
        raise LauncherError("Invalid --since: value must not be empty", exit_code=2)
    try:
        numeric = float(text)
    except ValueError:
        dt = common.parse_iso_timestamp(text)
        if dt is None:
            raise LauncherError(
                f"Invalid --since '{raw}': expected unix timestamp, ISO-8601 timestamp, or 0",
                exit_code=2,
            )
        return dt.timestamp(), "explicit_iso"
    if not math.isfinite(numeric):
        raise LauncherError(
            f"Invalid --since '{raw}': timestamp must be finite", exit_code=2
        )
    if numeric < 0:
        raise LauncherError(
            f"Invalid --since '{raw}': timestamp must be >= 0", exit_code=2
        )
    if numeric == 0.0:
        return 0.0, "disabled"
    return numeric, "explicit_unix"


def _resolve_since_baseline(
    explicit_since: Optional[str],
    artifact_path: Optional[Path],
    wait_started_ts: float,
    terminal_detail: Dict[str, Any],
) -> Tuple[float, str]:
    """Resolve freshness mtime baseline for wait.

    Priority when --since is omitted:
      1. Matching sibling <role>-prompt-r<N>.md mtime (for dev-r<N>.md / review-r<N>.md)
      2. Terminal created_ms / started_ms (Unix ms from hc get)
      3. Terminal created_at / started_at ISO timestamp if available
      4. Wait invocation start timestamp
    """
    if explicit_since is not None:
        return _parse_since_value(explicit_since)

    if artifact_path is not None:
        m = common.ROUND_ARTIFACT_RE.match(artifact_path.name)
        if m:
            role, round_num = m.group(1), m.group(2)
            prompt_path = artifact_path.parent / f"{role}-prompt-r{round_num}.md"
            if prompt_path.is_file():
                try:
                    return prompt_path.stat().st_mtime, f"prompt_mtime:{prompt_path.name}"
                except OSError:
                    pass

    for key in ("created_ms", "started_ms"):
        raw_ms = terminal_detail.get(key)
        if isinstance(raw_ms, (int, float)) and not isinstance(raw_ms, bool):
            ms_val = float(raw_ms)
            if math.isfinite(ms_val) and ms_val > 0:
                return ms_val / 1000.0, f"terminal_{key}"

    for key in ("created_at", "started_at"):
        dt = common.parse_iso_timestamp(terminal_detail.get(key))
        if dt is not None:
            return dt.timestamp(), f"terminal_{key}"

    return wait_started_ts, "wait_start"


def _infer_wait_profile(
    requested_profile: str,
    artifact_path: Optional[Path],
    role: Optional[str],
) -> str:
    """Infer validation profile when --profile auto is selected."""
    if requested_profile != "auto":
        return requested_profile
    if artifact_path is not None:
        name = artifact_path.name.lower()
        if name.startswith("dev-"):
            return "dev"
        if name.startswith("review-"):
            return "review"
        if name == "final.md":
            return "final"
    if role:
        lowered = role.lower()
        if lowered in ("dev", "fix"):
            return "dev"
        if lowered == "review":
            return "review"
    return "none"


def validate_artifact_content(text: str, profile: str) -> Tuple[bool, List[str]]:
    """Lightweight native terminal-field validation (never depends on HTML end markers)."""
    issues: List[str] = []
    if profile == "none":
        return True, issues

    if profile == "review":
        has_verdict = False
        for m in common.REVIEW_VERDICT_LINE_RE.finditer(text):
            line = m.group(0)
            after_sep = (
                re.split(r"[:：]", line, maxsplit=1)[1]
                if (":" in line or "：" in line)
                else line
            )
            value_head = re.split(r"[（(]", after_sep, maxsplit=1)[0]
            if re.search(r"/|\bor\b|或", value_head, re.IGNORECASE):
                continue
            has_verdict = True
            break
        if not has_verdict:
            issues.append(
                "missing structured review verdict line (expected e.g. 'verdict: PASS' / '结论: CHANGES_REQUESTED')"
            )
        return not issues, issues

    if profile == "dev":
        has_verify_section = bool(
            re.search(
                r"(实际验证|验证命令|验证结果|测试命令|测试结果|verification|pytest|unittest|py_compile|npm\s+test|go\s+test|cargo\s+test|make\s+test)",
                text,
                re.IGNORECASE,
            )
        )
        has_result_token = bool(
            re.search(
                r"\b(PASS|PASSED|FAIL|FAILED|OK|0\s+errors?)\b|通过|失败|exit\s*code\s*[:=]?\s*\d+|退出码\s*[:：]?\s*\d+",
                text,
                re.IGNORECASE,
            )
        )
        if not has_verify_section:
            issues.append(
                "missing verification/test command section or evidence in dev report"
            )
        if not has_result_token:
            issues.append(
                "missing verification result marker (e.g. PASS/FAIL/通过/失败/exit code) in dev report"
            )
        return not issues, issues

    if profile == "final":
        has_status = bool(
            re.search(
                r"\*{0,2}\bstatus\b\*{0,2}\s*[:：]\s*[`*]*\s*(PASS|ESCALATED|BLOCKED)\b",
                text,
                re.IGNORECASE,
            )
        )
        has_retro = bool(
            re.search(
                r"\*{0,2}\bretro_recommended\b\*{0,2}\s*[:：]\s*[`*]*\s*(yes|no|true|false)\b",
                text,
                re.IGNORECASE,
            )
        )
        if not has_status:
            issues.append(
                "missing final status field (expected status: PASS/ESCALATED/BLOCKED)"
            )
        if not has_retro:
            issues.append(
                "missing final retro_recommended field (expected retro_recommended: yes/no/true/false)"
            )
        return not issues, issues

    raise LauncherError(f"Unsupported profile: {profile}", exit_code=2)


def _strip_trailing_tui_chrome(text: str) -> str:
    """Drop trailing TUI status bars / feedback prompts / [hc] incomplete markers."""
    lines = text.split("\n")
    for idx in range(len(lines) - 1, max(-1, len(lines) - 20), -1):
        if "How's the CLI experience so far?" in lines[idx]:
            lines = lines[:idx]
            break
    while lines and (not lines[-1].strip() or common.TUI_CHROME_LINE_RE.match(lines[-1])):
        lines.pop()
    return "\n".join(lines).strip()


def _extract_expected_round(artifact_path: Optional[Path]) -> Optional[int]:
    if artifact_path is None:
        return None
    m = common.ROUND_ARTIFACT_RE.match(artifact_path.name)
    if not m:
        return None
    return int(m.group(2))


def _check_review_round_heading(
    extracted: str, expected_round: Optional[int]
) -> Optional[str]:
    """Verify extracted review report heading does not contradict expected_round."""
    if expected_round is not None and extracted:
        first_line = extracted.split("\n", 1)[0]
        if common.REVIEW_REPORT_HEADING_RE.match(first_line):
            rm = common.REVIEW_ROUND_RE.search(first_line)
            if rm:
                found_round = int(rm.group(1) or rm.group(2))
                if found_round != expected_round:
                    return (
                        f"extracted review report heading indicates Round {found_round}, "
                        f"expected Round {expected_round}"
                    )
    return None


def _extract_review_report(
    raw_output: str, expected_round: Optional[int] = None
) -> Tuple[str, Optional[str]]:
    """Strip ANSI codes/TUI chrome, scope to the latest turn, and extract review report.

    Returns (extracted_text, round_mismatch_error).
    """
    cleaned = (
        common.ANSI_ESCAPE_RE.sub("", raw_output)
        .replace("\r\n", "\n")
        .replace("\r", "\n")
    )
    cleaned = _strip_trailing_tui_chrome(cleaned)

    # Prefer slicing after the last echoed user prompt block to avoid capturing older rounds
    search_scope = cleaned
    echo_matches = list(common.PROMPT_ECHO_LINE_RE.finditer(cleaned))
    if echo_matches:
        last_echo_end = cleaned.find("\n", echo_matches[-1].end())
        if last_echo_end != -1:
            search_scope = cleaned[last_echo_end + 1 :]
        else:
            search_scope = ""

    matches = list(common.REVIEW_REPORT_HEADING_RE.finditer(search_scope))
    if matches:
        extracted = search_scope[matches[-1].start() :].strip()
    elif echo_matches:
        # An explicit new prompt echo exists, so do not fall back to older rounds above it.
        extracted = search_scope.strip()
    else:
        fallback_matches = list(common.REVIEW_REPORT_HEADING_RE.finditer(cleaned))
        if fallback_matches:
            extracted = cleaned[fallback_matches[-1].start() :].strip()
        else:
            extracted = cleaned.strip()

    round_err = _check_review_round_heading(extracted, expected_round)
    if round_err:
        return "", round_err
    return extracted, None


def is_transcript_extract_enabled() -> bool:
    """Return True when Priority-2 transcript extraction is enabled."""
    return common.is_feature_enabled(
        "transcript_extract",
        env_var="HM_TRANSCRIPT_EXTRACT",
        default=True,
    )


def _capture_review_from_session_transcript(
    addr: str,
    expected_round: Optional[int],
    min_bytes: int,
    profile: str,
    since_ts: float = 0.0,
) -> Tuple[Optional[str], Dict[str, Any]]:
    """Priority-2 fallback: extract last assistant Markdown reply via injected TranscriptProvider."""
    meta: Dict[str, Any] = {
        "session_transcript_attempted": True,
        "session_transcript_ok": False,
    }
    if not is_transcript_extract_enabled():
        meta["session_transcript_attempted"] = False
        meta["session_transcript_error"] = "session transcript extraction disabled"
        return None, meta

    provider = ports.get_transcript_provider()
    if provider is None:
        meta["session_transcript_attempted"] = False
        meta["session_transcript_error"] = "no transcript provider configured"
        return None, meta

    min_mtime = since_ts if since_ts > 0.0 else None
    try:
        text, provider_meta = provider.extract(addr, min_mtime=min_mtime)
    except Exception as exc:
        meta["session_transcript_error"] = f"transcript extract error: {exc}"
        return None, meta

    if isinstance(provider_meta, dict):
        meta.update(provider_meta)

    if not text or not text.strip():
        meta.setdefault(
            "session_transcript_error",
            "no assistant text found in session transcript",
        )
        return None, meta

    cleaned = text.strip()
    round_err = _check_review_round_heading(cleaned, expected_round)
    size_bytes = len(cleaned.encode("utf-8"))
    size_ok = size_bytes >= min_bytes
    profile_ok, profile_issues = (
        (False, [round_err])
        if round_err
        else validate_artifact_content(cleaned, profile)
    )
    if not size_ok or not profile_ok:
        problems: List[str] = []
        if not size_ok:
            problems.append(
                f"transcript output too small: {size_bytes} bytes < min_bytes {min_bytes}"
            )
        problems.extend(profile_issues)
        meta["session_transcript_error"] = "; ".join(problems)
        return None, meta

    meta["session_transcript_ok"] = True
    meta["size_bytes"] = size_bytes
    meta["size_ok"] = True
    meta["profile_ok"] = True
    meta["profile_issues"] = []
    return cleaned, meta


def _evaluate_existing_artifact(
    artifact_path: Path,
    min_bytes: int,
    since_ts: float,
    profile: str,
) -> Tuple[bool, Dict[str, Any], List[str]]:
    """Validate an on-disk artifact for existence, size, mtime freshness, and profile fields."""
    checks: Dict[str, Any] = {
        "exists": False,
        "size_bytes": 0,
        "min_bytes": min_bytes,
        "size_ok": False,
        "mtime": None,
        "since": since_ts,
        "fresh_ok": False,
        "profile": profile,
        "profile_ok": False,
        "profile_issues": [],
    }
    errors: List[str] = []

    if not artifact_path.is_file():
        errors.append(f"artifact not found: {artifact_path}")
        return False, checks, errors

    checks["exists"] = True
    try:
        st = artifact_path.stat()
    except OSError as exc:
        errors.append(f"failed to stat artifact {artifact_path}: {exc}")
        return False, checks, errors

    checks["size_bytes"] = st.st_size
    checks["mtime"] = st.st_mtime
    if st.st_size >= min_bytes:
        checks["size_ok"] = True
    else:
        errors.append(
            f"artifact too small: {st.st_size} bytes < min_bytes {min_bytes}"
        )

    if since_ts == 0.0 or st.st_mtime > since_ts:
        checks["fresh_ok"] = True
    else:
        errors.append(
            f"stale artifact: mtime {st.st_mtime:.3f} <= since {since_ts:.3f}"
        )

    try:
        text = artifact_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        errors.append(f"failed to read artifact {artifact_path}: {exc}")
        checks["profile_issues"] = [str(exc)]
        return False, checks, errors

    profile_ok, profile_issues = validate_artifact_content(text, profile)
    checks["profile_ok"] = profile_ok
    checks["profile_issues"] = profile_issues
    if not profile_ok:
        errors.extend(profile_issues)

    ok = (
        checks["exists"]
        and checks["size_ok"]
        and checks["fresh_ok"]
        and checks["profile_ok"]
    )
    return ok, checks, errors
