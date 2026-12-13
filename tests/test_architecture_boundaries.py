"""静态验证 ACP 核心模块的分层依赖边界、无环约束与独立入口。"""

import ast
import subprocess
import sys
import unittest
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG_ROOT = ROOT / "agy_provider"

PURE_LEAF_MODULES = (
    "tool_schema",
    "tool_snapshot",
    "session_policy",
    "messages",
    "schema_formats",
    "schema_regex",
    "errors",
    "notices",
    "telemetry",
    "config",
    "builtin_tools",
    "context_usage",
)

CORE_RUNTIME_MODULES = (
    "tools",
    "transport",
    "tool_turn",
    "turn_runner",
    "sessions",
)

HOST_ADAPTER_MODULES = frozenset({
    "provider",
    "host_turn",
    "host_registry",
    "host_compat",
    "onboarding",
    "monitoring",
    "main",
})

NO_PROVIDER_IMPORT_MODULES = (
    "host_compat",
    "monitoring",
    "onboarding",
    "session_admin",
    "routing",
)


def _is_type_checking_guard(node: ast.AST) -> bool:
    """识别 `if TYPE_CHECKING:` 或 `if typing.TYPE_CHECKING:` 守卫条件。"""
    if not isinstance(node, ast.If):
        return False
    test = node.test
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    if isinstance(test, ast.Attribute):
        return test.attr == "TYPE_CHECKING"
    return False


def _iter_imports(path: Path):
    """遍历模块中全部 import/import-from 节点，并标注是否处于函数或 TYPE_CHECKING 内。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

    def visit(node: ast.AST, deferred: bool):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            yield node, deferred
        next_deferred = (
            deferred
            or isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            or _is_type_checking_guard(node)
        )
        for child in ast.iter_child_nodes(node):
            yield from visit(child, next_deferred)

    yield from visit(tree, False)


def _resolved_internal_targets(src_mod: str, node: ast.AST) -> set[str]:
    """解析单个导入语句指向的 agy_provider 子模块名集合或 main。"""
    targets: set[str] = set()
    if isinstance(node, ast.Import):
        for alias in node.names:
            if alias.name == "main":
                targets.add("main")
            elif alias.name == "agy_provider":
                targets.add("__init__")
            elif alias.name.startswith("agy_provider."):
                targets.add(alias.name.split(".", 2)[1])
    elif isinstance(node, ast.ImportFrom):
        module = node.module or ""
        if node.level > 0:
            if module:
                targets.add(module.split(".", 1)[0])
            else:
                for alias in node.names:
                    targets.add(alias.name)
        elif module == "main":
            targets.add("main")
        elif module == "agy_provider":
            for alias in node.names:
                targets.add(alias.name)
        elif module.startswith("agy_provider."):
            targets.add(module.split(".", 2)[1])
    targets.discard(src_mod)
    return targets


class ArchitectureBoundaryTests(unittest.TestCase):
    def test_pure_leaf_modules_have_no_host_or_runtime_dependencies(self):
        forbidden_internal = set(CORE_RUNTIME_MODULES) | HOST_ADAPTER_MODULES
        for mod in PURE_LEAF_MODULES:
            path = PKG_ROOT / f"{mod}.py"
            with self.subTest(module=mod):
                for node, _ in _iter_imports(path):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            top = alias.name.split(".")[0]
                            self.assertNotIn(top, {"astrbot", "logging"})
                    elif isinstance(node, ast.ImportFrom) and node.level == 0:
                        top = (node.module or "").split(".")[0]
                        self.assertNotIn(top, {"astrbot", "logging"})
                    targets = _resolved_internal_targets(mod, node)
                    self.assertFalse(
                        forbidden_internal.intersection(targets),
                        f"{mod}.py 不得依赖运行时或宿主层：{sorted(forbidden_internal.intersection(targets))}",
                    )

    def test_onboarding_has_no_direct_core_runtime_import(self):
        for node, _ in _iter_imports(PKG_ROOT / "onboarding.py"):
            self.assertFalse(_resolved_internal_targets("onboarding", node).intersection(CORE_RUNTIME_MODULES))

    def test_core_runtime_does_not_depend_on_host_or_webui_layers(self):
        for mod in CORE_RUNTIME_MODULES:
            path = PKG_ROOT / f"{mod}.py"
            with self.subTest(module=mod):
                for node, _ in _iter_imports(path):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            top = alias.name.split(".")[0]
                            self.assertNotIn(top, {"astrbot", "logging"})
                    elif isinstance(node, ast.ImportFrom) and node.level == 0:
                        top = (node.module or "").split(".")[0]
                        self.assertNotEqual(top, "logging")
                        if top == "astrbot":
                            self.assertEqual(node.module, "astrbot.api")
                            self.assertEqual([a.name for a in node.names], ["logger"])
                    targets = _resolved_internal_targets(mod, node)
                    self.assertFalse(
                        HOST_ADAPTER_MODULES.intersection(targets),
                        f"{mod}.py 不得反向依赖宿主适配或 WebUI：{sorted(HOST_ADAPTER_MODULES.intersection(targets))}",
                    )

    def test_internal_top_level_dependency_graph_is_acyclic_and_no_provider_lazy_imports(self):
        graph: dict[str, set[str]] = defaultdict(set)
        all_modules = {p.stem for p in PKG_ROOT.glob("*.py")}
        for path in sorted(PKG_ROOT.glob("*.py")):
            mod = path.stem
            for node, in_func in _iter_imports(path):
                targets = _resolved_internal_targets(mod, node)
                if not in_func:
                    graph[mod].update(t for t in targets if t in all_modules)
                if mod in NO_PROVIDER_IMPORT_MODULES:
                    self.assertNotIn(
                        "provider",
                        targets,
                        f"{mod}.py 不得再直接或懒导入 provider.py（应统一经由 host_registry.py）",
                    )

        # 基于三色 DFS 检查顶层静态导入图无环。
        state: dict[str, int] = {}

        def dfs(node_name: str, stack: list[str]) -> None:
            state[node_name] = 1
            stack.append(node_name)
            for nxt in sorted(graph.get(node_name, ())):
                nxt_state = state.get(nxt, 0)
                if nxt_state == 1:
                    cycle = " -> ".join([*stack[stack.index(nxt) :], nxt])
                    self.fail(f"检测到模块顶层循环依赖：{cycle}")
                if nxt_state == 0:
                    dfs(nxt, stack)
            stack.pop()
            state[node_name] = 2

        for mod in sorted(all_modules):
            if state.get(mod, 0) == 0:
                dfs(mod, [])

    def test_transport_does_not_bypass_broker_permission_boundary(self):
        forbidden_names = {"read_args_digest", "read_target", "CALL_MCP_TOOL_NAME"}
        tree = ast.parse((PKG_ROOT / "transport.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                imported = {alias.name for alias in node.names}
                self.assertFalse(
                    forbidden_names.intersection(imported),
                    f"transport.py 不得越界导入：{sorted(forbidden_names.intersection(imported))}",
                )

    def test_standalone_entrypoints_import_without_astrbot_host(self):
        for args in (
            [sys.executable, "-S", "-m", "agy_provider.probe", "--help"],
            [sys.executable, "-S", "-c", "import agy_provider.mcp_bridge"],
            [sys.executable, "-S", "-c", "import agy_provider.errors, agy_provider.notices, agy_provider.telemetry"],
        ):
            with self.subTest(cmd=args):
                proc = subprocess.run(
                    args,
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
