"""Vendor detection and quota-aware multi-vendor selection for the scheme workflows.

Kept as a small leaf module (no imports of project_watch or agent_projects)
so every CLI entry point can route cleanly without circular imports.
"""

from __future__ import annotations

import contextlib
import os
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

import agent_models
import agent_vendors
import main_chat
import usage_limits
from agent_models import RunnerError

DEFAULT_VENDOR_ORDER: tuple[str, ...] = ("claude", "gemini")
VENDOR_ORDER_ENV = "AGENT_RUNNER_VENDOR_ORDER"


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
        vendor = agent_vendors.vendor_name(item.lower())
        if vendor in agent_vendors.NAMES and vendor not in result:
            result.append(vendor)
    if not result:
        return list(DEFAULT_VENDOR_ORDER)
    return result


def is_vendor_installed(vendor: str) -> bool:
    """Return True when the vendor's CLI binary can be located."""
    try:
        agent_vendors.binary(agent_vendors.vendor_name(vendor))
        return True
    except RunnerError:
        return False


@dataclass(frozen=True)
class Seat:
    """Where one review of a change runs. `vendor` is None when it cannot run; `moved` says why it
    is not where it was planned, `lower` that it takes a lower model of its vendor."""

    vendor: str | None
    lower: bool = False
    moved: str = ""


# The first two reviews go to other vendors than the author's; a third goes to the author's own.
CROSS_REVIEWS = 2


def other_vendors(own: str) -> tuple[str, ...]:
    return tuple(name for name in agent_vendors.NAMES if name != own)


def review_seats(own: str, count: int, low: Callable[[str], str | None], has_lower: Callable[[str], bool], *,
                 lead: Sequence[str] = (), used: Sequence[str] = (),
                 gap: Callable[[str], str | None] | None = None) -> list[Seat]:
    """The vendors of `count` reviews of one change written on `own`: the one place that chooses them.

    A review goes to the first other vendor that is installed, has its limit (`low` returns None) and
    has no review of this change yet, `used` included; `lead` names the vendor to try first for each.
    A vendor with a `gap`, a step of the run it cannot do, gets none.
    When none is left it goes to `own`, whose limit is not asked. Two reviews never share a model, so
    a second one on `own` takes a lower model, and one with no model left does not run.
    """
    taken, known, seats = list(used), {}, []

    def unable(vendor: str) -> str | None:
        if not is_vendor_installed(vendor):
            return f"{agent_vendors.label(vendor)} is not installed"
        return gap(vendor) if gap else None

    def problem(vendor: str) -> str | None:
        if vendor not in known:
            known[vendor] = unable(vendor) or low(vendor)
        return known[vendor]

    for number in range(count):
        first = lead[number] if number < len(lead) else own if number >= CROSS_REVIEWS else None
        reasons: list[str] = []
        chosen = None
        for vendor in sorted(other_vendors(own), key=lambda name: name != first) if first != own else ():
            if vendor in taken:
                continue
            reason = problem(vendor)
            if reason is None:
                chosen = vendor
                break
            reasons.append(reason)
        moved = "; ".join(reasons)
        if chosen:
            seats.append(Seat(chosen, moved=moved))
        elif unable(own):
            seats.append(Seat(None, moved="; ".join([*reasons, str(unable(own))])))
        elif own not in taken:
            chosen = own
            seats.append(Seat(own, moved=moved or ("" if first == own else "no other vendor is left for it")))
        elif taken.count(own) == 1 and has_lower(own):
            chosen = own
            seats.append(Seat(own, lower=True, moved=moved or (
                "its own model already reviews this change" if first == own else "no other vendor is left for it")))
        else:
            seats.append(Seat(None, moved=moved or "no vendor or model is left for it"))
        if chosen:
            taken.append(chosen)
    return seats


