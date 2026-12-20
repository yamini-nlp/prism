import ast
import importlib
import os
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, Optional

os.environ.setdefault("ENVIRONMENT", "development")
os.environ.setdefault("GROQ_API_KEY", "test-groq-key")
os.environ.setdefault("JWT_SECRET_KEY", "test-jwt-secret-key-for-ci-only")
os.environ.setdefault("ALLOWED_ORIGINS", "http://localhost:3000")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://prism:prism@localhost:5432/prism_test")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/1")
os.environ.setdefault("OTEL_TRACES_ENABLED", "false")

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

TESTS_DIR = BACKEND_DIR / "tests"
PACKAGE_DIRS = ("core", "routes", "eval")
LOCAL_ROOTS = frozenset({"core", "routes", "eval", "main", "tests"})


def describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def is_local(module_name: str) -> bool:
    return module_name.split(".")[0] in LOCAL_ROOTS


def discover_modules(backend_dir: Path = BACKEND_DIR) -> list[str]:
    names: list[str] = []
    if (backend_dir / "main.py").exists():
        names.append("main")
    for package in PACKAGE_DIRS:
        directory = backend_dir / package
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.py")):
            if path.name != "__init__.py":
                names.append(f"{package}.{path.stem}")
    return names


def check_module_imports(modules: Optional[list[str]] = None) -> list[str]:
    errors: list[str] = []
    for name in modules if modules is not None else discover_modules():
        try:
            importlib.import_module(name)
        except Exception as exc:
            errors.append(f"cannot import {name}: {describe(exc)}")
    return errors


def resolve_member(module: ModuleType, name: str) -> Any:
    if hasattr(module, name):
        return getattr(module, name)
    return importlib.import_module(f"{module.__name__}.{name}")


def python_files(directory: Path) -> list[Path]:
    return sorted(directory.glob("*.py"))


def parse_file(path: Path) -> ast.AST:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def is_local_from_import(node: ast.AST) -> bool:
    return isinstance(node, ast.ImportFrom) and node.level == 0 and node.module is not None and is_local(node.module)


def check_import_from(path: Path, node: ast.ImportFrom) -> list[str]:
    location = f"{path.name}:{node.lineno}"
    module_name = str(node.module)
    try:
        module = importlib.import_module(module_name)
    except Exception as exc:
        return [f"{location} cannot import module '{module_name}': {describe(exc)}"]
    errors: list[str] = []
    for alias in node.names:
        if alias.name == "*":
            continue
        try:
            resolve_member(module, alias.name)
        except ModuleNotFoundError as exc:
            if exc.name == f"{module_name}.{alias.name}":
                errors.append(f"{location} imports '{alias.name}' from '{module_name}' but it does not exist")
            else:
                errors.append(f"{location} '{alias.name}' from '{module_name}' failed to import: {describe(exc)}")
        except ImportError as exc:
            errors.append(f"{location} '{alias.name}' from '{module_name}' failed to import: {describe(exc)}")
    return errors


def check_test_imports(tests_dir: Path = TESTS_DIR) -> list[str]:
    errors: list[str] = []
    for path in python_files(tests_dir):
        tree = parse_file(path)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and is_local_from_import(node):
                errors.extend(check_import_from(path, node))
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if not is_local(alias.name):
                        continue
                    try:
                        importlib.import_module(alias.name)
                    except Exception as exc:
                        errors.append(f"{path.name}:{node.lineno} cannot import '{alias.name}': {describe(exc)}")
    return errors


def collect_bindings(tree: ast.AST) -> dict[str, Any]:
    bindings: dict[str, Any] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and is_local_from_import(node):
            try:
                module = importlib.import_module(str(node.module))
            except Exception:
                continue
            for alias in node.names:
                if alias.name == "*":
                    continue
                try:
                    bindings[alias.asname or alias.name] = resolve_member(module, alias.name)
                except ImportError:
                    continue
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if not is_local(alias.name):
                    continue
                try:
                    if alias.asname:
                        bindings[alias.asname] = importlib.import_module(alias.name)
                    else:
                        root = alias.name.split(".")[0]
                        bindings[root] = importlib.import_module(root)
                except Exception:
                    continue
    return bindings


