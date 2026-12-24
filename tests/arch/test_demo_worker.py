"""示範站的 Worker（`deploy/demo-worker/`、ADR-0086）和專案其他地方要一致的規則。

Worker 自己的測試（`npm test`）不在 CI；這裡守的是只改一邊時會壞、或會把不該公開的寫進公開 repo 的
幾件事：安全標頭、認得的資料檔、`wrangler.toml` 的內容、套件從哪裡來。
"""

import json
import re
import tomllib
from pathlib import Path
from typing import Any

import pytest

from radar.domain.demo_export import DEMO_FILE_PATH_PATTERN
from radar.domain.demo_site import DEMO_SITE_MANIFEST_KEY, DEMO_SITE_PREFIX

ROOT = Path(__file__).resolve().parents[2]
WORKER = ROOT / "deploy" / "demo-worker"
RULES = WORKER / "src" / "rules.js"
BUILD_TARGET = ROOT / "web" / "build-target.ts"


def _json(path: Path) -> dict[str, Any]:
    content: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return content


def _wrangler() -> dict[str, Any]:
    return tomllib.loads((WORKER / "wrangler.toml").read_text(encoding="utf-8"))


def _packages() -> dict[str, dict[str, Any]]:
    packages: dict[str, dict[str, Any]] = _json(WORKER / "package-lock.json")["packages"]
    return packages


# --- 和 api、匯出、前端一致 -------------------------------------------------------------------


def test_the_worker_sends_the_same_security_headers_as_the_api() -> None:
    copied = WORKER / "src" / "security-headers.json"
    source = ROOT / "radar" / "entrypoints" / "api" / "security_headers.json"

    assert _json(copied) == _json(source)
    assert "Content-Security-Policy" in _json(copied)
    assert 'import SECURITY_HEADERS from "./security-headers.json"' in RULES.read_text("utf-8")


def test_the_worker_knows_exactly_the_exported_data_files() -> None:
    # 匯出多一個檔、Worker 沒跟著改：檔會傳上去，但公開站一律回 404。
    source = RULES.read_text(encoding="utf-8")
    [pattern] = re.findall(r"^export const DATA_FILE =\s+/(.+)/;$", source, re.M)

    assert pattern.replace(r"\/", "/") == DEMO_FILE_PATH_PATTERN
    assert f'const MANIFEST = "/{DEMO_SITE_MANIFEST_KEY}";' in source
    assert f'pathname.startsWith("/{DEMO_SITE_PREFIX}")' in source


def test_the_site_can_be_built_for_the_path_the_worker_serves() -> None:
    source = BUILD_TARGET.read_text(encoding="utf-8")

    assert f'DEMO_DATA_BASES = ["/preview/", "/{DEMO_SITE_PREFIX}"] as const' in source


# --- wrangler.toml ----------------------------------------------------------------------------


def test_wrangler_config_has_nothing_but_the_agreed_settings() -> None:
    """整份比：多一個設定（帳號、網域、路由、快取、日誌……）就會紅，要先想過再加。

    `run_worker_first` 關掉的話，頁面不經過 Worker、沒有安全標頭；`cache` 打開的話，撤下的內容會留在
    Cloudflare 的快取裡。
    """
    config = _wrangler()
    compatibility_date = config.pop("compatibility_date")
    out_dir = re.search(r'^\s*demo: "([^"]+)",$', BUILD_TARGET.read_text("utf-8"), re.M)
    assert out_dir

    assert config == {
        "name": "research-radar-demo",
        "main": "src/index.js",
        "workers_dev": True,
        "preview_urls": False,
        "send_metrics": False,
        "assets": {
            "directory": f"../../web/{out_dir[1]}",
            "binding": "ASSETS",
            "run_worker_first": True,
            "not_found_handling": "single-page-application",
        },
        "r2_buckets": [{"binding": "BUCKET", "bucket_name": "research-radar-demo"}],
    }
    # 比執行環境還新的日期，本機模式會直接拒絕或改用舊的行為。
    runtime = _packages()["node_modules/workerd"]["version"].split(".")[1]
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", compatibility_date)
    assert compatibility_date.replace("-", "") <= runtime


@pytest.mark.parametrize("name", ["wrangler.toml", "src/index.js", "src/rules.js", "package.json"])
def test_the_worker_files_name_no_account_or_site(name: str) -> None:
    text = (WORKER / name).read_text(encoding="utf-8")

    assert not re.search(r"\b[0-9a-f]{32}\b", text)  # 帳號編號的樣子
    assert not re.search(r"https?://|[a-z0-9-]+\.(?:workers|pages)\.dev|\.r2\.", text)


# --- 套件 -------------------------------------------------------------------------------------


def test_wrangler_is_the_only_dependency_and_its_version_is_fixed() -> None:
    package = _json(WORKER / "package.json")

    assert package["private"] is True
    assert "dependencies" not in package
    [(name, version)] = package["devDependencies"].items()
    assert name == "wrangler"
    assert re.fullmatch(r"\d+\.\d+\.\d+", version)
    assert _packages()["node_modules/wrangler"]["version"] == version
    assert _packages()[""]["devDependencies"] == package["devDependencies"]


def test_every_locked_package_comes_from_the_npm_registry_with_a_hash() -> None:
    packages = {path: item for path, item in _packages().items() if path}

    assert packages
    for path, item in packages.items():
        assert item.get("resolved", "").startswith("https://registry.npmjs.org/"), path
        assert item.get("integrity", "").startswith("sha512-"), path


def test_local_state_and_packages_stay_out_of_git() -> None:
    ignored = (WORKER / ".gitignore").read_text(encoding="utf-8").splitlines()

    assert {"node_modules/", ".wrangler/"} <= set(ignored)