def seat_note(seat: Seat, own: str) -> str:
    """How a moved review is marked in a report, after its name."""
    if seat.vendor is None:
        return f"did not run: {seat.moved}."
    where = f"on {agent_vendors.label(seat.vendor)}"
    where += " with a lower model" if seat.lower else " in a clean session" if seat.vendor == own else ""
    return f"{where}: {seat.moved}."


def _probe_candidate(
    vendor: str,
    model_id: str,
    reserve: int,
    snapshot: dict[str, Any],
) -> dict[str, Any]:
    peer_model = agent_models.peer(model_id, vendor)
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
    model_id = agent_models.model_id(model) or model
    threshold = usage_limits.configured_reserve() if reserve is None else max(0, int(reserve))
    env_order_set = bool((os.environ.get(VENDOR_ORDER_ENV) or "").strip())
    base_order = normalize_order(order)
    pref_norm = agent_vendors.vendor_name((preferred or "auto").strip().lower())
    valid_preferred = {"auto", "home", *agent_vendors.NAMES}
    if pref_norm not in valid_preferred:
        raise ValueError(f"unsupported vendor {preferred!r}; expected one of {', '.join(sorted(valid_preferred))}")
    session_vendor = agent_vendors.session_vendor()

    if pref_norm == "home":
        pref_norm = agent_vendors.home_vendor()

    if pref_norm in agent_vendors.NAMES:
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
            "reason": "no supported agent CLI (claude, agy, codex) is installed",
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
    primary = agent_vendors.vendor_name(primary_vendor.strip().lower())
    model_id = agent_models.model_id(model) or model
    threshold = usage_limits.configured_reserve() if reserve is None else max(0, int(reserve))

    env_order_set = bool((os.environ.get(VENDOR_ORDER_ENV) or "").strip())
    candidates: list[str] = []
    if order is not None or env_order_set:
        candidates = [v for v in normalize_order(order) if v != primary]
    else:
        # A cross vendor the environment names wrongly is skipped; the order below still applies.
        with contextlib.suppress(RunnerError):
            candidates.append(agent_vendors.cross_vendor(primary))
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