def string_value(node: ast.AST) -> Optional[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def dotted_target_problem(target: str) -> Optional[str]:
    parts = target.split(".")
    if parts[0] not in LOCAL_ROOTS:
        return None
    index = len(parts)
    module: Optional[ModuleType] = None
    while index > 0:
        candidate = ".".join(parts[:index])
        try:
            module = importlib.import_module(candidate)
            break
        except ModuleNotFoundError as exc:
            if exc.name and (candidate == exc.name or candidate.startswith(exc.name + ".")):
                index -= 1
            else:
                return f"patch target '{target}' cannot be resolved because '{candidate}' failed to import: {describe(exc)}"
        except Exception as exc:
            return f"patch target '{target}' cannot be resolved because '{candidate}' failed to import: {describe(exc)}"
    if module is None:
        return f"patch target '{target}' cannot be imported"
    current: Any = module
    for position in range(index, len(parts)):
        part = parts[position]
        if not hasattr(current, part):
            return f"patch target '{target}' does not exist: '{'.'.join(parts[:position])}' has no attribute '{part}'"
        current = getattr(current, part)
    return None


def attribute_problem(name: str, attribute: str, bindings: dict[str, Any]) -> Optional[str]:
    if name not in bindings:
        return None
    if hasattr(bindings[name], attribute):
        return None
    return f"patch of '{name}.{attribute}' does not exist: '{name}' has no attribute '{attribute}'"


def raising_disabled(node: ast.Call) -> bool:
    for keyword in node.keywords:
        if keyword.arg == "raising" and isinstance(keyword.value, ast.Constant) and keyword.value.value is False:
            return True
    return False


def name_of(node: ast.AST) -> Optional[str]:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def target_and_attribute_problem(node: ast.Call, bindings: dict[str, Any]) -> Optional[str]:
    first = node.args[0]
    literal = string_value(first)
    if literal is not None:
        return dotted_target_problem(literal)
    if isinstance(first, ast.Name) and len(node.args) > 1:
        attribute = string_value(node.args[1])
        if attribute is not None:
            return attribute_problem(first.id, attribute, bindings)
    return None


def patch_problem(node: ast.Call, bindings: dict[str, Any]) -> Optional[str]:
    if not node.args:
        return None
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr == "setattr":
        if raising_disabled(node):
            return None
        return target_and_attribute_problem(node, bindings)
    if name_of(func) == "patch":
        literal = string_value(node.args[0])
        if literal is not None:
            return dotted_target_problem(literal)
        return None
    if isinstance(func, ast.Attribute) and func.attr == "object" and name_of(func.value) == "patch":
        first = node.args[0]
        if isinstance(first, ast.Name) and len(node.args) > 1:
            attribute = string_value(node.args[1])
            if attribute is not None:
                return attribute_problem(first.id, attribute, bindings)
    return None


def check_patch_targets(tests_dir: Path = TESTS_DIR) -> list[str]:
    errors: list[str] = []
    for path in python_files(tests_dir):
        tree = parse_file(path)
        bindings = collect_bindings(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            problem = patch_problem(node, bindings)
            if problem:
                errors.append(f"{path.name}:{node.lineno} {problem}")
    return errors


def run_all(tests_dir: Path = TESTS_DIR) -> list[str]:
    errors = check_module_imports()
    errors.extend(check_test_imports(tests_dir))
    errors.extend(check_patch_targets(tests_dir))
    return errors


def main() -> int:
    errors = run_all()
    if errors:
        print("Import integrity check FAILED:")
        for error in errors:
            print(f"  - {error}")
        return 1
    print(f"Import integrity check passed: {len(discover_modules())} backend modules import, and every name and patch target used by the tests exists.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
