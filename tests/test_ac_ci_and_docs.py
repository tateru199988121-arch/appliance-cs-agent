"""AC-04（CI/Docker/依賴分離/lint 與型別設定）與 AC-09（精簡 README、docs/legacy-v3.md、docs/adr/）測試。"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_runtime_and_dev_requirements_separated():
    """需求推導（AC-04）：
    requirements.txt 僅包含 runtime 依賴（不含 pytest）；開發／測試工具（pytest/ruff/mypy/pytest-cov）應拆至 requirements-dev.txt。
    """
    runtime = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "pytest" not in runtime.lower()
    assert "openai==" in runtime and "python-dotenv==" in runtime

    dev_path = ROOT / "requirements-dev.txt"
    assert dev_path.exists()
    dev = dev_path.read_text(encoding="utf-8")
    for pkg in ("pytest", "pytest-cov", "ruff", "mypy"):
        assert pkg in dev


def test_ci_workflow_dockerfile_and_pyproject_exist():
    """需求推導（AC-04）：
    必須提供 GitHub Actions CI（跑 pytest/ruff/mypy/node）、非 root Dockerfile（含 HEALTHCHECK）、.dockerignore 與 pyproject.toml。
    """
    ci_path = ROOT / ".github" / "workflows" / "ci.yml"
    assert ci_path.exists()
    ci = ci_path.read_text(encoding="utf-8")
    for token in ("pytest", "ruff", "mypy", "node --check", "run_public_benchmark.py"):
        assert token in ci

    dockerfile_path = ROOT / "Dockerfile"
    assert dockerfile_path.exists()
    df = dockerfile_path.read_text(encoding="utf-8")
    assert "USER " in df and "root" not in df.split("USER ", 1)[1].splitlines()[0].lower()
    assert "HEALTHCHECK" in df and "/health" in df

    assert (ROOT / ".dockerignore").exists()
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "[tool.ruff]" in pyproject and "[tool.mypy]" in pyproject


def test_readme_slimmed_with_legacy_doc_and_adrs():
    """需求推導（AC-09）：
    主 README.md 應聚焦現行兩端 agent 版本（移除過時「任務 66 歷史紀錄 46 failed」與舊版 v3 全文，壓至 260 行內）；
    舊版 v3 文件移至 docs/legacy-v3.md；關鍵架構取捨收錄於 docs/adr/。
    """
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert len(readme.splitlines()) < 260
    assert "46 failed" not in readme
    assert "docs/legacy-v3.md" in readme
    assert "docs/adr/" in readme

    legacy = ROOT / "docs" / "legacy-v3.md"
    assert legacy.exists() and "舊版原型" in legacy.read_text(encoding="utf-8")

    adr_dir = ROOT / "docs" / "adr"
    adrs = sorted(adr_dir.glob("*.md"))
    assert len(adrs) >= 3