# `writes_scope`: with no Scope yet, the chat of this skill does the chat steps of the named one first, whose tiers then fit too.
SKILL_MAIN_MODEL_POLICIES: dict[str, dict[str, Any]] = {
    "develop-task": {
        "min_tier": 2,
        "max_tier": 2,
        "recommended": {
            "gemini": "T2 (gemini-helium-medium)",
            "claude": "T2 (claude-sonnet-5-6)",
            "codex": "T2 (gpt-6.3-astra, medium)",
        },
        "reason_high": "код и ревью всё равно запускаются через agent-dev / agent-runner на нужных моделях; основному чату хватает T2",
        "reason_weak": "основной чат формулирует Implementation Contract, правит тесты и разбирает падения CI — на T1 выше риск ошибок",
        "writes_scope": "brainstorm-task",
    },
    "review-task": {
        "min_tier": 1,
        "max_tier": 2,
        "recommended": {
            "gemini": "T1–T2 (gemini-helium-low / medium)",
            "claude": "T1–T2 (claude-haiku-5-5 / claude-sonnet-5-6)",
            "codex": "T1–T2 (gpt-6.1-terra / gpt-6.3-astra, medium)",
        },
        "reason_high": "само ревью выполняет agent-review на старших моделях; основной чат только запускает его, показывает отчёт и отвечает на вопросы",
        "reason_weak": "для запуска agent-review и показа отчёта хватает T1–T2",
    },
    "cross-review": {
        "min_tier": 1,
        "max_tier": 2,
        "recommended": {
            "gemini": "T1–T2 (gemini-helium-low / medium)",
            "claude": "T1–T2 (claude-haiku-5-5 / claude-sonnet-5-6)",
            "codex": "T1–T2 (gpt-6.1-terra / gpt-6.3-astra, medium)",
        },
        "reason_high": "оба независимых ревью и их сравнение идут в отдельных запусках; основному чату достаточно T1–T2",
        "reason_weak": "для оркестрации двойного ревью хватает T1–T2",
    },
    "project-master": {
        "min_tier": 1,
        "max_tier": 2,
        "recommended": {
            "gemini": "T1–T2 (gemini-helium-low / medium)",
            "claude": "T1–T2 (claude-haiku-5-5 / claude-sonnet-5-6)",
            "codex": "T1–T2 (gpt-6.1-terra / gpt-6.3-astra, medium)",
        },
        "reason_high": "чат проекта только вызывает команды agent-projects и показывает готовый статус — код и ревью он не делает",
        "reason_weak": "для диспетчера проекта хватает T1–T2",
    },
    "brainstorm-task": {
        "min_tier": 2,
        "max_tier": 3,
        "recommended": {
            "gemini": "T2–T3 (gemini-helium-high / gemini-4-neon-medium)",
            "claude": "T2–T3 (claude-sonnet-5-6 / claude-opus-5-6)",
            "codex": "T2–T3 (gpt-6.3-astra, medium / high)",
        },
        "reason_high": "T4 здесь избыточен для обычного brainstorm (если это не глубокая архитектурная задача)",
        "reason_weak": "архитектурный разбор, интервью и текст скоупа пишет сам основной чат — на T1 качество решений заметно ниже",
    },
    "triage-review": {
        "min_tier": 2,
        "max_tier": 3,
        "recommended": {
            "gemini": "T2–T3 (gemini-helium-medium / gemini-4-neon-medium)",
            "claude": "T2–T3 (claude-sonnet-5-6 / claude-opus-5-6)",
            "codex": "T2–T3 (gpt-6.3-astra, medium / high)",
        },
        "reason_high": "T4 здесь избыточен для разбора комментариев ревью",
        "reason_weak": "разбор замечаний, проверка по коду и аргументация ответов идут в основном чате — на T1 выше риск согласиться с ошибкой ревьюера",
    },
    "ui-mockup": {
        "min_tier": 2,
        "max_tier": 3,
        "recommended": {
            "gemini": "T2 (gemini-helium-medium)",
            "claude": "T2 (claude-sonnet-5-6)",
            "codex": "T2 (gpt-6.3-astra, medium)",
        },
        "reason_high": "для быстрых UI-мокапов в Storybook и съёмки Playwright хватает T2–T3, T4 избыточен",
        "reason_weak": "правки Angular/Storybook-компонентов и Playwright-сценария идут прямо в основном чате — на T1 выше риск сломать сборку или вёрстку",
    },
}


