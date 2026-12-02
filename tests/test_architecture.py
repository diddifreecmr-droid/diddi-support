"""Architecture guard (standard section 9). Static only: reads files, no Postgres/Redis/network.

Existing violations are listed in ``tests/architecture_baseline.txt`` (one line: ``rule path``).
The test fails on a violation that is not in the baseline, and on a baseline line that is no
longer a violation, so the list can only get shorter.
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src" / "diddi_support"
BASELINE = Path(__file__).with_name("architecture_baseline.txt")
MAX_LINES = 800

DOMAIN_FORBIDDEN = (
    "fastapi",
    "starlette",
    "sqlalchemy",
    "asyncpg",
    "redis",
    "httpx",
    "requests",
    "pydantic_settings",
    "diddi_support.core",
    "diddi_support.application",
    "diddi_support.infrastructure",
    "diddi_support.presentation",
    "diddi_support.ops",
)
APPLICATION_FORBIDDEN = ("diddi_support.infrastructure", "diddi_support.presentation")
SETTINGS_ALLOWED = ("core", "infrastructure", "presentation", "ops")
SETTINGS_ALLOWED_FILES = ("main.py", "__init__.py")
CONFIG_MODULE = "diddi_support.core.config"


def _imports(path: Path) -> list[tuple[str, tuple[str, ...]]]:
    """Return (module, imported names) for every import statement in the file."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[tuple[str, tuple[str, ...]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((alias.name, ()) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.append((node.module, tuple(alias.name for alias in node.names)))
    return found


def _matches(module: str, prefixes: tuple[str, ...]) -> bool:
    return any(module == prefix or module.startswith(prefix + ".") for prefix in prefixes)


def _layer_files(layer: str) -> list[Path]:
    return sorted((PACKAGE / layer).rglob("*.py"))


def _relative(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _reads_settings(path: Path) -> bool:
    for module, names in _imports(path):
        if module == CONFIG_MODULE and "settings" in names:
            return True
        if module == "diddi_support.core" and "config" in names:
            return True
        if module == CONFIG_MODULE and not names:
            return True
    return False


def collect_violations() -> set[str]:
    violations: set[str] = set()
    for path in _layer_files("domain"):
        if any(_matches(module, DOMAIN_FORBIDDEN) for module, _ in _imports(path)):
            violations.add(f"domain-imports-framework {_relative(path)}")
    for path in _layer_files("application"):
        if any(_matches(module, APPLICATION_FORBIDDEN) for module, _ in _imports(path)):
            violations.add(f"application-imports-infrastructure {_relative(path)}")
    for path in sorted(PACKAGE.rglob("*.py")):
        parts = path.relative_to(PACKAGE).parts
        allowed = parts[0] in SETTINGS_ALLOWED or (
            len(parts) == 1 and parts[0] in SETTINGS_ALLOWED_FILES
        )
        if not allowed and _reads_settings(path):
            violations.add(f"settings-read-outside-edge {_relative(path)}")
    for path in sorted(PACKAGE.rglob("*.py")):
        if len(path.read_text(encoding="utf-8").splitlines()) > MAX_LINES:
            violations.add(f"file-over-{MAX_LINES}-lines {_relative(path)}")
    return violations


def read_baseline() -> set[str]:
    lines = BASELINE.read_text(encoding="utf-8").splitlines()
    return {line.strip() for line in lines if line.strip() and not line.startswith("#")}


def test_no_new_architecture_violation() -> None:
    new = sorted(collect_violations() - read_baseline())
    assert not new, "New architecture violation(s) (standard section 9):\n" + "\n".join(new)


def test_baseline_has_no_stale_line() -> None:
    stale = sorted(read_baseline() - collect_violations())
    assert not stale, (
        "Fixed - remove these lines from tests/architecture_baseline.txt:\n" + "\n".join(stale)
    )
