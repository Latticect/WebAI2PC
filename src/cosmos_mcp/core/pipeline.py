"""
Layer 0 Lightweight Declarative Pipeline Primitive (`cosmos_mcp.core.pipeline`).

Pure Python >=3.10 standard-library implementation providing safe, zero-eval
multi-step template resolution, declarative condition evaluation, step normalization,
and fair output budgeting for `run_pipeline`.

Every actual tool execution happens at the protocol layer through
`KernelDispatcher.call_tool_raw(...)` so every step enforces full tier permissions,
read-only endpoint isolation, OAuth scopes, session confinement, and audit logging.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

MAX_PIPELINE_STEPS = 12
DEFAULT_PIPELINE_TIMEOUT_SECONDS = 90.0
MAX_PIPELINE_TIMEOUT_SECONDS = 180.0
DEFAULT_PIPELINE_MAX_TOTAL_CHARS = 32000
MAX_PIPELINE_MAX_TOTAL_CHARS = 200000
MAX_TEMPLATE_DEPTH = 12
MAX_INTERPOLATED_STRING_CHARS = 512 * 1024

_STEP_ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,47}$")
_TEMPLATE_TOKEN_RE = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")
_EXACT_TEMPLATE_RE = re.compile(r"^\s*\{\{\s*([^{}]+?)\s*\}\}\s*$")
_ALLOWED_CONDITION_KEYS = frozenset(
    {"path", "ref", "exists", "equals", "eq", "not_equals", "ne", "truthy", "contains", "not_contains"}
)
_DIRECT_STEP_META_KEYS = frozenset({"ok", "skipped", "error", "tool", "json"})


def coerce_vars_dict(raw: Any) -> Tuple[Dict[str, Any], Optional[str]]:
    if raw is None or raw == "":
        return {}, None
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return {}, None
        try:
            parsed = json.loads(s)
        except Exception as exc:
            return {}, f"`vars` must be a valid JSON object: {exc}"
        if not isinstance(parsed, dict):
            return {}, "`vars` JSON value must be an object."
        return dict(parsed), None
    if isinstance(raw, Mapping):
        return dict(raw), None
    return {}, "`vars` must be an object/dictionary."


def coerce_steps_list(raw: Any) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return [], "`steps` must be a non-empty list."
        try:
            parsed = json.loads(s)
        except Exception as exc:
            return [], f"`steps` must be a valid JSON array: {exc}"
        if not isinstance(parsed, list):
            return [], "`steps` JSON value must be an array."
        raw_list: List[Any] = parsed
    elif isinstance(raw, (list, tuple)):
        raw_list = list(raw)
    else:
        return [], "`steps` must be a non-empty list of step objects."

    if not raw_list:
        return [], "`steps` must be a non-empty list."
    if len(raw_list) > MAX_PIPELINE_STEPS:
        return [], f"Too many pipeline steps ({len(raw_list)}); maximum allowed is {MAX_PIPELINE_STEPS}."

    steps: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()
    for idx, entry in enumerate(raw_list):
        if not isinstance(entry, Mapping):
            return [], f"`steps[{idx}]` must be an object with `tool` and optional `id`/`args`/`on_error`/`when`."
        raw_id = str(entry.get("id") or f"step_{idx + 1}").strip()
        if not _STEP_ID_RE.fullmatch(raw_id):
            return [], f"Invalid step id `{raw_id}` at index {idx}; must match `^[A-Za-z_][A-Za-z0-9_-]{{0,47}}$`."
        if raw_id in seen_ids:
            return [], f"Duplicate step id `{raw_id}` at index {idx}."
        seen_ids.add(raw_id)

        tool_name = str(entry.get("tool") or "").strip()
        if not tool_name:
            return [], f"`tool` is required for step `{raw_id}`."

        raw_args = entry.get("args")
        if raw_args is None or raw_args == "":
            step_args: Dict[str, Any] = {}
        elif isinstance(raw_args, str):
            try:
                parsed_args = json.loads(raw_args)
            except Exception as exc:
                return [], f"`args` for step `{raw_id}` must be a valid JSON object: {exc}"
            if not isinstance(parsed_args, dict):
                return [], f"`args` for step `{raw_id}` must be an object."
            step_args = dict(parsed_args)
        elif isinstance(raw_args, Mapping):
            step_args = dict(raw_args)
        else:
            return [], f"`args` for step `{raw_id}` must be an object."

        on_error = str(entry.get("on_error") or "stop").strip().lower()
        if on_error not in ("stop", "continue"):
            return [], f"Invalid `on_error` `{on_error}` for step `{raw_id}`; expected 'stop' or 'continue'."

        when_val = entry.get("when")
        if when_val is not None and not isinstance(when_val, (str, Mapping)):
            return [], f"`when` for step `{raw_id}` must be a string path or condition object."

        steps.append(
            {
                "id": raw_id,
                "index": idx,
                "tool": tool_name,
                "args": step_args,
                "on_error": on_error,
                "when": when_val,
            }
        )
    return steps, None


def _strip_outer_braces(expr: str) -> str:
    s = str(expr or "").strip()
    m = _EXACT_TEMPLATE_RE.fullmatch(s)
    return m.group(1).strip() if m else s


def lookup_pipeline_path(
    expr: str,
    step_outputs: Mapping[str, Any],
    vars_map: Mapping[str, Any],
) -> Tuple[bool, Any, str]:
    """Safely traverse `vars.*` or `steps.<id>[.json].*` without `eval`/`exec`/`getattr`."""
    clean = _strip_outer_braces(expr)
    if not clean:
        return False, None, "Empty template reference."
    segs = [p.strip() for p in clean.split(".")]
    if any(not sg for sg in segs):
        return False, None, f"Malformed template reference `{clean}`."
    for sg in segs:
        if sg.startswith("_"):
            return False, None, f"Private/dunder segment `{sg}` is forbidden in template reference `{clean}`."

    root = segs[0]
    if root == "vars":
        cur: Any = vars_map
        rem = segs[1:]
        if not rem:
            return True, cur, ""
    elif root == "steps":
        if len(segs) < 2:
            return False, None, f"Step reference `{clean}` must include a step id (`steps.<id>...`)."
        sid = segs[1]
        if sid not in step_outputs:
            return False, None, f"Referenced step `{sid}` has not produced output yet."
        step_rec = step_outputs[sid]
        rem = segs[2:]
        if not rem:
            return True, step_rec, ""
        head = rem[0]
        if isinstance(step_rec, Mapping):
            if head == "json":
                cur = step_rec.get("json")
                rem = rem[1:]
            elif head in _DIRECT_STEP_META_KEYS and head in step_rec:
                cur = step_rec[head]
                rem = rem[1:]
            elif isinstance(step_rec.get("json"), Mapping) and head in step_rec["json"]:
                cur = step_rec["json"]
            else:
                return False, None, f"Field `{head}` not found on step `{sid}`."
        else:
            return False, None, f"Step `{sid}` output is not an object."
    else:
        return False, None, f"Unsupported template root `{root}` in `{clean}` (expected `steps` or `vars`)."

    for seg in rem:
        if isinstance(cur, Mapping):
            if seg not in cur:
                return False, None, f"Key `{seg}` not found while resolving `{clean}`."
            cur = cur[seg]
        elif isinstance(cur, (list, tuple)):
            if not seg.isdigit():
                return False, None, f"Expected non-negative integer index for list segment `{seg}` in `{clean}`."
            idx = int(seg)
            if idx < 0 or idx >= len(cur):
                return False, None, f"Index `{idx}` out of range (len={len(cur)}) while resolving `{clean}`."
            cur = cur[idx]
        else:
            return False, None, f"Cannot traverse segment `{seg}` on scalar value in `{clean}`."
    return True, cur, ""


def resolve_pipeline_templates(
    obj: Any,
    step_outputs: Mapping[str, Any],
    vars_map: Mapping[str, Any],
    *,
    _depth: int = 0,
) -> Tuple[Any, Optional[str]]:
    if _depth > MAX_TEMPLATE_DEPTH:
        return None, f"Template nesting depth exceeded limit ({MAX_TEMPLATE_DEPTH})."
    if isinstance(obj, str):
        exact = _EXACT_TEMPLATE_RE.fullmatch(obj)
        if exact:
            found, val, reason = lookup_pipeline_path(exact.group(1), step_outputs, vars_map)
            if not found:
                return None, reason
            return val, None

        if "{{" not in obj:
            return obj, None

        first_err: List[str] = []

        def _repl(match: re.Match[str]) -> str:
            if first_err:
                return match.group(0)
            found, val, reason = lookup_pipeline_path(match.group(1), step_outputs, vars_map)
            if not found:
                first_err.append(reason)
                return match.group(0)
            if val is None:
                return ""
            if isinstance(val, (dict, list)):
                return json.dumps(val, ensure_ascii=False)
            return str(val)

        rendered = _TEMPLATE_TOKEN_RE.sub(_repl, obj)
        if first_err:
            return None, first_err[0]
        if len(rendered) > MAX_INTERPOLATED_STRING_CHARS:
            return None, f"Interpolated string exceeded {MAX_INTERPOLATED_STRING_CHARS} characters."
        return rendered, None

    if isinstance(obj, list):
        out_l: List[Any] = []
        for item in obj:
            res_it, err_it = resolve_pipeline_templates(item, step_outputs, vars_map, _depth=_depth + 1)
            if err_it is not None:
                return None, err_it
            out_l.append(res_it)
        return out_l, None

    if isinstance(obj, dict):
        out_d: Dict[str, Any] = {}
        for k, v in obj.items():
            res_v, err_v = resolve_pipeline_templates(v, step_outputs, vars_map, _depth=_depth + 1)
            if err_v is not None:
                return None, err_v
            out_d[str(k)] = res_v
        return out_d, None

    return obj, None


def evaluate_pipeline_condition(
    when: Any,
    step_outputs: Mapping[str, Any],
    vars_map: Mapping[str, Any],
) -> Tuple[bool, Optional[str]]:
    if when is None:
        return True, None
    if isinstance(when, str):
        expr = _strip_outer_braces(when)
        if not expr:
            return True, None
        found, val, _reason = lookup_pipeline_path(expr, step_outputs, vars_map)
        return bool(found and val), None
    if isinstance(when, Mapping):
        unknown = [str(k) for k in when.keys() if str(k) not in _ALLOWED_CONDITION_KEYS]
        if unknown:
            return False, f"Unsupported `when` condition key(s): {', '.join(unknown)}."
        if "exists" in when:
            exists_expr = str(when.get("exists") or "").strip()
            if not exists_expr:
                return False, "`when.exists` must be a non-empty template path."
            found, _val, _reason = lookup_pipeline_path(exists_expr, step_outputs, vars_map)
            return found, None
        path_expr = str(when.get("path") or when.get("ref") or "").strip()
        if not path_expr:
            return False, "`when` object must include `path`/`ref` or `exists`."
        found, val, _reason = lookup_pipeline_path(path_expr, step_outputs, vars_map)
        if "equals" in when or "eq" in when:
            expected = when["equals"] if "equals" in when else when["eq"]
            return bool(found and val == expected), None
        if "not_equals" in when or "ne" in when:
            expected = when["not_equals"] if "not_equals" in when else when["ne"]
            return bool((not found) or val != expected), None
        if "truthy" in when:
            want = bool(when["truthy"])
            return (bool(val) == want) if found else (not want), None
        if "contains" in when:
            needle = when["contains"]
            if not found or not isinstance(val, (str, list, tuple, dict)):
                return False, None
            return (needle in val), None
        if "not_contains" in when:
            needle = when["not_contains"]
            if not found or not isinstance(val, (str, list, tuple, dict)):
                return True, None
            return (needle not in val), None
        return bool(found and val), None
    return False, "Unsupported `when` condition type."


def normalize_step_result_payload(raw_res: Any) -> Dict[str, Any]:
    if isinstance(raw_res, dict):
        return dict(raw_res)
    if isinstance(raw_res, list):
        meta: Dict[str, Any] = {}
        for blk in raw_res:
            if isinstance(blk, dict) and blk.get("type") == "text" and isinstance(blk.get("text"), str):
                try:
                    parsed = json.loads(blk["text"])
                    if isinstance(parsed, dict):
                        meta = dict(parsed)
                        break
                except Exception:
                    pass
        meta.setdefault("ok", True)
        meta["multimodal_omitted"] = True
        return meta
    return {"ok": True, "value": raw_res}


def _shrink_payload_to_cap(payload: Any, cap_chars: int) -> Dict[str, Any]:
    if isinstance(payload, dict):
        ser = json.dumps(payload, ensure_ascii=False)
        if len(ser) <= cap_chars:
            return payload
        slim: Dict[str, Any] = {
            "ok": payload.get("ok", True),
            "truncated": True,
            "original_chars": len(ser),
        }
        for k in ("error", "error_code", "path", "count", "exit_code", "sha", "branch"):
            if k in payload:
                v = payload[k]
                slim[k] = v[:400] if isinstance(v, str) else v
        preview_budget = max(120, cap_chars - len(json.dumps(slim, ensure_ascii=False)) - 48)
        slim["preview"] = ser[:preview_budget]
        return slim
    ser_o = json.dumps(payload, ensure_ascii=False)
    return {
        "ok": True,
        "truncated": True,
        "original_chars": len(ser_o),
        "preview": ser_o[: max(120, cap_chars - 80)],
    }


def apply_pipeline_output_budget(
    step_records: Sequence[Mapping[str, Any]],
    *,
    return_intermediate: bool = True,
    max_total_chars: int = DEFAULT_PIPELINE_MAX_TOTAL_CHARS,
) -> Tuple[List[Dict[str, Any]], int, bool]:
    eff_budget = max(2000, min(int(max_total_chars or DEFAULT_PIPELINE_MAX_TOTAL_CHARS), MAX_PIPELINE_MAX_TOTAL_CHARS))
    out: List[Dict[str, Any]] = [dict(r) for r in step_records]

    last_exec_idx = -1
    for i, rec in enumerate(out):
        if not rec.get("skipped") and "result" in rec:
            last_exec_idx = i

    if not return_intermediate and len(out) > 1:
        for i, rec in enumerate(out):
            if i != last_exec_idx and not rec.get("skipped") and "result" in rec:
                res_obj = rec["result"]
                rec["result"] = {
                    "ok": bool(res_obj.get("ok", True)) if isinstance(res_obj, Mapping) else True,
                    "omitted": True,
                    "hint": "Intermediate payload omitted (return_intermediate=False).",
                }

    total_chars = len(json.dumps(out, ensure_ascii=False))
    if last_exec_idx >= 0:
        total_chars += len(json.dumps(out[last_exec_idx].get("result"), ensure_ascii=False))
    truncated = False
    if total_chars > eff_budget and last_exec_idx >= 0:
        truncated = True
        exec_indices = [i for i, r in enumerate(out) if not r.get("skipped") and "result" in r]
        # Account for the final step's result appearing both in `steps` and top-level `final_result`
        if len(exec_indices) == 1:
            per_step = {exec_indices[0]: max(320, int((eff_budget - 240) / 2))}
        else:
            final_cap = max(360, int(eff_budget * 0.38))
            other_budget = max(300, eff_budget - (2 * final_cap) - 140 * len(out))
            other_share = max(180, other_budget // max(1, len(exec_indices) - 1))
            per_step = {i: (final_cap if i == last_exec_idx else other_share) for i in exec_indices}
        for i in exec_indices:
            out[i]["result"] = _shrink_payload_to_cap(out[i]["result"], per_step[i])
        total_chars = len(json.dumps(out, ensure_ascii=False)) + len(
            json.dumps(out[last_exec_idx].get("result"), ensure_ascii=False)
        )
    return out, total_chars, truncated
