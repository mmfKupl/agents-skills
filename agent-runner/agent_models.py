"""The models the runner knows: one table that routing, ceilings, and limits read.

A new model is one row here. A new vendor is its rows here and one module named in `agent_vendors`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

EFFORTS = ("low", "medium", "high", "xhigh")


class RunnerError(ValueError):
    """What the runner tells the caller when it refuses a request or cannot read its own files."""


class LimitsError(Exception):
    """The usage limits of a vendor could not be read."""


@dataclass(frozen=True)
class Model:
    id: str
    vendor: str
    alias: str
    # 1 to 4: the rank of a job that asks for this model. A ceiling compares tiers, so one
    # ceiling covers every vendor.
    tier: int
    # The tiers this model takes over when a job routed to another vendor's model runs on
    # this vendor. Empty: the model runs only when a job or a ceiling names it.
    serves: tuple[int, ...] = ()
    # The highest tier it permits as a ceiling, when that is not its own tier.
    permits: int = 0
    efforts: tuple[str, ...] = EFFORTS
    # The effort of each tier, for a vendor where the tier sets the reasoning and one model
    # serves several tiers. Empty: the effort a job asks for holds.
    tier_efforts: tuple[tuple[int, str], ...] = ()


MODELS = (
    Model("claude-haiku-5-5", "claude", "haiku", 1, serves=(1,)),
    Model("claude-sonnet-5-6", "claude", "sonnet", 2, serves=(2,)),
    Model("claude-opus-5-6", "claude", "opus", 3, serves=(3,)),
    Model("claude-fable-5-2", "claude", "fable", 4, serves=(4,)),
    # Earlier models keep their tier so that older runs and chats still resolve.
    Model("claude-sonnet-5-5", "claude", "", 2),
    Model("claude-opus-5-5", "claude", "", 3),
    Model("claude-fable-5-1", "claude", "", 4),
    # Helium replaces Hydrogen at the same price with stronger quality (Google/Antigravity
    # 2026-12-18 and our probe), serving both lower tiers and permitting Sonnet as a ceiling.
    Model("gemini-helium", "gemini", "helium", 1, serves=(1, 2), permits=2),
    # Hydrogen stays known for existing chats and ceilings (permits up to T2), but serves no tier.
    Model("gemini-4-hydrogen", "gemini", "hydrogen", 1, permits=2),
    # Neon serves T3 at every effort, including xhigh.
    Model("gemini-4-neon", "gemini", "neon", 3, serves=(3,)),
    # Carbon is Antigravity's T4 model (no xhigh); it burns quota several times faster,
    # so like Fable it runs only where T4 is asked for.
    Model("gemini-4-carbon", "gemini", "carbon", 4, serves=(4,), efforts=EFFORTS[:3]),
    # On Codex the tier sets the reasoning. Astra serves T2 to T4 and counts as T3 where a
    # job names it with no tier.
    Model("gpt-6.1-terra", "codex", "terra", 1, serves=(1,), tier_efforts=((1, "low"),)),
    Model("gpt-6.3-astra", "codex", "astra", 3, serves=(2, 3, 4),
          tier_efforts=((2, "medium"), (3, "high"), (4, "xhigh"))),
)
BY_ID = {model.id: model for model in MODELS}
TIER_MODELS = {"t1": "claude-haiku-5-5", "t2": "claude-sonnet-5-6", "t3": "claude-opus-5-6", "t4": "claude-fable-5-2"}
# Antigravity names its orchestrator models this way in a transcript; match the longer prefix first.
RAW_PREFIXES = {
    "gemini-pro-orchestrator-neon": "gemini-4-neon",
    "gemini-pro-orchestrator": "gemini-4-carbon",
}
MODEL_POLICY_MODES = {"adaptive", "explicit_ceiling", "main_ceiling"}
ADAPTIVE = {"mode": "adaptive", "maximum_model": None}

_ALIASES = {model.alias: model.id for model in MODELS if model.alias}
# Antigravity writes some models with a `-tiered` part before the effort.
_EFFORT_SUFFIX = re.compile(r"(?:-tiered)?-(?:low|medium|high|xhigh)$")


def model_id(value: str | None) -> str | None:
    """The full id of a model named by a tier, an alias, or an id with an effort suffix.
    An unknown name comes back normalized, for the caller to refuse."""
    if value is None:
        return None
    name = str(value).strip().lower()
    name = TIER_MODELS.get(name, name)
    stripped = _EFFORT_SUFFIX.sub("", name)
    if stripped in BY_ID:
        return stripped
    for prefix, known in RAW_PREFIXES.items():
        if name.startswith(prefix):
            return known
    return _ALIASES.get(stripped, _ALIASES.get(name, name))


def known(model: str | None) -> bool:
    return model in BY_ID


def get(model: str) -> Model:
    try:
        return BY_ID[model]
    except KeyError:
        raise RunnerError(f"unsupported model: {model!r}; supported: {', '.join(BY_ID)}") from None


def vendor_of(model: str) -> str:
    return get(model).vendor


def vendor_models(vendor: str) -> list[Model]:
    return [model for model in MODELS if model.vendor == vendor]


def cheapest(vendor: str) -> str:
    """The model of `vendor` for a step that needs no thought, such as passing a message on."""
    return min(vendor_models(vendor), key=lambda model: model.tier).id


def peer(model: str, vendor: str) -> str:
    """The model of `vendor` that does the work of `model`. A model the vendor already has
    stays as named, and so does a name no row has."""
    if model not in BY_ID or BY_ID[model].vendor == vendor:
        return model
    tier = BY_ID[model].tier
    return next((own.id for own in vendor_models(vendor) if tier in own.serves), model)


def effort_for(model: str, effort: str) -> str:
    """The effort `model` supports: `effort` when allowed, otherwise its highest."""
    efforts = get(model).efforts
    return effort if effort in efforts else efforts[-1]


def tier_effort(model: str, tier: int, effort: str) -> str:
    """The effort of `model` for a job of `tier` that asks for `effort`: the tier's own where
    the model has one for it, otherwise the effort asked for, as far as the model supports it."""
    return dict(get(model).tier_efforts).get(tier) or effort_for(model, effort)


def peer_route(model: str, effort: str, vendor: str) -> tuple[str, str]:
    """The model and effort of `vendor` for a job routed to `model` and `effort`. A model the
    vendor already has keeps the effort it was named with."""
    own = peer(model, vendor)
    if own == model or own not in BY_ID:
        return own, effort
    return own, tier_effort(own, BY_ID[model].tier, effort)


def cap_effort(model: str, effort: str, policy: dict) -> str:
    """The effort a job runs `model` at under the ceiling of `policy`: where one model serves
    several tiers, the ceiling holds the effort down as it holds the model down elsewhere."""
    allowed = effort_for(model, effort)
    tiers = get(model).tier_efforts
    if policy["mode"] == "adaptive" or not tiers:
        return allowed
    ceiling = get(policy["maximum_model"])
    under = [own for tier, own in tiers if tier <= (ceiling.permits or ceiling.tier)]
    return min(allowed, under[-1], key=EFFORTS.index) if under else allowed


def slug(model: str, effort: str) -> str:
    """The name Antigravity takes on its command line: the model with the effort it supports."""
    return f"{model}-{effort_for(model, effort)}"


def validate_policy(policy: dict, location: str = "model policy") -> dict:
    mode = policy.get("mode")
    maximum = policy.get("maximum_model")
    if mode not in MODEL_POLICY_MODES:
        raise RunnerError(f"unsupported {location}.mode: {mode!r}")
    if mode == "adaptive":
        if maximum is not None:
            raise RunnerError(f"{location}.maximum_model must be null in adaptive mode")
    elif maximum not in BY_ID:
        raise RunnerError(f"{location}.maximum_model must be one of {', '.join(BY_ID)} in {mode} mode")
    return policy


def ceiling_policy(ceiling: str | None) -> dict:
    if not ceiling:
        return dict(ADAPTIVE)
    return validate_policy({"mode": "explicit_ceiling", "maximum_model": model_id(ceiling)})


def cap(requested: str, policy: dict) -> tuple[str, str | None]:
    """Apply the ceiling of `policy` to a job's model: `(model, what limited it)`.
    A capped job keeps its vendor and takes that vendor's strongest model under the ceiling."""
    model = get(requested)
    if policy["mode"] == "adaptive":
        return requested, None
    ceiling = get(policy["maximum_model"])
    ceiling_tier = ceiling.permits or ceiling.tier
    # A model whose tier is its effort stays under any ceiling it serves; `cap_effort` lowers the effort.
    if model.tier <= ceiling_tier or any(tier <= ceiling_tier for tier, _ in model.tier_efforts):
        return requested, None
    allowed = [
        own for own in vendor_models(model.vendor)
        if own.tier <= ceiling_tier and (own.serves or own.id == ceiling.id)
    ]
    return max(allowed, key=lambda own: own.tier).id, policy["mode"]


def tier_label(model: str, effort: str = "", *, role: str | None = None) -> str | None:
    """The tier a person sees in tables and reports. Display only: ceilings use `Model.tier`."""
    if model in ("gemini-helium", "gemini-4-hydrogen"):
        return "T1" if role == "project-check" else "T2"
    if model not in BY_ID:
        return None
    by_effort = {own: tier for tier, own in BY_ID[model].tier_efforts}
    return f"T{by_effort.get(effort, BY_ID[model].tier)}"


def format_tier(model: str, effort: str = "", *, role: str | None = None) -> str:
    """`<tier> <effort> (<model>)`, the way tables and reports name a model."""
    tier = tier_label(model, effort, role=role)
    if not tier:
        return f"{model} {effort}".strip()
    return f"{tier} {effort} ({model})" if effort else f"{tier} ({model})"
