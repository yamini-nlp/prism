import importlib.util
import textwrap
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
TESTS_DIR = BACKEND_DIR / "tests"
SCRIPT_PATH = BACKEND_DIR / "scripts" / "check_integrity.py"

_spec = importlib.util.spec_from_file_location("check_integrity", SCRIPT_PATH)
assert _spec is not None and _spec.loader is not None
check_integrity = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_integrity)


def write_test_file(directory: Path, body: str) -> Path:
    (directory / "test_sample.py").write_text(textwrap.dedent(body), encoding="utf-8")
    return directory


def test_every_backend_module_imports():
    errors = check_integrity.check_module_imports()
    assert not errors, "\n".join(errors)


def test_every_name_imported_by_the_tests_exists():
    errors = check_integrity.check_test_imports(TESTS_DIR)
    assert not errors, "\n".join(errors)


def test_every_patch_target_used_by_the_tests_exists():
    errors = check_integrity.check_patch_targets(TESTS_DIR)
    assert not errors, "\n".join(errors)


def test_discovery_covers_main_core_routes_and_eval():
    modules = check_integrity.discover_modules()
    assert "main" in modules
    assert "core.rag" in modules
    assert "core.verifier" in modules
    assert "routes.generate" in modules
    assert "eval.evaluate" in modules


def test_unimportable_module_is_reported():
    errors = check_integrity.check_module_imports(["core.does_not_exist"])
    assert len(errors) == 1
    assert "core.does_not_exist" in errors[0]


def test_import_of_a_removed_name_is_reported(tmp_path):
    directory = write_test_file(tmp_path, "from core.rag import claim_support_strength\n")
    errors = check_integrity.check_test_imports(directory)
    assert len(errors) == 1
    assert "claim_support_strength" in errors[0]
    assert "does not exist" in errors[0]


def test_import_of_a_removed_name_inside_a_function_is_reported(tmp_path):
    directory = write_test_file(
        tmp_path,
        """
        def test_something():
            from core.verifier import verify_claims_with_evidence
            assert verify_claims_with_evidence
        """,
    )
    errors = check_integrity.check_test_imports(directory)
    assert len(errors) == 1
    assert "verify_claims_with_evidence" in errors[0]


def test_import_from_a_missing_module_is_reported(tmp_path):
    directory = write_test_file(tmp_path, "from core.nonexistent import thing\n")
    errors = check_integrity.check_test_imports(directory)
    assert len(errors) == 1
    assert "core.nonexistent" in errors[0]


def test_existing_names_and_submodules_are_accepted(tmp_path):
    directory = write_test_file(
        tmp_path,
        """
        from core.rag import compute_confidence
        from core import verifier
        from eval import evaluate
        import core.models
        """,
    )
    assert check_integrity.check_test_imports(directory) == []


def test_third_party_imports_are_ignored(tmp_path):
    directory = write_test_file(tmp_path, "from os.path import this_name_is_not_checked\n")
    assert check_integrity.check_test_imports(directory) == []


def test_stale_string_patch_target_is_reported(tmp_path):
    directory = write_test_file(
        tmp_path,
        """
        def test_it(monkeypatch):
            monkeypatch.setattr("core.rag.not_a_real_function", None)
        """,
    )
    errors = check_integrity.check_patch_targets(directory)
    assert len(errors) == 1
    assert "core.rag.not_a_real_function" in errors[0]


def test_valid_string_patch_targets_are_accepted(tmp_path):
    directory = write_test_file(
        tmp_path,
        """
        def test_it(monkeypatch):
            monkeypatch.setattr("core.llm_config.DEFAULT_MODEL", "x")
            monkeypatch.setattr("core.rag.client.chat.completions.create", None)
            monkeypatch.setattr("routes.generate.record_cache_hit", None)
        """,
    )
    assert check_integrity.check_patch_targets(directory) == []


def test_stale_attribute_patch_is_reported(tmp_path):
    directory = write_test_file(
        tmp_path,
        """
        from core import rag

        def test_it(monkeypatch):
            monkeypatch.setattr(rag, "gone_function", 1)
        """,
    )
    errors = check_integrity.check_patch_targets(directory)
    assert len(errors) == 1
    assert "gone_function" in errors[0]


def test_valid_attribute_patch_and_raising_false_are_accepted(tmp_path):
    directory = write_test_file(
        tmp_path,
        """
        from core import rag

        def test_it(monkeypatch):
            monkeypatch.setattr(rag, "client", 1)
            monkeypatch.setattr(rag, "brand_new_attribute", 1, raising=False)
        """,
    )
    assert check_integrity.check_patch_targets(directory) == []


def test_mock_patch_forms_are_checked(tmp_path):
    directory = write_test_file(
        tmp_path,
        """
        from unittest.mock import patch
        from core import rag

        def test_it():
            with patch("core.rag.vanished"):
                pass
            with patch.object(rag, "also_vanished"):
                pass
            with patch("core.rag.client"):
                pass
        """,
    )
    errors = check_integrity.check_patch_targets(directory)
    assert len(errors) == 2
    assert any("core.rag.vanished" in error for error in errors)
    assert any("also_vanished" in error for error in errors)


def test_non_local_patch_targets_are_ignored(tmp_path):
    directory = write_test_file(
        tmp_path,
        """
        def test_it(monkeypatch):
            monkeypatch.setattr("os.environ.nothing_here", 1)
        """,
    )
    assert check_integrity.check_patch_targets(directory) == []
