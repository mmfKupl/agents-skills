"""Vendor detection and quota-aware multi-vendor selection for Blueprint workflows.

Kept as a small leaf module (no imports of project_watch, agent_projects, or verify_diff)
so every CLI entry point can route cleanly without circular imports.
"""

from __future__ import annotations

import os
from typing import Any, Mapping, Sequence

import run_chat
import run_dispatch
import run_manifest as manifest
import usage_limits

DEFAULT_VENDOR_ORDER: tuple[str, ...] = ("gemini", "claude", "codex")
VENDOR_ORDER_ENV = "AGENT_RUNNER_VENDOR_ORDER"


def detect_session_vendor(env: Mapping[str, str] | None = None) -> str | None:
    """Return the active interactive/headless chat vendor, or None outside an agent session."""
    source = os.environ if env is None else env
    if source.get("CODEX_THREAD_ID"):
        return "codex"
    if source.get("ANTIGRAVITY_AGENT") == "1" or source.get("ANTIGRAVITY_CONVERSATION_ID"):
        return "gemini"
    if source.get("CLAUDECODE") == "1" or source.get("CLAUDE_CODE_SESSION_ID"):
        return "claude"
    return None


def normalize_order(order: Sequence[str] | str | None = None) -> list[str]:
    """Normalize a vendor preference order into unique valid vendor names."""
    raw_items: list[str]
    if order is None:
        env_val = (os.environ.get(VENDOR_ORDER_ENV) or "").strip()
        raw_items = [item.strip() for item in env_val.split(",") if item.strip()] if env_val else list(DEFAULT_VENDOR_ORDER)
    elif isinstance(order, str):
        raw_items = [item.strip() for item in order.split(",") if item.strip()]
    else:
        raw_items = [str(item).strip() for item in order if str(item).strip()]

    result: list[str] = []
    for item in raw_items:
        vendor = manifest.vendor_name(item.lower())
        if vendor in usage_limits.VENDORS and vendor not in result:
            result.append(vendor)
    if not result:
        return list(DEFAULT_VENDOR_ORDER)
    return result


def is_vendor_installed(vendor: str) -> bool:
    """Return True when the vendor's CLI binary can be located."""
    try:
        run_chat._binary(manifest.vendor_name(vendor))
        return True
    except (KeyError, manifest.ManifestError):
        return False


def _probe_candidate(
    vendor: str,
    model_id: str,
    reserve: int,
    snapshot: dict[str, Any],
) -> dict[str, Any]:
    peer_model = run_dispatch.vendor_model(model_id, vendor)
    if not is_vendor_installed(vendor):
        return {
            "vendor": vendor,
            "model": peer_model,
            "installed": False,
            "readable": False,
            "left": None,
            "window": None,
            "healthy": False,
            "reason": f"{vendor} CLI binary is not installed",
        }
    if reserve <= 0:
        return {
            "vendor": vendor,
            "model": peer_model,
            "installed": True,
            "readable": True,
            "left": None,
            "window": None,
            "healthy": True,
            "reason": "reserve disabled",
        }
    window, readable = usage_limits.vendor_limiting_window(vendor, peer_model, snapshot)
    if not readable:
        return {
            "vendor": vendor,
            "model": peer_model,
            "installed": True,
            "readable": False,
            "left": None,
            "window": None,
            "healthy": False,
            "reason": f"{vendor} usage limits could not be read",
        }
    if window is None:
        return {
            "vendor": vendor,
            "model": peer_model,
            "installed": True,
            "readable": True,
            "left": 100.0,
            "window": None,
            "healthy": True,
            "reason": "no limiting window reported",
        }
    left_pct = round(float(window["left"]), 1)
    healthy = left_pct >= reserve
    reason = (
        f"{left_pct:.0f}% left on {window['name']} (>= {reserve}%)"
        if healthy
        else f"{vendor} has {left_pct:.0f}% of its {window['name']} limit left (< {reserve}% reserve)"
    )
    return {
        "vendor": vendor,
        "model": peer_model,
        "installed": True,
        "readable": True,
        "left": left_pct,
        "window": window,
        "healthy": healthy,
        "reason": reason,
    }


