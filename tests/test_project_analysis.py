"""Tests for lightweight project analysis and local dependency mapping."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis_v2.project_analysis import analyze_project, select_affected_files


class ProjectAnalysisTests(unittest.TestCase):
    def test_reports_python_symbols_and_syntax_errors(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "sample.py").write_text("class Example:\n    def run(self):\n        pass\n", encoding="utf-8")
            (root / "broken.py").write_text("def broken(:\n", encoding="utf-8")
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()
            self.assertIn("sample.py", report)
            self.assertIn("Example", report)
            self.assertIn("语法错误", report)
            self.assertIn("不代表运行测试", report)

    def test_reports_cross_file_symbol_references_and_class_inheritance(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "samplepkg"
            package.mkdir()
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "base.py").write_text(
                "class Base:\n    def run(self):\n        return 1\n",
                encoding="utf-8",
            )
            (package / "feature.py").write_text(
                "from samplepkg.base import Base\n"
                "class Feature(Base):\n"
                "    def execute(self):\n"
                "        return Base().run()\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()

            self.assertIn("Feature -> Base", report)
            self.assertIn("samplepkg/feature.py:", report)
            self.assertIn("名称引用 Base", report)
            self.assertIn("跨文件符号引用候选", report)
            self.assertIn("需读取源码确认", report)

    def test_resolves_import_aliases_and_avoids_unbound_same_name_matches(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "samplepkg"
            package.mkdir()
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "base.py").write_text(
                "class Base:\n    pass\ndef build():\n    return Base()\n",
                encoding="utf-8",
            )
            (package / "consumer.py").write_text(
                "from .base import Base as Parent\n"
                "from .base import build as make_base\n"
                "import samplepkg.base as base_mod\n"
                "import samplepkg.base\n"
                "class Child(Parent):\n    pass\n"
                "def make():\n    return base_mod.build()\n"
                "def make_direct():\n    return make_base()\n"
                "def make_package():\n    return samplepkg.base.build()\n",
                encoding="utf-8",
            )
            (package / "unrelated.py").write_text(
                "class Base:\n    pass\n"
                "def unrelated():\n    return Base()\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()

            self.assertIn("consumer.py:", report)
            self.assertIn("名称引用 Parent", report)
            self.assertIn("属性引用 build", report)
            self.assertIn("调用候选 build", report)
            self.assertNotIn("unrelated.py:2 名称引用 Base", report)

    def test_symbol_resolution_respects_function_scopes_and_shadowing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "samplepkg"
            package.mkdir()
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "base.py").write_text("def build():\n    return 1\n", encoding="utf-8")
            (package / "consumer.py").write_text(
                "from .base import build\n"
                "def imported_call():\n    return build()\n"
                "def parameter_shadow(build):\n    return build()\n"
                "def local_shadow():\n    build = lambda: 2\n    return build()\n"
                "def local_import():\n    from .base import build\n    return build()\n"
                "def unaffected():\n    return build()\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()

            self.assertIn("consumer.py:3 调用候选 build", report)
            self.assertIn("consumer.py:13 调用候选 build", report)
            self.assertNotIn("consumer.py:5 调用候选 build", report)
            self.assertNotIn("consumer.py:8 调用候选 build", report)
            self.assertIn("consumer.py:11 调用候选 build", report)

    def test_symbol_resolution_handles_nested_closures_and_class_scopes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "samplepkg"
            package.mkdir()
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "base.py").write_text("def build():\n    return 1\n", encoding="utf-8")
            (package / "consumer.py").write_text(
                "from .base import build\n"
                "def outer_shadow():\n"
                "    build = lambda: 2\n"
                "    def inner():\n"
                "        return build()\n"
                "    return inner()\n"
                "def outer_import():\n"
                "    def inner_import():\n"
                "        from .base import build\n"
                "        return build()\n"
                "    return inner_import()\n"
                "class Example:\n"
                "    build = lambda: 3\n"
                "    class_call = build()\n"
                "    def method(self):\n"
                "        return build()\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()

            self.assertIn("consumer.py:16 调用候选 build", report)
            self.assertNotIn("consumer.py:5 调用候选 build", report)
            self.assertNotIn("consumer.py:11 调用候选 build", report)
            self.assertNotIn("consumer.py:14 调用候选 build", report)

    def test_symbol_resolution_handles_global_nonlocal_and_comprehension_scopes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "samplepkg"
            package.mkdir()
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "base.py").write_text("def build():\n    return 1\n", encoding="utf-8")
            (package / "consumer.py").write_text(
                "from .base import build\n"
                "def global_call():\n"
                "    global build\n"
                "    return build()\n"
                "def comprehension_shadow():\n"
                "    return [build() for build in (lambda: 2,)]\n"
                "def outer_nonlocal():\n"
                "    build = lambda: 3\n"
                "    def inner():\n"
                "        nonlocal build\n"
                "        build = lambda: 4\n"
                "        return build()\n"
                "    return inner()\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()

            self.assertIn("consumer.py:4 调用候选 build", report)
            self.assertNotIn("consumer.py:6 调用候选 build", report)
            self.assertNotIn("consumer.py:12 调用候选 build", report)

    def test_resolves_local_relative_absolute_and_reverse_import_dependencies(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "src" / "samplepkg"
            package.mkdir(parents=True)
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "app.py").write_text(
                "from . import core\nfrom samplepkg import helpers\n", encoding="utf-8"
            )
            (package / "core.py").write_text("VALUE = 1\n", encoding="utf-8")
            (package / "helpers.py").write_text("VALUE = 2\n", encoding="utf-8")
            (root / "consumer.py").write_text("import samplepkg.app\n", encoding="utf-8")
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()

            self.assertIn("src/samplepkg/app.py -> src/samplepkg/core.py, src/samplepkg/helpers.py", report)
            self.assertIn("src/samplepkg/app.py <- consumer.py", report)
            self.assertIn("反向依赖", report)
            self.assertIn("静态 import 语句", report)

    def test_scope_analysis_covers_every_parsed_module(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "samplepkg"
            package.mkdir()
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "base.py").write_text("def build():\n    return 1\n", encoding="utf-8")
            (package / "a_consumer.py").write_text(
                "from .base import build\n"
                "def shadowed(build):\n    return build()\n"
                "def imported():\n    return build()\n",
                encoding="utf-8",
            )
            (package / "z_other.py").write_text("VALUE = 1\n", encoding="utf-8")
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()

            self.assertIn("a_consumer.py:5 调用候选 build", report)
            self.assertNotIn("a_consumer.py:2 调用候选 build", report)


    def test_module_scope_imports_inside_control_blocks_are_bound(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "samplepkg"
            package.mkdir()
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "base.py").write_text(
                "def build():\n    return 1\ndef create():\n    return 2\n",
                encoding="utf-8",
            )
            (package / "consumer.py").write_text(
                "if True:\n"
                "    from .base import build\n"
                "try:\n"
                "    from .base import create\n"
                "except ImportError:\n"
                "    create = None\n"
                "def use():\n"
                "    build()\n"
                "    create()\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()

            self.assertIn("consumer.py:8 调用候选 build", report)
            self.assertIn("consumer.py:9 调用候选 create", report)


    def test_local_imports_are_resolved_per_function_without_cross_scope_leakage(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "samplepkg"
            package.mkdir()
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "first.py").write_text("def build():\n    return 1\n", encoding="utf-8")
            (package / "second.py").write_text("def build():\n    return 2\n", encoding="utf-8")
            (package / "consumer.py").write_text(
                "def use_first():\n"
                "    from .first import build\n"
                "    return build()\n"
                "def use_second():\n"
                "    from .second import build as make\n"
                "    return make()\n"
                "def no_import():\n"
                "    return build()\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()

            self.assertIn("consumer.py:3 调用候选 build", report)
            self.assertIn("consumer.py:6 调用候选 build", report)
            self.assertNotIn("consumer.py:9 调用候选 build", report)
            self.assertIn("名称引用 make", report)

    def test_nested_function_can_see_outer_function_local_import(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "samplepkg"
            package.mkdir()
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "base.py").write_text("def build():\n    return 1\n", encoding="utf-8")
            (package / "consumer.py").write_text(
                "def outer():\n"
                "    from .base import build\n"
                "    def inner():\n"
                "        return build()\n"
                "    return inner()\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()

            self.assertIn("consumer.py:4 调用候选 build", report)


    def test_exception_handler_names_shadow_imported_symbols(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "samplepkg"
            package.mkdir()
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "base.py").write_text("def build():\n    return 1\n", encoding="utf-8")
            (package / "consumer.py").write_text(
                "from .base import build\n"
                "def handle():\n"
                "    try:\n"
                "        raise RuntimeError()\n"
                "    except RuntimeError as build:\n"
                "        return build()\n"
                "def unaffected():\n"
                "    return build()\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()

            self.assertNotIn("consumer.py:6 调用候选 build", report)
            self.assertIn("consumer.py:8 调用候选 build", report)

    def test_match_pattern_captures_shadow_imported_symbols(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "samplepkg"
            package.mkdir()
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "base.py").write_text("def build():\n    return 1\n", encoding="utf-8")
            (package / "consumer.py").write_text(
                "from .base import build\n"
                "def choose(value):\n"
                "    match value:\n"
                "        case {'build': build}:\n"
                "            return build()\n"
                "    return build()\n"
                "def unaffected():\n"
                "    return build()\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()

            self.assertNotIn("consumer.py:5 调用候选 build", report)
            self.assertNotIn("consumer.py:6 调用候选 build", report)
            self.assertIn("consumer.py:8 调用候选 build", report)

    def test_walrus_in_comprehension_binds_containing_function_scope(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "samplepkg"
            package.mkdir()
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "base.py").write_text("def build():\n    return 1\n", encoding="utf-8")
            (package / "consumer.py").write_text(
                "from .base import build\n"
                "def shadow(values):\n"
                "    [(build := value) for value in values]\n"
                "    return build()\n"
                "def unaffected():\n"
                "    return build()\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()

            self.assertNotIn("consumer.py:4 调用候选 build", report)
            self.assertIn("consumer.py:6 调用候选 build", report)


    def test_global_declaration_bypasses_enclosing_function_binding(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "samplepkg"
            package.mkdir()
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "base.py").write_text("def build():\n    return 1\n", encoding="utf-8")
            (package / "consumer.py").write_text(
                "from .base import build\n"
                "def outer():\n"
                "    build = None\n"
                "    def inner():\n"
                "        global build\n"
                "        return build()\n"
                "    return inner()\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()

            self.assertIn("consumer.py:6 调用候选 build", report)

    def test_nonlocal_declaration_uses_outer_function_binding(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "samplepkg"
            package.mkdir()
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "base.py").write_text("def build():\n    return 1\n", encoding="utf-8")
            (package / "consumer.py").write_text(
                "from .base import build\n"
                "def outer():\n"
                "    build = None\n"
                "    def inner():\n"
                "        nonlocal build\n"
                "        return build()\n"
                "    return inner()\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()

            self.assertNotIn("consumer.py:6 调用候选 build", report)

    def test_nonlocal_can_resolve_outer_function_local_import(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "samplepkg"
            package.mkdir()
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "base.py").write_text("def build():\n    return 1\n", encoding="utf-8")
            (package / "consumer.py").write_text(
                "def outer():\n"
                "    from .base import build\n"
                "    def inner():\n"
                "        nonlocal build\n"
                "        return build()\n"
                "    return inner()\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()

            self.assertIn("consumer.py:5 调用候选 build", report)


    def test_method_default_uses_class_scope_not_method_local_scope(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "samplepkg"
            package.mkdir()
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "base.py").write_text("def build():\n    return 1\n", encoding="utf-8")
            (package / "consumer.py").write_text(
                "from .base import build\n"
                "class Example:\n"
                "    def method(build, value=build()):\n"
                "        return value\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()

            self.assertIn("consumer.py:3 调用候选 build", report)

    def test_method_body_does_not_capture_class_namespace(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "samplepkg"
            package.mkdir()
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "base.py").write_text("def build():\n    return 1\n", encoding="utf-8")
            (package / "consumer.py").write_text(
                "from .base import build\n"
                "class Example:\n"
                "    build = None\n"
                "    def method(self):\n"
                "        return build()\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()

            self.assertIn("consumer.py:5 调用候选 build", report)


    def test_affected_file_selection_requires_symbol_or_inheritance_evidence(self) -> None:
        selected = select_affected_files(
            ["pkg/api.py"],
            {"pkg/api.py": ["pkg/client.py:12 调用候选 Client"]},
            {"pkg/api.py": ["pkg/adapter.py:7 基类引用 Adapter"]},
            {"pkg/api.py": ["pkg/import_only.py"]},
        )
        by_path = {item["path"]: item for item in selected}
        self.assertEqual(set(by_path), {"pkg/client.py", "pkg/adapter.py", "pkg/import_only.py"})
        self.assertTrue(by_path["pkg/client.py"]["included"])
        self.assertEqual(by_path["pkg/client.py"]["decision"], "candidate")
        self.assertTrue(by_path["pkg/adapter.py"]["included"])
        self.assertEqual(by_path["pkg/import_only.py"]["decision"], "review_only_import_dependency")
        self.assertFalse(by_path["pkg/import_only.py"]["included"])
        self.assertTrue(all(evidence["heuristic"] for item in selected for evidence in item["evidence"]))

    def test_affected_file_selection_is_deterministic_and_deduplicates_evidence(self) -> None:
        inputs = (
            ["pkg/api.py", "pkg/api.py"],
            {"pkg/api.py": ["pkg/client.py:12 call", "pkg/client.py:12 call"]},
            {},
            {"pkg/api.py": ["pkg/client.py"]},
        )
        first = select_affected_files(*inputs)
        second = select_affected_files(*inputs)
        self.assertEqual(first, second)
        self.assertEqual(len(first), 1)
        self.assertTrue(first[0]["included"])
        self.assertEqual(len(first[0]["evidence"]), 2)


    def test_targeted_impact_report_distinguishes_inheritance_and_import_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "samplepkg"
            package.mkdir()
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "api.py").write_text(
                "class Base:\n    pass\ndef build():\n    return 1\n",
                encoding="utf-8",
            )
            (package / "child.py").write_text(
                "from .api import Base\nclass Child(Base):\n    pass\n",
                encoding="utf-8",
            )
            (package / "consumer.py").write_text(
                "from .api import build\ndef use():\n    return build()\n",
                encoding="utf-8",
            )
            (package / "import_only.py").write_text("from . import api\n", encoding="utf-8")
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project(["samplepkg/api.py"])
            self.assertIn("direct_symbol_reference", report)
            self.assertIn("inheritance", report)
            self.assertIn("review_only_import_dependency", report)
            self.assertIn("import-only 不自动纳入修改", report)



    def test_same_line_class_body_reference_is_not_misclassified_as_inheritance(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "samplepkg"
            package.mkdir()
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "api.py").write_text("class Base:\n    pass\n", encoding="utf-8")
            (package / "child.py").write_text(
                "from .api import Base\n"
                "class Child(Base): instance = Base()\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project(["samplepkg/api.py"])

            impact_section = report.split("本次目标文件的跨文件影响范围", 1)[1]
            child_impact = next(
                line for line in impact_section.splitlines()
                if line.startswith("- samplepkg/child.py: candidate")
            )
            self.assertIn("inheritance", child_impact)
            self.assertIn("direct_symbol_reference", child_impact)


    def test_workspace_scan_skips_file_symlinks_outside_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as outside:
            root = Path(directory)
            external = Path(outside) / "secret.py"
            external.write_text("def external_symbol():\n    pass\n", encoding="utf-8")
            link = root / "linked.py"
            try:
                link.symlink_to(external)
            except (OSError, NotImplementedError):
                self.skipTest("file symlinks are unavailable on this platform")
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()
            self.assertIn("linked.py: 符号链接或工作区外路径，跳过", report)
            self.assertNotIn("external_symbol", report)


    def test_targeted_impact_report_marks_unknown_paths_without_scanning_them(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "api.py").write_text("def build():\n    return 1\n", encoding="utf-8")
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project(["api.py", "missing.py"])
            self.assertIn("目标文件：api.py", report)
            self.assertIn("未解析的目标文件：missing.py", report)


    def test_target_paths_reject_absolute_and_parent_traversal_forms(self) -> None:
        invalid_paths = (
            "../outside.py",
            "pkg/../outside.py",
            "pkg\\..\\outside.py",
            "C:\\outside.py",
            "C:/outside.py",
            "\\\\server\\share\\outside.py",
            "/outside.py",
            "pkg\\..\\..\\outside.py",
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "api.py").write_text("def build():\n    return 1\n", encoding="utf-8")
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                for candidate in invalid_paths:
                    with self.subTest(candidate=candidate):
                        with self.assertRaisesRegex(ValueError, "绝对路径或越界路径"):
                            analyze_project([candidate])

    def test_target_paths_normalize_mixed_separators(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "pkg"
            package.mkdir()
            (package / "api.py").write_text("def build():\n    return 1\n", encoding="utf-8")
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project(["pkg\\api.py", "pkg/api.py"])
            self.assertIn("目标文件：pkg/api.py", report)
            self.assertEqual(report.count("目标文件：pkg/api.py"), 1)


    def test_dynamic_imports_are_reported_as_unresolved_runtime_loading(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "loader.py").write_text(
                "import importlib\n"
                "def load(name):\n"
                "    return importlib.import_module(name)\n"
                "def legacy(name):\n"
                "    return __import__(name)\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()
            self.assertIn("动态加载提示", report)
            self.assertIn("importlib.import_module", report)
            self.assertIn("__import__", report)
            self.assertIn("无法静态确认目标", report)


    def test_dynamic_import_aliases_are_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "loader.py").write_text(
                "import importlib as loader\n"
                "from importlib import import_module as load\n"
                "def first(name):\n"
                "    return loader.import_module(name)\n"
                "def second(name):\n"
                "    return load(name)\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()
            self.assertIn("loader.import_module(name)", report)
            self.assertIn("load(name)", report)
            self.assertEqual(report.count("无法静态确认目标"), 2)


    def test_dynamic_import_aliases_ignore_local_shadowing_and_reassignment(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "loader.py").write_text(
                "import importlib as loader\n"
                "from importlib import import_module as load\n"
                "def valid(name):\n"
                "    return loader.import_module(name)\n"
                "def parameter_shadow(load, name):\n"
                "    return load(name)\n"
                "def reassigned(name):\n"
                "    load = lambda value: value\n"
                "    return load(name)\n"
                "def module_shadow(name):\n"
                "    loader = object()\n"
                "    return loader.import_module(name)\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()
            self.assertIn("loader.import_module(name)", report)
            self.assertNotIn("load(name)", report)
            self.assertEqual(report.count("无法静态确认目标"), 1)


    def test_multi_target_reverse_import_evidence_preserves_each_target(self) -> None:
        selected = select_affected_files(
            ["pkg/api.py", "pkg/models.py"],
            {},
            {},
            {
                "pkg/api.py": ["pkg/shared.py"],
                "pkg/models.py": ["pkg/shared.py"],
            },
        )
        self.assertEqual(len(selected), 1)
        shared = selected[0]
        self.assertEqual(shared["path"], "pkg/shared.py")
        self.assertFalse(shared["included"])
        self.assertEqual(
            [item["target_path"] for item in shared["evidence"]],
            ["pkg/api.py", "pkg/models.py"],
        )
        self.assertEqual(
            {item["kind"] for item in shared["evidence"]},
            {"reverse_import"},
        )


    def test_dynamic_import_global_declaration_skips_enclosing_function_binding(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "loader.py").write_text(
                "from importlib import import_module as load\n"
                "def outer():\n"
                "    load = lambda name: name\n"
                "    def inner(name):\n"
                "        global load\n"
                "        return load(name)\n"
                "    return inner('target')\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()
            self.assertIn("load(name)", report)
            self.assertEqual(report.count("无法静态确认目标"), 1)


    def test_dynamic_import_global_builtin_ignores_enclosing_local_shadow(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "loader.py").write_text(
                "def outer():\n"
                "    __import__ = lambda name: name\n"
                "    def inner(name):\n"
                "        global __import__\n"
                "        return __import__(name)\n"
                "    return inner('target')\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()
            self.assertIn("__import__(name)", report)
            self.assertEqual(report.count("无法静态确认目标"), 1)


    def test_dynamic_import_nonlocal_declaration_uses_enclosing_function_binding(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "loader.py").write_text(
                "def outer():\n"
                "    from importlib import import_module as load\n"
                "    def inner(name):\n"
                "        nonlocal load\n"
                "        return load(name)\n"
                "    return inner('target')\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()
            self.assertIn("load(name)", report)
            self.assertEqual(report.count("无法静态确认目标"), 1)


    def test_dynamic_import_nonlocal_skips_nested_class_scope(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "loader.py").write_text(
                "def outer():\n"
                "    from importlib import import_module as load\n"
                "    class Container:\n"
                "        def inner(self, name):\n"
                "            nonlocal load\n"
                "            return load(name)\n"
                "    return Container\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()
            self.assertIn("load(name)", report)
            self.assertEqual(report.count("无法静态确认目标"), 1)


    def test_dynamic_import_nonlocal_skips_multiple_nested_class_scopes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "loader.py").write_text(
                "def outer():\n"
                "    from importlib import import_module as load\n"
                "    class Outer:\n"
                "        class Inner:\n"
                "            def method(self, name):\n"
                "                nonlocal load\n"
                "                return load(name)\n"
                "    return Outer\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()
            self.assertIn("load(name)", report)
            self.assertEqual(report.count("无法静态确认目标"), 1)

    def test_dynamic_import_class_namespace_is_not_visible_in_method(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "loader.py").write_text(
                "class Container:\n"
                "    from importlib import import_module as load\n"
                "    def method(self, name):\n"
                "        return load(name)\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()
            self.assertNotIn("load(name)", report)
            self.assertEqual(report.count("无法静态确认目标"), 0)


    def test_class_import_does_not_hide_outer_function_import_in_method(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "loader.py").write_text(
                "def outer():\n"
                "    from importlib import import_module as load\n"
                "    class Container:\n"
                "        from custom_module import load\n"
                "        def method(self, name):\n"
                "            return load(name)\n"
                "    return Container\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()
            self.assertIn("load(name)", report)
            self.assertEqual(report.count("无法静态确认目标"), 1)


    def test_class_attribute_does_not_shadow_builtin_in_method(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "loader.py").write_text(
                "class Container:\n"
                "    __import__ = lambda name: name\n"
                "    def method(self, name):\n"
                "        return __import__(name)\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()
            self.assertIn("__import__(name)", report)
            self.assertEqual(report.count("无法静态确认目标"), 1)


    def test_dynamic_import_nonlocal_reassignment_shadows_outer_alias(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "loader.py").write_text(
                "def outer():\n"
                "    from importlib import import_module as load\n"
                "    def inner(name):\n"
                "        nonlocal load\n"
                "        load = custom_loader\n"
                "        return load(name)\n"
                "    return inner\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()
            self.assertNotIn("load(name)", report)
            self.assertEqual(report.count("无法静态确认目标"), 0)

    def test_dynamic_import_global_reassignment_shadows_builtin(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "loader.py").write_text(
                "def outer(name):\n"
                "    global __import__\n"
                "    __import__ = custom_loader\n"
                "    return __import__(name)\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()
            self.assertNotIn("__import__(name)", report)
            self.assertEqual(report.count("无法静态确认目标"), 0)

    def test_nonlocal_reassignment_targets_each_enclosing_binding(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "loader.py").write_text(
                "def outer():\n"
                "    from importlib import import_module as load_outer\n"
                "    outer_before = load_outer('outer')\n"
                "    def middle():\n"
                "        from importlib import import_module as load_middle\n"
                "        before = load_middle('middle')\n"
                "        def inner(name):\n"
                "            nonlocal load_outer, load_middle\n"
                "            load_outer = custom_outer\n"
                "            load_middle = custom_middle\n"
                "            return load_outer(name), load_middle(name)\n"
                "        return before, inner\n"
                "    return middle()\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()
            self.assertNotIn("load_outer('outer')", report)
            self.assertNotIn("load_middle('middle')", report)
            self.assertNotIn("load_outer(name)", report)
            self.assertNotIn("load_middle(name)", report)
            self.assertEqual(report.count("无法静态确认目标"), 0)


    def test_comprehension_target_does_not_shadow_enclosing_dynamic_import(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "loader.py").write_text(
                "from importlib import import_module as load\n"
                "def run(names):\n"
                "    values = [name for load in names]\n"
                "    return load('target')\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()
            self.assertIn("load('target')", report)
            self.assertEqual(report.count("无法静态确认目标"), 1)

    def test_comprehension_first_iterable_uses_enclosing_scope(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "loader.py").write_text(
                "from importlib import import_module as load\n"
                "def run():\n"
                "    return [item for item in load('target')]\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()
            self.assertIn("load('target')", report)
            self.assertEqual(report.count("无法静态确认目标"), 1)

    def test_comprehension_scope_does_not_see_class_namespace(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "loader.py").write_text(
                "class Container:\n"
                "    from importlib import import_module as load\n"
                "    values = [load(name) for name in names]\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()
            self.assertNotIn("load(name)", report)
            self.assertEqual(report.count("无法静态确认目标"), 0)

    def test_comprehension_walrus_target_shadows_enclosing_function_binding(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "loader.py").write_text(
                "from importlib import import_module as load\\n"
                "def run(names):\\n"
                "    values = [(load := custom_loader)(name) for name in names]\\n"
                "    return load('target')\\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()
            self.assertNotIn("load('target')", report)
            self.assertEqual(report.count("无法静态确认目标"), 0)

    def test_dynamic_import_aliases_ignore_deletion_and_conditional_reassignment(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "loader.py").write_text(
                "from importlib import import_module as load\n"
                "def deleted(name):\n"
                "    del load\n"
                "    return load(name)\n"
                "def conditional(name, flag):\n"
                "    if flag:\n"
                "        load = custom_loader\n"
                "    return load(name)\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()
            self.assertNotIn("load(name)", report)
            self.assertEqual(report.count("无法静态确认目标"), 0)


if __name__ == "__main__":
    unittest.main()
