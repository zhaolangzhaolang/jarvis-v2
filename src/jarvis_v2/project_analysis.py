"""Lightweight structural analysis of a Python project and its local import graph."""
from __future__ import annotations

import ast
import os
from pathlib import Path, PurePosixPath, PureWindowsPath

IGNORED = {".git", ".venv", "venv", "__pycache__", "node_modules", "dist", "build"}
MAX_PYTHON_FILES = 300
MAX_FILE_BYTES = 256_000


def _module_aliases(relative: str) -> list[str]:
    parts = relative[:-3].split("/")
    if parts[-1] == "__init__":
        parts.pop()
    aliases = []
    for index in range(len(parts)):
        candidate = ".".join(parts[index:])
        if candidate and ( "." in candidate or len(parts) == 1):
            aliases.append(candidate)
    return aliases


def _resolve_local_imports(
    relative: str,
    tree: ast.AST,
    aliases_by_path: dict[str, list[str]],
    paths_by_alias: dict[str, set[str]],
) -> set[str]:
    aliases = aliases_by_path.get(relative, [])
    module_name = next((item for item in aliases if item.count(".") == max(
        (candidate.count(".") for candidate in aliases), default=-1
    )), relative[:-3].replace("/", "."))
    is_package = relative.endswith("/__init__.py") or relative == "__init__.py"
    package = module_name if is_package else module_name.rpartition(".")[0]
    package_parts = package.split(".") if package else []
    resolved: set[str] = set()

    def add_candidate(candidate: str) -> None:
        for path in paths_by_alias.get(candidate, set()):
            if path != relative:
                resolved.add(path)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                add_candidate(item.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                keep = max(0, len(package_parts) - node.level + 1)
                prefix = package_parts[:keep]
                if node.module:
                    prefix.extend(node.module.split("."))
                base = ".".join(prefix)
                if node.module:
                    add_candidate(base)
                else:
                    for item in node.names:
                        if item.name != "*":
                            add_candidate(f"{base}.{item.name}" if base else item.name)
            elif node.module:
                add_candidate(node.module)
                for item in node.names:
                    if item.name != "*":
                        add_candidate(f"{node.module}.{item.name}")
    return resolved



def select_affected_files(
    target_paths: list[str] | tuple[str, ...] | set[str],
    symbol_references: dict[str, list[str] | set[str] | tuple[str, ...]],
    inheritance_references: dict[str, list[str] | set[str] | tuple[str, ...]],
    reverse_dependencies: dict[str, list[str] | set[str] | tuple[str, ...]],
) -> list[dict[str, object]]:
    """Select evidenced cross-file impacts; imports alone remain review-only."""
    targets = sorted(set(target_paths))
    evidence_by_file: dict[str, dict[tuple[str, str], dict[str, object]]] = {}

    def add_evidence(target: str, raw: str, kind: str, included: bool) -> None:
        source_path, separator, detail = raw.partition(":")
        if not separator or not source_path or source_path == target:
            return
        key = (kind, target, raw)
        entry = evidence_by_file.setdefault(source_path, {}).setdefault(key, {
            "kind": kind, "target_path": target, "detail": detail,
            "heuristic": True, "included": included,
        })
        if included:
            entry["included"] = True

    for target in targets:
        for raw in sorted(symbol_references.get(target, ())):
            add_evidence(target, raw, "direct_symbol_reference", True)
        for raw in sorted(inheritance_references.get(target, ())):
            add_evidence(target, raw, "inheritance", True)
        for source in sorted(reverse_dependencies.get(target, ())):
            add_evidence(target, f"{source}: import dependency", "reverse_import", False)

    results: list[dict[str, object]] = []
    for path, evidence_map in sorted(evidence_by_file.items()):
        evidence = sorted(
            evidence_map.values(),
            key=lambda item: (str(item["kind"]), str(item["target_path"]), str(item["detail"])),
        )
        included = any(item["included"] is True for item in evidence)
        results.append({
            "path": path,
            "included": included,
            "decision": "candidate" if included else "review_only_import_dependency",
            "evidence": evidence,
        })
    return results


def analyze_project(target_paths: list[str] | None = None) -> str:
    root = Path(os.getenv("JARVIS_WORKSPACE", "").strip() or Path.cwd()).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"工作区目录不存在：{root}")

    python_files: list[Path] = []
    other_files: list[str] = []
    issues: list[str] = []
    for current, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in IGNORED and not d.startswith(".")]
        for filename in files:
            path = Path(current) / filename
            relative = path.relative_to(root).as_posix()
            # Never follow file symlinks during workspace inspection: a link
            # can point outside the selected workspace even when its lexical
            # relative path appears safe.
            try:
                resolved_path = path.resolve(strict=True)
                if path.is_symlink() or not resolved_path.is_relative_to(root):
                    issues.append(f"{relative}: 符号链接或工作区外路径，跳过")
                    continue
            except (OSError, RuntimeError):
                issues.append(f"{relative}: 路径无法安全解析，跳过")
                continue
            if filename.endswith(".py"):
                python_files.append(path)
            elif filename.lower() in {"readme.md", "pyproject.toml", "requirements.txt", "setup.py"}:
                other_files.append(relative)

    python_files.sort()
    if len(python_files) > MAX_PYTHON_FILES:
        python_files = python_files[:MAX_PYTHON_FILES]

    modules: list[str] = []
    parsed: dict[str, ast.AST] = {}
    aliases_by_path: dict[str, list[str]] = {}
    paths_by_alias: dict[str, set[str]] = {}
    symbols: list[str] = []
    todo: list[str] = []
    external_imports: dict[str, set[str]] = {}
    dynamic_loads: list[str] = []

    for path in python_files:
        relative = path.relative_to(root).as_posix()
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                issues.append(f"{relative}: 文件超过分析大小限制，跳过")
                continue
            source = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            issues.append(f"{relative}: 无法按 UTF-8 读取")
            continue
        modules.append(relative)
        aliases = _module_aliases(relative)
        aliases_by_path[relative] = aliases
        for alias in aliases:
            paths_by_alias.setdefault(alias, set()).add(relative)
        try:
            tree = ast.parse(source, filename=relative)
        except SyntaxError as exc:
            issues.append(f"{relative}:{exc.lineno or 1}: Python 语法错误：{exc.msg}")
            continue
        parsed[relative] = tree
        names = []
        dependencies = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name not in names:
                names.append(node.name)
            elif isinstance(node, ast.Import):
                dependencies.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                dependencies.add(("." * node.level) + node.module)
        if names:
            symbols.append(f"{relative}: " + ", ".join(names[:12]))
        if dependencies:
            external_imports[relative] = dependencies
        parent_by_id = {
            id(child): parent
            for parent in ast.walk(tree)
            for child in ast.iter_child_nodes(parent)
        }

        comprehension_scopes = (
            ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp,
        )

        def lexical_scope(node: ast.AST) -> ast.AST:
            # Assignment-expression targets in comprehensions bind in the
            # containing scope, not in the comprehension's implicit scope.
            named_expr_target = (
                isinstance(node, ast.Name)
                and isinstance(parent_by_id.get(id(node)), ast.NamedExpr)
                and parent_by_id[id(node)].target is node
            )
            # The outermost iterable is evaluated in the enclosing scope;
            # targets, filters, later iterables and result expressions live
            # in the comprehension's implicit function scope.
            current = node
            while id(current) in parent_by_id:
                current = parent_by_id[id(current)]
                if isinstance(current, comprehension_scopes):
                    if named_expr_target:
                        continue
                    first_iterable = current.generators[0].iter
                    first_iterable_node_ids = {id(item) for item in ast.walk(first_iterable)}
                    if id(node) in first_iterable_node_ids:
                        continue
                    return current
                if isinstance(
                    current,
                    (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda),
                ):
                    return current
            return tree

        nodes_by_scope: dict[int, list[ast.AST]] = {}
        scopes_by_id: dict[int, ast.AST] = {}
        for candidate in ast.walk(tree):
            scope = lexical_scope(candidate)
            scopes_by_id[id(scope)] = scope
            nodes_by_scope.setdefault(id(scope), []).append(candidate)

        imports_by_scope: dict[int, set[str]] = {}
        dynamic_imports_by_scope: dict[int, set[str]] = {}
        dynamic_modules_by_scope: dict[int, set[str]] = {}
        shadowed_by_scope: dict[int, set[str]] = {}
        global_names_by_scope: dict[int, set[str]] = {}
        nonlocal_names_by_scope: dict[int, set[str]] = {}
        for scope_id, scoped_nodes in nodes_by_scope.items():
            imported_names: set[str] = set()
            dynamic_import_names: set[str] = set()
            dynamic_module_names: set[str] = set()
            shadowed_names: set[str] = set()
            global_names: set[str] = set()
            nonlocal_names: set[str] = set()
            for scoped in scoped_nodes:
                if isinstance(scoped, ast.Import):
                    for alias in scoped.names:
                        bound_name = alias.asname or alias.name.split(".")[0]
                        imported_names.add(bound_name)
                        if alias.name == "importlib":
                            dynamic_module_names.add(bound_name)
                elif isinstance(scoped, ast.ImportFrom):
                    for alias in scoped.names:
                        bound_name = alias.asname or alias.name
                        imported_names.add(bound_name)
                        if scoped.module == "importlib" and alias.name == "import_module":
                            dynamic_import_names.add(bound_name)
                        elif scoped.module == "builtins" and alias.name == "__import__":
                            dynamic_import_names.add(bound_name)
                elif isinstance(scoped, ast.Name) and isinstance(scoped.ctx, (ast.Store, ast.Del)):
                    shadowed_names.add(scoped.id)
                elif isinstance(scoped, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    if scoped is not scopes_by_id[scope_id]:
                        shadowed_names.add(scoped.name)
                elif isinstance(scoped, ast.arg):
                    shadowed_names.add(scoped.arg)
                elif isinstance(scoped, ast.ExceptHandler) and scoped.name:
                    shadowed_names.add(scoped.name)
                elif isinstance(scoped, ast.Global):
                    global_names.update(scoped.names)
                elif isinstance(scoped, ast.Nonlocal):
                    nonlocal_names.update(scoped.names)
            imports_by_scope[scope_id] = imported_names
            dynamic_imports_by_scope[scope_id] = dynamic_import_names
            dynamic_modules_by_scope[scope_id] = dynamic_module_names
            shadowed_by_scope[scope_id] = shadowed_names
            global_names_by_scope[scope_id] = global_names
            nonlocal_names_by_scope[scope_id] = nonlocal_names

        scope_parent_by_id: dict[int, int | None] = {}
        for scope_id, scope in scopes_by_id.items():
            if scope is tree:
                scope_parent_by_id[scope_id] = None
                continue
            parent = lexical_scope(scope)
            if isinstance(parent, ast.ClassDef) and isinstance(
                scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
            ):
                parent = lexical_scope(parent)
            scope_parent_by_id[scope_id] = id(parent)

        # Assignments declared global/nonlocal mutate the redirected binding.
        # A nonlocal name may resolve at a different enclosing function level
        # from another name in the same declaration.
        for scope_id in scopes_by_id:
            redirected_writes = shadowed_by_scope.get(scope_id, set())
            for name in global_names_by_scope.get(scope_id, set()) & redirected_writes:
                shadowed_by_scope.setdefault(id(tree), set()).add(name)
            for name in nonlocal_names_by_scope.get(scope_id, set()) & redirected_writes:
                parent_id = scope_parent_by_id.get(scope_id)
                while parent_id is not None:
                    parent_scope = scopes_by_id.get(parent_id)
                    if isinstance(
                        parent_scope,
                        (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda),
                    ) and (
                        name in shadowed_by_scope.get(parent_id, set())
                        or name in imports_by_scope.get(parent_id, set())
                    ):
                        shadowed_by_scope.setdefault(parent_id, set()).add(name)
                        break
                    parent_id = scope_parent_by_id.get(parent_id)

        def resolves_dynamic_binding(
            name: str, scope_id: int, dynamic_bindings: dict[int, set[str]]
        ) -> bool:
            current: int | None = scope_id
            crossed_function_scope = False
            while current is not None:
                current_scope = scopes_by_id.get(current)
                if isinstance(
                    current_scope,
                    (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, *comprehension_scopes),
                ):
                    crossed_function_scope = True
                elif isinstance(current_scope, ast.ClassDef) and crossed_function_scope:
                    # A method does not close over its class namespace. Continue
                    # outward so enclosing function and module bindings remain visible.
                    current = scope_parent_by_id.get(current)
                    continue
                if name in global_names_by_scope.get(current, set()) and current != id(tree):
                    current = id(tree)
                    continue
                if name in nonlocal_names_by_scope.get(current, set()):
                    parent_id = scope_parent_by_id.get(current)
                    while parent_id is not None and not isinstance(
                        scopes_by_id.get(parent_id),
                        (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda),
                    ):
                        parent_id = scope_parent_by_id.get(parent_id)
                    current = parent_id
                    continue
                if name in shadowed_by_scope.get(current, set()):
                    return False
                if name in dynamic_bindings.get(current, set()):
                    return True
                if name in imports_by_scope.get(current, set()):
                    return False
                current = scope_parent_by_id.get(current)
            return False

        def is_unshadowed_builtin(name: str, scope_id: int) -> bool:
            current: int | None = scope_id
            crossed_function_scope = False
            while current is not None:
                current_scope = scopes_by_id.get(current)
                if isinstance(
                    current_scope,
                    (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, *comprehension_scopes),
                ):
                    crossed_function_scope = True
                elif isinstance(current_scope, ast.ClassDef) and crossed_function_scope:
                    # Class attributes do not shadow builtins in method bodies.
                    current = scope_parent_by_id.get(current)
                    continue
                if name in global_names_by_scope.get(current, set()) and current != id(tree):
                    current = id(tree)
                    continue
                if name in nonlocal_names_by_scope.get(current, set()):
                    parent_id = scope_parent_by_id.get(current)
                    while parent_id is not None and not isinstance(
                        scopes_by_id.get(parent_id),
                        (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda),
                    ):
                        parent_id = scope_parent_by_id.get(parent_id)
                    current = parent_id
                    continue
                if name in shadowed_by_scope.get(current, set()) or name in imports_by_scope.get(current, set()):
                    return False
                current = scope_parent_by_id.get(current)
            return True

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            scope_id = id(lexical_scope(node))
            dynamic_import_names = dynamic_imports_by_scope.get(scope_id, set())
            dynamic_module_names = dynamic_modules_by_scope.get(scope_id, set())
            shadowed_names = shadowed_by_scope.get(scope_id, set())
            function = node.func
            dynamic_loader = (
                isinstance(function, ast.Name)
                and function.id == "__import__"
                and is_unshadowed_builtin(function.id, scope_id)
            ) or (
                isinstance(function, ast.Name)
                and resolves_dynamic_binding(function.id, scope_id, dynamic_imports_by_scope)
            ) or (
                isinstance(function, ast.Attribute)
                and function.attr == "import_module"
                and isinstance(function.value, ast.Name)
                and resolves_dynamic_binding(function.value.id, scope_id, dynamic_modules_by_scope)
            )
            if dynamic_loader:
                try:
                    expression = ast.unparse(node.args[0]) if node.args else "<无模块参数>"
                    loader_name = ast.unparse(function)
                except Exception:
                    expression = "<无法解析模块参数>"
                    loader_name = "<动态加载入口>"
                dynamic_loads.append(
                    f"{relative}:{node.lineno}: {loader_name}({expression})"
                    "（运行时动态加载，无法静态确认目标）"
                )
        for line_no, line in enumerate(source.splitlines(), 1):
            if any(marker in line for marker in ("TODO", "FIXME", "XXX")):
                todo.append(f"{relative}:{line_no}: {line.strip()[:160]}")

    # Build exact import bindings before matching references. This deliberately
    # avoids global same-name matching, which produced many false positives.
    symbol_definitions: dict[str, set[str]] = {}
    class_bases: dict[str, list[str]] = {}
    import_bindings: dict[str, dict[str, tuple[str, str | None]]] = {}

    def resolve_module_name(name: str) -> str | None:
        matches = paths_by_alias.get(name, set())
        return sorted(matches)[0] if len(matches) == 1 else None

    def dotted_name(node: ast.AST) -> list[str]:
        parts: list[str] = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name):
            parts.append(node.id)
            return list(reversed(parts))
        return []

    def bindings_from_import(
        node: ast.AST, package_parts: list[str]
    ) -> dict[str, tuple[str, str | None]]:
        result: dict[str, tuple[str, str | None]] = {}
        if isinstance(node, ast.ImportFrom):
            if node.level:
                keep = max(0, len(package_parts) - node.level + 1)
                prefix = package_parts[:keep]
                if node.module:
                    prefix.extend(node.module.split("."))
                base_name = ".".join(prefix)
            else:
                base_name = node.module or ""
            base_path = resolve_module_name(base_name) if base_name else None
            for item in node.names:
                if item.name == "*":
                    continue
                local_name = item.asname or item.name
                submodule_path = resolve_module_name(
                    f"{base_name}.{item.name}" if base_name else item.name
                )
                if submodule_path:
                    result[local_name] = (submodule_path, "__module__")
                elif base_path:
                    result[local_name] = (base_path, item.name)
        elif isinstance(node, ast.Import):
            for item in node.names:
                if item.asname:
                    local_name = item.asname
                    target_path = resolve_module_name(item.name)
                else:
                    local_name = item.name.split(".")[0]
                    target_path = resolve_module_name(local_name)
                if target_path:
                    result[local_name] = (target_path, "__module__")
        return result

    for relative, tree in parsed.items():
        bindings: dict[str, tuple[str, str | None]] = {}
        aliases = aliases_by_path.get(relative, [])
        module_name = next((item for item in aliases if item.count(".") == max(
            (candidate.count(".") for candidate in aliases), default=-1
        )), relative[:-3].replace("/", "."))
        is_package = relative.endswith("/__init__.py") or relative == "__init__.py"
        package = module_name if is_package else module_name.rpartition(".")[0]
        package_parts = package.split(".") if package else []
        # Preserve definitions from nested classes/functions, but keep import
        # bindings strictly module-scoped to avoid cross-function contamination.
        for definition in ast.walk(tree):
            if isinstance(definition, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                symbol_definitions.setdefault(definition.name, set()).add(relative)
                if isinstance(definition, ast.ClassDef):
                    bases = class_bases.setdefault(relative, [])
                    for base_node in definition.bases:
                        try:
                            base_name = ast.unparse(base_node)
                        except Exception:
                            base_name = ""
                        if base_name:
                            bases.append(f"{definition.name} -> {base_name} (行 {definition.lineno})")
        # Collect imports throughout the module body, including if/try/with
        # blocks, but never descend into function, class, lambda or comprehension
        # scopes. Conditional imports remain static candidates, not runtime proof.
        def module_scope_nodes(module_tree: ast.AST):
            stack = list(reversed(getattr(module_tree, "body", [])))
            while stack:
                current = stack.pop()
                yield current
                if isinstance(current, (
                    ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda,
                    ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp,
                )):
                    continue
                stack.extend(reversed(list(ast.iter_child_nodes(current))))

        for node in module_scope_nodes(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                bindings.update(bindings_from_import(node, package_parts))
        import_bindings[relative] = bindings

    # Scope analysis must cover every parsed module, not only the last tree.
    analysis_tree = ast.Module(
        body=[node for parsed_tree in parsed.values() for node in parsed_tree.body],
        type_ignores=[],
    )
    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(analysis_tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent

    def pattern_capture_names(pattern: ast.pattern) -> set[str]:
        names: set[str] = set()
        if isinstance(pattern, ast.MatchAs):
            if pattern.name:
                names.add(pattern.name)
            if pattern.pattern:
                names.update(pattern_capture_names(pattern.pattern))
        elif isinstance(pattern, ast.MatchStar):
            if pattern.name:
                names.add(pattern.name)
        elif isinstance(pattern, ast.MatchMapping):
            if pattern.rest:
                names.add(pattern.rest)
            for child in pattern.patterns:
                names.update(pattern_capture_names(child))
        elif isinstance(pattern, ast.MatchClass):
            for child in (*pattern.patterns, *pattern.kwd_patterns):
                names.update(pattern_capture_names(child))
        elif isinstance(pattern, ast.MatchSequence):
            for child in pattern.patterns:
                names.update(pattern_capture_names(child))
        elif isinstance(pattern, ast.MatchOr):
            for child in pattern.patterns:
                names.update(pattern_capture_names(child))
        return names

    def scope_roots(scope: ast.AST) -> list[ast.AST]:
        if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return list(scope.body)
        if isinstance(scope, ast.Lambda):
            return [scope.body]
        if isinstance(scope, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            roots: list[ast.AST] = []
            for index, generator in enumerate(scope.generators):
                roots.append(generator.target)
                if index:
                    roots.append(generator.iter)
                roots.extend(generator.ifs)
            if isinstance(scope, ast.DictComp):
                roots.extend((scope.key, scope.value))
            else:
                roots.append(scope.elt)
            return roots
        return list(ast.iter_child_nodes(scope))

    scope_execution_nodes: dict[ast.AST, set[ast.AST]] = {
        scope: {node for root in scope_roots(scope) for node in ast.walk(root)}
        for scope in ast.walk(analysis_tree)
        if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda,
                              ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp))
    }
    scope_bindings: dict[ast.AST, set[str]] = {}
    scope_declarations: dict[ast.AST, tuple[set[str], set[str]]] = {}
    for scope in ast.walk(analysis_tree):
        if not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            continue
        bound: set[str] = set()
        if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            arguments = scope.args
            bound.update(argument.arg for argument in (
                *arguments.posonlyargs,
                *arguments.args,
                *arguments.kwonlyargs,
            ))
            if arguments.vararg:
                bound.add(arguments.vararg.arg)
            if arguments.kwarg:
                bound.add(arguments.kwarg.arg)
        scope_nodes = [node for root in scope_roots(scope) for node in ast.walk(root)]
        for child in scope_nodes:
            if child is not scope:
                ancestor = parents.get(child)
                nested_scope = False
                while ancestor is not None and ancestor is not scope:
                    if isinstance(ancestor, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                        nested_scope = True
                        break
                    ancestor = parents.get(ancestor)
                if nested_scope:
                    continue
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and child is not scope:
                bound.add(child.name)
            elif isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
                bound.add(child.id)
            elif isinstance(child, (ast.Import, ast.ImportFrom)):
                for imported in child.names:
                    bound.add(imported.asname or imported.name.split(".")[0])
            elif isinstance(child, ast.arg):
                bound.add(child.arg)
            elif isinstance(child, ast.ExceptHandler) and child.name:
                bound.add(child.name)
            elif isinstance(child, ast.match_case):
                bound.update(pattern_capture_names(child.pattern))
        # global/nonlocal declarations redirect assignment out of this scope.
        redirected: set[str] = set()
        declared_global: set[str] = set()
        declared_nonlocal: set[str] = set()
        for child in scope_nodes:
            if child is not scope:
                ancestor = parents.get(child)
                nested_scope = False
                while ancestor is not None and ancestor is not scope:
                    if isinstance(ancestor, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                        nested_scope = True
                        break
                    ancestor = parents.get(ancestor)
                if nested_scope:
                    continue
            if isinstance(child, ast.Global):
                redirected.update(child.names)
                declared_global.update(child.names)
            elif isinstance(child, ast.Nonlocal):
                redirected.update(child.names)
                declared_nonlocal.update(child.names)
        scope_declarations[scope] = (declared_global, declared_nonlocal)
        # PEP 572: assignment expressions inside comprehensions bind in
        # the nearest containing function/lambda scope, not the comprehension.
        if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            pending = [(child, False) for child in reversed(scope_roots(scope))]
            while pending:
                child, in_comprehension = pending.pop()
                if child is not scope and isinstance(
                    child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
                ):
                    continue
                is_comprehension = isinstance(
                    child, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
                )
                active_comprehension = in_comprehension or is_comprehension
                if active_comprehension and isinstance(child, ast.NamedExpr):
                    if isinstance(child.target, ast.Name):
                        bound.add(child.target.id)
                pending.extend(
                    (descendant, active_comprehension)
                    for descendant in reversed(list(ast.iter_child_nodes(child)))
                )
        bound.difference_update(redirected)
        scope_bindings[scope] = bound

    scope_import_bindings: dict[ast.AST, dict[str, tuple[str, str | None]]] = {}
    scope_types = (
        ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda,
        ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp,
    )
    for relative, tree in parsed.items():
        aliases = aliases_by_path.get(relative, [])
        module_name = next((item for item in aliases if item.count(".") == max(
            (candidate.count(".") for candidate in aliases), default=-1
        )), relative[:-3].replace("/", "."))
        is_package = relative.endswith("/__init__.py") or relative == "__init__.py"
        package = module_name if is_package else module_name.rpartition(".")[0]
        package_parts = package.split(".") if package else []
        for scope in ast.walk(tree):
            if not isinstance(scope, scope_types):
                continue
            scoped: dict[str, tuple[str, str | None]] = {}
            stack = [node for root in reversed(scope_roots(scope)) for node in [root]]
            while stack:
                child = stack.pop()
                if isinstance(child, scope_types):
                    continue
                if isinstance(child, (ast.Import, ast.ImportFrom)):
                    scoped.update(bindings_from_import(child, package_parts))
                stack.extend(reversed(list(ast.iter_child_nodes(child))))
            scope_import_bindings[scope] = scoped

    def resolve_visible_binding(
        node: ast.AST, name: str, module_bindings: dict[str, tuple[str, str | None]]
    ) -> tuple[str, str | None] | None:
        current = parents.get(node)
        while current is not None:
            if isinstance(current, scope_types):
                if node not in scope_execution_nodes.get(current, set()):
                    current = parents.get(current)
                    continue
                declared_global, declared_nonlocal = scope_declarations.get(current, (set(), set()))
                if name in declared_global:
                    # global bypasses every enclosing function/class scope.
                    return module_bindings.get(name)
                if name in declared_nonlocal:
                    # nonlocal searches enclosing function-like scopes only;
                    # it must not fall through to a module-level import.
                    outer = parents.get(current)
                    while outer is not None:
                        if isinstance(outer, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                            if name in scope_import_bindings.get(outer, {}):
                                return scope_import_bindings[outer][name]
                            if name in scope_bindings.get(outer, set()):
                                return None
                        outer = parents.get(outer)
                    return None
                if isinstance(current, ast.ClassDef):
                    # A class namespace is visible in its body, not in methods.
                    parent = parents.get(current)
                    inside_method_body = False
                    probe = parents.get(node)
                    while probe is not None and probe is not current:
                        if isinstance(probe, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                            if node in scope_execution_nodes.get(probe, set()):
                                inside_method_body = True
                            break
                        probe = parents.get(probe)
                    if inside_method_body:
                        current = parent
                        continue
                if name in scope_import_bindings.get(current, {}):
                    return scope_import_bindings[current][name]
                if name in scope_bindings.get(current, set()):
                    return None
            current = parents.get(current)
        if name in module_bindings:
            return module_bindings[name]
        return None

    def is_shadowed(node: ast.AST, name: str) -> bool:
        """Conservatively suppress references shadowed by nearer lexical scopes."""
        scopes: list[ast.AST] = []
        current = parents.get(node)
        while current is not None:
            if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                scopes.append(current)
            elif isinstance(current, ast.ClassDef):
                # Class namespaces are not closure scopes for methods.
                if not scopes:
                    scopes.append(current)
                else:
                    break
            current = parents.get(current)
        return any(name in scope_bindings.get(scope, set()) for scope in scopes)

    symbol_references: dict[str, set[str]] = {}
    inheritance_symbol_references: dict[str, set[str]] = {}
    for relative, tree in parsed.items():
        bindings = import_bindings.get(relative, {})
        # Track the exact AST nodes used in class base expressions. Line-based
        # classification can mislabel unrelated references on the same line.
        inheritance_node_ids = {
            id(child)
            for definition in ast.walk(tree)
            if isinstance(definition, ast.ClassDef)
            for base_node in definition.bases
            for child in ast.walk(base_node)
        }
        for node in ast.walk(tree):
            target_path: str | None = None
            symbol_name: str | None = None
            evidence = "引用"
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                binding = resolve_visible_binding(node, node.id, bindings)
                if binding and binding[1] is not None:
                    target_path, symbol_name = binding
                    evidence = f"名称引用 {node.id}"
            elif isinstance(node, ast.Attribute):
                parts = dotted_name(node)
                binding = resolve_visible_binding(node, parts[0], bindings) if len(parts) >= 2 else None
                if binding:
                    bound_path, bound_symbol = binding
                    if bound_symbol == "__module__":
                        # Resolve module aliases such as "import pkg.mod as m; m.Symbol".
                        if len(parts) == 2:
                            target_path, symbol_name = bound_path, parts[1]
                        else:
                            suffix = ".".join(parts[1:-1])
                            module_alias = next((alias for alias in paths_by_alias
                                                 if alias.endswith("." + suffix) or alias == suffix), None)
                            candidate_path = resolve_module_name(module_alias) if module_alias else None
                            target_path, symbol_name = candidate_path or bound_path, parts[-1]
                    evidence = "属性引用"
            if target_path and symbol_name and symbol_name in {
                name for name, paths in symbol_definitions.items() if target_path in paths
            } and target_path != relative:
                reference = (
                    f"{relative}:{getattr(node, 'lineno', 1)} {evidence} {symbol_name} "
                    f"(列 {getattr(node, 'col_offset', 0)})"
                )
                symbol_references.setdefault(target_path, set()).add(reference)
                if id(node) in inheritance_node_ids:
                    inheritance_symbol_references.setdefault(target_path, set()).add(reference)
        for call in (item for item in ast.walk(tree) if isinstance(item, ast.Call)):
            func = call.func
            target_path = None
            symbol_name = None
            if isinstance(func, ast.Name) and (binding := resolve_visible_binding(func, func.id, bindings)):
                bound_path, bound_symbol = binding
                if bound_symbol != "__module__":
                    target_path, symbol_name = bound_path, bound_symbol
            elif isinstance(func, ast.Attribute):
                parts = dotted_name(func)
                binding = resolve_visible_binding(func, parts[0], bindings) if len(parts) >= 2 else None
                if binding:
                    bound_path, bound_symbol = binding
                    if bound_symbol == "__module__":
                        if len(parts) == 2:
                            target_path, symbol_name = bound_path, parts[-1]
                        else:
                            module_expr = ".".join(parts[:-1])
                            target_path = resolve_module_name(module_expr)
                            symbol_name = parts[-1]
            if target_path and symbol_name and target_path != relative:
                if symbol_name in {name for name, paths in symbol_definitions.items() if target_path in paths}:
                    symbol_references.setdefault(target_path, set()).add(
                        f"{relative}:{call.lineno} 调用候选 {symbol_name}"
                    )

    local_dependencies = {
        relative: _resolve_local_imports(relative, tree, aliases_by_path, paths_by_alias)
        for relative, tree in parsed.items()
    }
    reverse_dependencies: dict[str, set[str]] = {relative: set() for relative in modules}
    for relative, dependencies in local_dependencies.items():
        for dependency in dependencies:
            reverse_dependencies.setdefault(dependency, set()).add(relative)

    lines = [
        f"项目结构分析：{root}",
        f"Python 文件：{len(modules)}（最多分析 {MAX_PYTHON_FILES} 个）",
        "项目配置/说明：" + (", ".join(sorted(set(other_files))) or "未发现常见配置或 README"),
        "",
        "Python 模块：",
    ]
    lines.extend(f"- {name}" for name in modules[:100])
    lines.extend(["", "主要类/函数："])
    lines.extend(f"- {item}" for item in symbols[:60] or ["未发现"])
    lines.extend(["", "已解析的项目内部依赖（由 AST 导入语句推导，不代表运行时调用关系）："])
    dependency_lines = [
        f"- {name} -> {', '.join(sorted(deps)) if deps else '无内部依赖'}"
        for name, deps in sorted(local_dependencies.items())
    ]
    lines.extend(dependency_lines[:100] or ["- 未发现可解析的内部依赖"])
    lines.extend(["", "类继承声明（AST 静态证据；基类名称可能存在歧义）："])
    base_lines = [
        f"- {name}: {', '.join(bases)}"
        for name, bases in sorted(class_bases.items()) if bases
    ]
    lines.extend(base_lines[:80] or ["- 未发现类继承声明"])
    lines.extend(["", "跨文件符号引用候选（仅依据可解析的本地 import 绑定与 AST 名称/属性/调用位置；仍需读取源码确认）："])
    reference_lines = [
        f"- {name}: {'; '.join(sorted(refs)[:12])}"
        for name, refs in sorted(symbol_references.items())
    ]
    lines.extend(reference_lines[:80] or ["- 未发现可确认的跨文件同名符号引用"])
    lines.extend(["", "反向依赖（哪些文件导入了该文件，可用于评估修改影响面）："])
    reverse_lines = [
        f"- {name} <- {', '.join(sorted(dependents)) if dependents else '无已发现的内部引用'}"
        for name, dependents in sorted(reverse_dependencies.items())
    ]
    lines.extend(reverse_lines[:100] or ["- 未发现"])

    if target_paths is not None:
        if not isinstance(target_paths, (list, tuple, set)) or len(target_paths) > 20 or any(
            not isinstance(path, str) or not path.strip() or len(path) > 240 for path in target_paths
        ):
            raise ValueError("target_paths 必须是最多 20 个非空项目相对路径")
        normalized_targets: set[str] = set()
        for raw_path in target_paths:
            # Interpret both separator styles independent of the host OS. Reject
            # absolute, drive-qualified, UNC and parent-traversal paths before
            # comparing them with the workspace's parsed file inventory.
            normalized = raw_path.replace("\\", "/")
            windows_path = PureWindowsPath(raw_path)
            posix_path = PurePosixPath(normalized)
            if (
                windows_path.drive
                or windows_path.is_absolute()
                or posix_path.is_absolute()
                or any(part == ".." for part in posix_path.parts)
            ):
                raise ValueError(f"target_paths 不允许绝对路径或越界路径：{raw_path}")
            canonical = posix_path.as_posix()
            if canonical in {"", "."}:
                raise ValueError("target_paths 必须指向项目内的 Python 文件")
            normalized_targets.add(canonical)
        valid_targets = sorted(normalized_targets)
        unknown_targets = [path for path in valid_targets if path not in parsed]
        valid_targets = [path for path in valid_targets if path in parsed]
        inheritance_references: dict[str, list[str]] = {}
        direct_references: dict[str, list[str]] = {}
        for target in valid_targets:
            inheritance_refs = inheritance_symbol_references.get(target, set())
            for reference in sorted(symbol_references.get(target, ())):
                destination = (
                    inheritance_references
                    if reference in inheritance_refs
                    else direct_references
                )
                destination.setdefault(target, []).append(reference)
        impact = select_affected_files(
            valid_targets, direct_references, inheritance_references, reverse_dependencies
        )
        lines.extend(["", "本次目标文件的跨文件影响范围（静态证据候选，不代表必须修改）："])
        lines.extend(f"- 目标文件：{path}" for path in valid_targets)
        lines.extend(f"- 未解析的目标文件：{path}" for path in unknown_targets)
        if not valid_targets:
            lines.append("- 没有可分析的目标文件；请先核实路径。")
        for item in impact:
            evidence_text = "; ".join(
                f"{evidence['kind']} -> {evidence['target_path']} ({evidence['detail']})"
                for evidence in item["evidence"]
            )
            lines.append(
                f"- {item['path']}: {item['decision']}；证据：{evidence_text}。"
                "所有证据均为 heuristic，必须读取源码核对；import-only 不自动纳入修改。"
            )
        if not impact:
            lines.append("- 未发现静态跨文件候选；不代表不存在动态依赖。")

    lines.extend(["", "原始导入声明（含无法映射到本项目文件的外部/第三方模块）："])
    lines.extend(
        f"- {name} -> {', '.join(sorted(deps))}"
        for name, deps in list(external_imports.items())[:60]
    )
    lines.extend(["", "动态加载提示（仅识别常见动态导入入口，不能穷尽反射/插件机制）："])
    lines.extend(f"- {item}" for item in dynamic_loads[:40] or ["未发现常见 __import__/importlib.import_module 调用"])
    if len(dynamic_loads) > 40:
        lines.append(f"- 另有 {len(dynamic_loads) - 40} 条未显示")
    lines.extend(["", "初步问题："])
    lines.extend(f"- {item}" for item in issues[:30] or ["未发现 Python 语法错误或读取问题"])
    lines.extend(["", "待办标记："])
    lines.extend(f"- {item}" for item in todo[:30] or ["未发现 TODO/FIXME/XXX"])
    if len(todo) > 30:
        lines.append(f"- 另有 {len(todo) - 30} 条未显示")
    lines.extend([
        "",
        "说明：依赖图仅基于静态 import 语句，可能遗漏动态导入、插件加载和运行时调用；修改前仍须 inspect_file 核对源码与 SHA-256。静态分析不代表运行测试或证明代码正确。",
    ])
    return "\n".join(lines)