def select_vendor(
    model: str = "t3",
    *,
    preferred: str | None = None,
    order: Sequence[str] | str | None = None,
    reserve: int | None = None,
    strict_reserve: bool = False,
    state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Select the best available concrete vendor and its peer model ID.

    Fast-paths on the first healthy installed vendor in preference order so cold CLI
    probes do not block unnecessarily on remaining vendors.
    """
    model_id = manifest._model_id(model) or model
    threshold = usage_limits.configured_reserve() if reserve is None else max(0, int(reserve))
    env_order_set = bool((os.environ.get(VENDOR_ORDER_ENV) or "").strip())
    base_order = normalize_order(order)
    pref_norm = manifest.vendor_name((preferred or "auto").strip().lower())
    valid_preferred = {"auto", "home", *usage_limits.VENDORS}
    if pref_norm not in valid_preferred:
        raise ValueError(f"unsupported vendor {preferred!r}; expected one of {', '.join(sorted(valid_preferred))}")
    session_vendor = detect_session_vendor()

    if pref_norm == "home":
        home_target = session_vendor or run_dispatch.home_vendor()
        pref_norm = home_target

    if pref_norm in usage_limits.VENDORS:
        # Explicit concrete vendor (or resolved `home`) requested by user or trigger.
        snapshot = usage_limits._watch_state() if state is None else state
        probe = _probe_candidate(pref_norm, model_id, threshold if strict_reserve else 0, snapshot)
        if not probe["installed"]:
            return {
                "vendor": None,
                "model": None,
                "status": "unavailable",
                "reason": probe["reason"],
                "candidates": [probe],
                "session_vendor": session_vendor,
            }
        if strict_reserve and not probe["healthy"]:
            return {
                "vendor": None,
                "model": None,
                "status": "below_reserve",
                "reason": probe["reason"],
                "candidates": [probe],
                "session_vendor": session_vendor,
            }
        return {
            "vendor": pref_norm,
            "model": probe["model"],
            "status": "selected",
            "reason": f"explicit vendor {pref_norm} ({probe['reason']})",
            "candidates": [probe],
            "session_vendor": session_vendor,
        }

    candidates: list[str] = []
    if pref_norm == "auto" and session_vendor and order is None and not env_order_set:
        # Inside an active chat with no explicit vendor order override, prefer the host
        # vendor first so primary runs stay cohesive with the caller's environment.
        candidates.append(session_vendor)
    for vendor in base_order:
        if vendor not in candidates:
            candidates.append(vendor)

    snapshot = usage_limits._watch_state() if state is None else state
    probed: list[dict[str, Any]] = []
    for vendor in candidates:
        probe = _probe_candidate(vendor, model_id, threshold, snapshot)
        probed.append(probe)
        if probe["healthy"]:
            return {
                "vendor": vendor,
                "model": probe["model"],
                "status": "selected",
                "reason": probe["reason"],
                "candidates": probed,
                "session_vendor": session_vendor,
            }

    installed = [p for p in probed if p["installed"]]
    if not installed:
        return {
            "vendor": None,
            "model": None,
            "status": "unavailable",
            "reason": "no supported agent CLI (agy, claude, codex) is installed",
            "candidates": probed,
            "session_vendor": session_vendor,
        }

    if strict_reserve:
        reasons = "; ".join(p["reason"] for p in probed)
        return {
            "vendor": None,
            "model": None,
            "status": "below_reserve",
            "reason": reasons,
            "candidates": probed,
            "session_vendor": session_vendor,
        }

    # Best-effort fallback for interactive primary runs: pick the installed vendor with
    # the highest known remaining quota (preferring readable over unreadable).
    best = max(
        installed,
        key=lambda p: (1 if p["readable"] else 0, float(p["left"]) if p["left"] is not None else -1.0),
    )
    return {
        "vendor": best["vendor"],
        "model": best["model"],
        "status": "fallback",
        "reason": f"fallback to {best['vendor']}: {best['reason']}",
        "candidates": probed,
        "session_vendor": session_vendor,
    }


def select_cross_vendor(
    primary_vendor: str,
    model: str = "t3",
    *,
    order: Sequence[str] | str | None = None,
    reserve: int | None = None,
    state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Select a secondary vendor distinct from `primary_vendor` that meets the usage reserve."""
    primary = manifest.vendor_name(primary_vendor.strip().lower())
    model_id = manifest._model_id(model) or model
    threshold = usage_limits.configured_reserve() if reserve is None else max(0, int(reserve))

    env_order_set = bool((os.environ.get(VENDOR_ORDER_ENV) or "").strip())
    candidates: list[str] = []
    if order is not None or env_order_set:
        candidates = [v for v in normalize_order(order) if v != primary]
    else:
        if primary == "claude":
            try:
                preferred_cross = run_dispatch.cross_vendor()
            except manifest.ManifestError:
                preferred_cross = "gemini"
            candidates.append(preferred_cross)
        else:
            candidates.append("claude")
        for vendor in normalize_order(None):
            if vendor != primary and vendor not in candidates:
                candidates.append(vendor)

    snapshot = usage_limits._watch_state() if state is None else state
    probed: list[dict[str, Any]] = []
    for vendor in candidates:
        probe = _probe_candidate(vendor, model_id, threshold, snapshot)
        probed.append(probe)
        if probe["healthy"]:
            return {
                "vendor": vendor,
                "model": probe["model"],
                "status": "selected",
                "reason": probe["reason"],
                "candidates": probed,
            }

    reasons = "; ".join(p["reason"] for p in probed) or "no alternate vendor available"
    return {
        "vendor": None,
        "model": None,
        "status": "skipped_reserve",
        "reason": reasons,
        "candidates": probed,
    }


# ---------------------------------------------------------------------------
# Main-chat model suitability recommendations per skill
# ---------------------------------------------------------------------------

_UTILITY_POLICY: dict[str, Any] = {
    "min_tier": 1,
    "max_tier": 2,
    "recommended": {
        "gemini": "T1–T2 (gemini-4-hydrogen-low / medium)",
        "claude": "T1–T2 (claude-haiku-5-5 / claude-sonnet-5-5)",
        "codex": "T1–T2 (gpt-6-luna / gpt-6.1-terra)",
    },
    "reason_high": "этот скилл делает шаблонную работу с трекером, PR и скриптами — старшая модель здесь сжигает квоту впустую",
    "reason_weak": "для координации скриптов и проверки вывода лучше T1–T2",
}

SKILL_MAIN_MODEL_POLICIES: dict[str, dict[str, Any]] = {
    "develop-task": {
        "min_tier": 2,
        "max_tier": 2,
        "recommended": {
            "gemini": "T2 (gemini-4-hydrogen-medium)",
            "claude": "T2 (claude-sonnet-5-5)",
            "codex": "T2 (gpt-6.1-terra)",
        },
        "reason_high": "код, планирование и Final Review всё равно запускаются через agent-dev / agent-runner на нужных моделях; основному чату хватает T2",
        "reason_weak": "основной чат формулирует Implementation Contract, правит тесты и разбирает падения CI — на T1 выше риск ошибок",
    },
    "review-task": {
        "min_tier": 1,
        "max_tier": 2,
        "recommended": {
            "gemini": "T1–T2 (gemini-4-hydrogen-low / medium)",
            "claude": "T1–T2 (claude-haiku-5-5 / claude-sonnet-5-5)",
            "codex": "T1–T2 (gpt-6-luna / gpt-6.1-terra)",
        },
        "reason_high": "само ревью выполняет agent-review на старших моделях; основной чат только запускает его, показывает отчёт и отвечает на вопросы",
        "reason_weak": "для запуска agent-review и показа отчёта хватает T1–T2",
    },
    "cross-review": {
        "min_tier": 1,
        "max_tier": 2,
        "recommended": {
            "gemini": "T1–T2 (gemini-4-hydrogen-low / medium)",
            "claude": "T1–T2 (claude-haiku-5-5 / claude-sonnet-5-5)",
            "codex": "T1–T2 (gpt-6-luna / gpt-6.1-terra)",
        },
        "reason_high": "оба независимых ревью и их сравнение идут в отдельных запусках; основному чату достаточно T1–T2",
        "reason_weak": "для оркестрации двойного ревью хватает T1–T2",
    },
    "project-master": {
        "min_tier": 1,
        "max_tier": 2,
        "recommended": {
            "gemini": "T1–T2 (gemini-4-hydrogen-low / medium)",
            "claude": "T1–T2 (claude-haiku-5-5 / claude-sonnet-5-5)",
            "codex": "T1–T2 (gpt-6-luna / gpt-6.1-terra)",
        },
        "reason_high": "чат проекта только вызывает команды agent-projects и показывает готовый статус — код и ревью он не делает",
        "reason_weak": "для диспетчера проекта хватает T1–T2",
    },
    "brainstorm-task": {
        "min_tier": 2,
        "max_tier": 3,
        "recommended": {
            "gemini": "T2–T3 (gemini-4-hydrogen-high / gemini-4-neon-medium)",
            "claude": "T2–T3 (claude-sonnet-5-5 / claude-opus-5-5)",
            "codex": "T2–T3 (gpt-6.1-terra / gpt-6.2-sol)",
        },
        "reason_high": "T4 здесь избыточен для обычного brainstorm (если это не глубокая архитектурная задача)",
        "reason_weak": "архитектурный разбор, интервью и текст скоупа пишет сам основной чат — на T1 качество решений заметно ниже",
    },
    "trim-diff": {
        "min_tier": 2,
        "max_tier": 2,
        "recommended": {
            "gemini": "T2 (gemini-4-hydrogen-medium)",
            "claude": "T2 (claude-sonnet-5-5)",
            "codex": "T2 (gpt-6.1-terra)",
        },
        "reason_high": "для сокращения diff без изменения поведения достаточно T2",
        "reason_weak": "для аккуратной чистки кода и тестов без поломок лучше T2",
    },
    "post-scope": _UTILITY_POLICY,
    "post-findings": _UTILITY_POLICY,
    "post-findings-return": _UTILITY_POLICY,
    "approve-merge-return": _UTILITY_POLICY,
    "project-trigger": _UTILITY_POLICY,
    "project-stop": _UTILITY_POLICY,
    "project-remove": _UTILITY_POLICY,
    "visual-evidence": _UTILITY_POLICY,
}


def _classify_main_model(
    raw_model: str,
    effort: str | None = None,
    vendor_hint: str | None = None,
) -> dict[str, Any]:
    """Classify a detected main-chat model into vendor, effective tier range (1..4), and display label."""
    cleaned = raw_model.strip()
    lower = cleaned.lower()
    suffix_match = manifest._ANTIGRAVITY_EFFORT_SUFFIX.search(lower)
    eff = (effort or (suffix_match.group(1) if suffix_match else None) or "").strip().lower() or None
    normalized = manifest._model_id(cleaned) or lower

    if normalized.startswith("gemini-") or "hydrogen" in lower or "carbon" in lower or "neon" in lower:
        vendor = "gemini"
        if normalized == "gemini-4-carbon" or "carbon" in lower:
            tier_min, tier_max, tier_label, avoid = 2, 2, "T2", True
        elif normalized == "gemini-4-hydrogen" or "hydrogen" in lower:
            avoid = False
            if eff in ("none", "low"):
                tier_min, tier_max, tier_label = 1, 1, "T1"
            elif eff in ("medium", "high", "xhigh", "max"):
                tier_min, tier_max, tier_label = 2, 2, "T2"
            else:
                tier_min, tier_max, tier_label = 1, 2, "T1–T2"
        elif normalized == "gemini-4-neon" or "neon" in lower:
            avoid = False
            if eff in ("xhigh", "max"):
                tier_min, tier_max, tier_label = 4, 4, "T4"
            else:
                tier_min, tier_max, tier_label = 3, 3, "T3"
        else:
            tier_min, tier_max, tier_label, avoid = 2, 2, "T2", False
    elif normalized.startswith("claude-") or any(k in lower for k in ("haiku", "sonnet", "opus", "fable")):
        vendor = "claude"
        avoid = False
        if "haiku" in normalized:
            tier_min, tier_max, tier_label = 1, 1, "T1"
        elif "sonnet" in normalized:
            tier_min, tier_max, tier_label = 2, 2, "T2"
        elif "fable" in normalized:
            tier_min, tier_max, tier_label = 4, 4, "T4"
        else:
            tier_min, tier_max, tier_label = 3, 3, "T3"
    elif normalized.startswith("gpt-") or any(k in lower for k in ("luna", "terra", "sol", "astra")):
        vendor = "codex"
        avoid = False
        if "luna" in normalized:
            tier_min, tier_max, tier_label = 1, 1, "T1"
        elif "terra" in normalized:
            tier_min, tier_max, tier_label = 2, 2, "T2"
        elif "astra" in normalized:
            tier_min, tier_max, tier_label = 4, 4, "T4"
        else:
            tier_min, tier_max, tier_label = 3, 3, "T3"
    else:
        vendor = manifest.vendor_name(vendor_hint.lower()) if vendor_hint else (detect_session_vendor() or "claude")
        tier_min, tier_max, tier_label, avoid = 0, 0, "unknown", False

    display_id = cleaned if (vendor == "gemini" and suffix_match) else normalized
    label = f"{tier_label} ({display_id})" if tier_label != "unknown" else display_id
    return {
        "vendor": vendor,
        "model": normalized,
        "raw_model": cleaned,
        "effort": eff,
        "tier_min": tier_min,
        "tier_max": tier_max,
        "tier_label": tier_label,
        "display": label,
        "avoid_variant": avoid,
    }


def check_main_model_for_skill(
    skill: str,
    *,
    model: str | None = None,
    effort: str | None = None,
    vendor: str | None = None,
    depth: str | None = None,
    policy_mode: str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Check whether the calling interactive chat's model fits `skill` and recommend an alternative if not."""
    skill_name = skill.strip().lstrip("/$").lower()
    source_env = os.environ if env is None else env

    # Never nag headless or inner workflow runs unless the caller explicitly passed --model.
    if model is None and (
        source_env.get("AGENT_WORKFLOW_INNER") == "1"
        or source_env.get("AGENT_RUNNER_HEADLESS_CHAT") == "1"
    ):
        return {
            "skill": skill_name,
            "fit": "ok",
            "skipped": "headless_or_inner",
            "message": None,
        }

    policy = SKILL_MAIN_MODEL_POLICIES.get(skill_name)
    if policy is None:
        return {
            "skill": skill_name,
            "fit": "unknown",
            "reason": f"no main-chat model policy configured for skill {skill_name!r}",
            "message": None,
        }

    if skill_name == "develop-task" and policy_mode == "main_ceiling":
        return {
            "skill": skill_name,
            "fit": "ok",
            "skipped": "main_ceiling",
            "message": None,
        }

    raw_model = model
    detected_effort = effort
    detected_vendor = vendor
    if not raw_model:
        try:
            info = manifest.resolve_main_model_info()
            raw_model = str(info["raw_model"])
            detected_effort = detected_effort or info.get("effort")
            detected_vendor = detected_vendor or info.get("vendor")
        except manifest.ManifestError as exc:
            return {
                "skill": skill_name,
                "fit": "unknown",
                "reason": str(exc),
                "message": None,
            }

    classified = _classify_main_model(raw_model, effort=detected_effort, vendor_hint=detected_vendor)
    v_key = classified["vendor"] if classified["vendor"] in ("gemini", "claude", "codex") else "claude"
    recommended = policy["recommended"][v_key]

    min_tier = int(policy["min_tier"])
    max_tier = int(policy["max_tier"])
    if skill_name == "brainstorm-task" and (depth or "").strip().lower() == "architectural":
        max_tier = max(max_tier, 4)

    result: dict[str, Any] = {
        "skill": skill_name,
        "vendor": v_key,
        "current_model": classified["raw_model"],
        "current_tier": classified["tier_label"],
        "recommended": recommended,
        "fit": "ok",
        "message": None,
    }

    if classified["tier_min"] == 0:
        result["fit"] = "unknown"
        return result

    sigil = "$" if v_key == "codex" else "/"
    if classified["avoid_variant"]:
        result["fit"] = "avoid_variant"
        result["message"] = (
            f"Совет по модели: `{classified['display']}` расходует квоту Antigravity в разы быстрее — "
            f"для `{sigil}{skill_name}` лучше `{recommended}`."
        )
        return result

    if classified["tier_max"] < min_tier:
        result["fit"] = "too_weak"
        result["message"] = (
            f"Совет по модели: этот чат на `{classified['display']}`, но для `{sigil}{skill_name}` "
            f"лучше `{recommended}` — {policy['reason_weak']}."
        )
        return result

    if classified["tier_min"] > max_tier:
        result["fit"] = "too_high"
        result["message"] = (
            f"Совет по модели: этот чат на `{classified['display']}`, но для `{sigil}{skill_name}` "
            f"достаточно `{recommended}` — {policy['reason_high']}."
        )
        return result

    return result