def _classify_main_model(
    raw_model: str,
    effort: str | None = None,
    vendor_hint: str | None = None,
) -> dict[str, Any]:
    """Classify a detected main-chat model into vendor, effective tier range (1..4), and display label."""
    cleaned = raw_model.strip()
    lower = cleaned.lower()
    suffix_match = agent_vendors.get("gemini").EFFORT_SUFFIX.search(lower)
    eff = (effort or (suffix_match.group(1) if suffix_match else None) or "").strip().lower() or None
    normalized = agent_models.model_id(cleaned) or lower

    if normalized.startswith("gemini-") or "helium" in lower or "hydrogen" in lower or "carbon" in lower or "neon" in lower:
        vendor = "gemini"
        if normalized == "gemini-4-carbon" or "carbon" in lower:
            tier_min, tier_max, tier_label = 4, 4, "T4"
        elif normalized in ("gemini-helium", "gemini-4-hydrogen") or "helium" in lower or "hydrogen" in lower:
            if eff in ("none", "low"):
                tier_min, tier_max, tier_label = 1, 1, "T1"
            elif eff in ("medium", "high", "xhigh", "max"):
                tier_min, tier_max, tier_label = 2, 2, "T2"
            else:
                tier_min, tier_max, tier_label = 1, 2, "T1–T2"
        elif normalized == "gemini-4-neon" or "neon" in lower:
            tier_min, tier_max, tier_label = 3, 3, "T3"
        else:
            tier_min, tier_max, tier_label = 2, 2, "T2"
    elif normalized.startswith("gpt-") and ("astra" in lower or "terra" in lower):
        vendor = "codex"
        # On Codex the effort sets the tier.
        tier = 1 if "terra" in lower else {"high": 3, "xhigh": 4, "max": 4}.get(eff or "", 2)
        tier_min, tier_max, tier_label = tier, tier, f"T{tier}"
    elif normalized.startswith("claude-") or any(k in lower for k in ("haiku", "sonnet", "opus", "fable")):
        vendor = "claude"
        if "haiku" in normalized:
            tier_min, tier_max, tier_label = 1, 1, "T1"
        elif "sonnet" in normalized:
            tier_min, tier_max, tier_label = 2, 2, "T2"
        elif "fable" in normalized:
            tier_min, tier_max, tier_label = 4, 4, "T4"
        else:
            tier_min, tier_max, tier_label = 3, 3, "T3"
    elif normalized.startswith("gpt-"):
        vendor = "codex"
        # A GPT model the runner has no row for, such as an older one, has no known tier.
        label = agent_models.tier_label(normalized, eff or "")
        tier_min = tier_max = int(label[1:]) if label else 0
        tier_label = label or "unknown"
    else:
        vendor = agent_vendors.vendor_name(vendor_hint.lower()) if vendor_hint else agent_vendors.home_vendor()
        tier_min, tier_max, tier_label = 0, 0, "unknown"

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
    }


def check_main_model_for_skill(
    skill: str,
    *,
    model: str | None = None,
    effort: str | None = None,
    vendor: str | None = None,
    depth: str | None = None,
    policy_mode: str | None = None,
    has_scope: bool | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Check whether the calling interactive chat's model fits `skill` and recommend an alternative if not.
    `has_scope`: whether the task has a Scope; None before a run looked for one, and then a chat that fits either case fits."""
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
            info = main_chat.model_info()
            raw_model = str(info["raw_model"])
            detected_effort = detected_effort or info.get("effort")
            detected_vendor = detected_vendor or info.get("vendor")
        except RunnerError as exc:
            return {
                "skill": skill_name,
                "fit": "unknown",
                "reason": str(exc),
                "message": None,
            }

    scoping = SKILL_MAIN_MODEL_POLICIES[policy["writes_scope"]] if "writes_scope" in policy else None
    if scoping and has_scope is None:
        policy = {**policy, "max_tier": scoping["max_tier"]}
    elif scoping and not has_scope:
        policy = {**policy, **{key: scoping[key] for key in ("max_tier", "recommended", "reason_high")}}

    classified = _classify_main_model(raw_model, effort=detected_effort, vendor_hint=detected_vendor)
    v_key = classified["vendor"] if classified["vendor"] in agent_vendors.NAMES else agent_vendors.DEFAULT
    min_tier = int(policy["min_tier"])
    max_tier = int(policy["max_tier"])
    recommended = policy["recommended"][v_key]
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

    if classified["tier_max"] < min_tier:
        result["fit"] = "too_weak"
        result["message"] = (
            f"Совет по модели: этот чат на `{classified['display']}`, но для `/{skill_name}` "
            f"лучше `{recommended}` — {policy['reason_weak']}."
        )
        return result

    if classified["tier_min"] > max_tier:
        result["fit"] = "too_high"
        result["message"] = (
            f"Совет по модели: этот чат на `{classified['display']}`, но для `/{skill_name}` "
            f"достаточно `{recommended}` — {policy['reason_high']}."
        )
        if scoping and has_scope is None:
            result["message"] += (f" Если у тикета ещё нет Scope, его сначала пишет этот же чат, и тогда подходит "
                                  f"`{scoping['recommended'][v_key]}`.")
        return result

    return result
