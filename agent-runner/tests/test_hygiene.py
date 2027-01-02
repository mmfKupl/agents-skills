"""Guards against the package growing back into a snowball: size caps and import layering."""
from __future__ import annotations

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Raise a cap only on purpose, in the same commit as the code that needs it.
SIZE_CAPS = {
    "project_watch.py": 4463,
    "steps_review.py": 1209,
}
DEFAULT_SIZE_CAP = 1200

# A module may import only the modules of this package that are listed for it.
LAYERS = {
    "safe_files": set(),
    "installed": set(),
    "compaction": set(),
    "cli_supervisor": {"compaction"},
    "agent_models": set(),
    "vendor_claude": {"agent_models", "cli_supervisor", "closed_folders", "safe_files"},
    "vendor_gemini": {"agent_models", "cli_supervisor", "closed_folders", "compaction", "safe_files"},
    "vendor_codex": {"agent_models", "cli_supervisor", "closed_folders", "safe_files"},
    "agent_vendors": {"agent_models", "installed", "vendor_claude", "vendor_gemini", "vendor_codex"},
    "main_chat": {"agent_models", "agent_vendors"},
    "usage_limits": {"agent_models", "agent_vendors"},
    "vendor_routing": {"agent_models", "agent_vendors", "main_chat", "usage_limits"},
    "review_access": set(),
    "closed_folders": set(),
    "contract": set(),
    "findings": set(),
    "steps_common": {"agent_models", "agent_projects", "agent_vendors", "closed_folders", "project_stands", "run_dispatch", "usage_limits",
                     "vendor_routing", "workflow_context"},
    "repository_sync": {"agent_projects"},
    "linear_api": {"agent_projects"},
    "evidence": {"findings", "review_access", "scheme", "stand_place", "steps_common", "workflow_context"},
    # The flow layer, from the interpreter up to the steps of each skill.
    "scheme_chat": {"run_chat", "steps_common", "workflow_context"},
    "scheme": {"agent_models", "agent_vendors", "compaction", "installed", "run_chat", "run_dispatch", "scheme_chat", "steps_common",
               "vendor_routing", "workflow_context"},
    "replacing": {"agent_models", "agent_vendors", "scheme", "steps_common"},
    "task_context": {"replacing", "scheme", "steps_common", "workflow_context"},
    "stand_place": {"review_access", "scheme", "steps_common", "workflow_context"},
    "verification": {"findings", "linear_api", "replacing", "scheme", "steps_common"},
    "pr_preview": {"review_access", "scheme", "workflow_context"},
    "verified_checks": {"scheme", "stand_place", "steps_common", "workflow_context"},
    "steps_review": {"agent_models", "agent_vendors", "compaction", "evidence", "findings", "linear_api", "pr_preview", "replacing", "review_access", "run_chat", "run_dispatch", "scheme",
                     "stand_place", "steps_common", "task_context", "vendor_routing", "verification", "verified_checks",
                     "workflow_context"},
    "develop_work": {"compaction", "contract", "run_manifest", "scheme", "steps_common", "steps_review", "task_context",
                     "verified_checks", "workflow_context"},
    "develop_fix": {"develop_work", "evidence", "findings", "scheme", "stand_place", "steps_common", "steps_review", "vendor_routing",
                    "verification", "verified_checks", "workflow_context"},
    "develop_final": {"evidence", "develop_fix", "develop_work", "findings", "scheme", "stand_place", "steps_common",
                      "steps_review", "workflow_context"},
    "steps_develop": {"evidence", "contract", "develop_final", "develop_fix", "develop_work", "scheme", "stand_place", "steps_common", "steps_review",
                      "task_context", "workflow_context"},
    "steps_brainstorm": {"contract", "replacing", "scheme", "steps_common", "steps_review", "task_context", "workflow_context"},
}


def _modules() -> dict[str, Path]:
    return {path.stem: path for path in sorted(ROOT.glob("*.py"))}


def _package_imports(path: Path, names: set[str]) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module.split(".")[0])
    return found & names


class HygieneTest(unittest.TestCase):
    def test_modules_stay_under_their_size_cap(self) -> None:
        for name, path in _modules().items():
            lines = len(path.read_text(encoding="utf-8").splitlines())
            cap = SIZE_CAPS.get(path.name, DEFAULT_SIZE_CAP)
            self.assertLessEqual(lines, cap, f"{path.name} has {lines} lines, the cap is {cap}")

    def test_lower_layers_do_not_import_upper_ones(self) -> None:
        modules = _modules()
        for name, allowed in LAYERS.items():
            imported = _package_imports(modules[name], set(modules) - {name})
            self.assertFalse(imported - allowed, f"{name} imports {sorted(imported - allowed)}")

    def test_vendor_modules_are_reached_only_through_the_registry(self) -> None:
        modules = _modules()
        for name, path in modules.items():
            if name in ("agent_vendors", "vendor_claude", "vendor_gemini", "vendor_codex"):
                continue
            direct = _package_imports(path, {"vendor_claude", "vendor_gemini", "vendor_codex"})
            self.assertFalse(direct, f"{name} imports {sorted(direct)} directly, use agent_vendors")


if __name__ == "__main__":
    unittest.main()
