"""`radar export-demo` 在 `RADAR_DEMO_PUBLISH` 開著時，與 `--point-to`：動手之前的檢查、每一種停下時
印的話、退出碼。

資料庫、service 與公開站的儲存空間一律換成替身；真的發佈在 `tests/integration/test_demo_publish.py`
與 `test_demo_point_to.py`。
"""

import uuid
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

import radar.entrypoints.cli.demo_export as cli_module
from radar.adapters.fake import FakeObjectStore
from radar.domain.demo_export import (
    DemoExportError,
    DemoExportFailure,
    DemoExportRun,
    DemoExportStatus,
)
from radar.domain.demo_site import DEMO_SITE_MANIFEST_KEY, DemoSiteStoreError
from radar.entrypoints.cli import app
from radar.services.demo_export import DemoExportResult
from radar.services.demo_point_to import (
    DemoPointToPendingError,
    DemoPointToRefusedError,
    PointToResult,
)
from radar.services.demo_publish import (
    DemoSiteRejectedError,
    DemoSiteSyncPendingError,
    DemoSiteUnavailableError,
)
from tests.demo_site_support import ScriptedSite, fail_at

ROOT = Path(__file__).resolve().parents[2]
# 不會真的連（`build_database` 換掉了）；埠故意寫一個沒有服務的。
FAKE_DATABASE_URL = "postgresql://nobody@127.0.0.1:9/none"
SITE_ENV = {
    "RADAR_DEMO_PUBLISH": "true",
    "RADAR_OBJECT_STORE_BUCKET": "test-private",
    "RADAR_DEMO_OBJECT_STORE_ENDPOINT_URL": "https://hidden.example.org",
    "RADAR_DEMO_OBJECT_STORE_REGION": "auto",
    "RADAR_DEMO_OBJECT_STORE_BUCKET": "test-public-bucket",
    "RADAR_DEMO_OBJECT_STORE_ACCESS_KEY_ID": "test-access-key",
    "RADAR_DEMO_OBJECT_STORE_SECRET_ACCESS_KEY": "test-secret-key",
}


def _invoke(output: Path, *args: str, **extra: str) -> Result:
    env = {
        "DATABASE_URL": FAKE_DATABASE_URL,
        "RADAR_CONFIG_DIR": str(ROOT / "config"),
        "RADAR_DEMO_EXPORT_DIR": str(output),
        **SITE_ENV,
        **extra,
    }
    return CliRunner().invoke(app, ["export-demo", *args], env=env)


def _never(name: str) -> Any:
    def called(*_args: object, **_kwargs: object) -> object:
        raise AssertionError(f"不該呼叫 {name}")

    return called


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch) -> ScriptedSite:
    """公開站的儲存空間換成替身；資料庫與 service 先都設成「不該呼叫」，測試再換掉要用的。"""
    site = ScriptedSite()
    monkeypatch.setattr(cli_module, "build_demo_site_store", lambda _settings: site)
    for name in ("build_database", "queue_demo_export", "run_demo_export", "point_demo_export"):
        monkeypatch.setattr(cli_module, name, _never(name))
    return site


def _service(monkeypatch: pytest.MonkeyPatch, *, error: Exception | None = None) -> dict[str, Any]:
    """排入與匯出換成替身，回匯出收到的參數。"""
    seen: dict[str, Any] = {}

    def export(*args: Any, **kwargs: Any) -> DemoExportResult:
        seen.update(kwargs, setup=args[2])
        if error is not None:
            raise error
        return DemoExportResult("2-1", 60, 34, args[4] / "preview" / "manifest.json")

    run = DemoExportRun(uuid.UUID(int=7), uuid.UUID(int=8), 2, 1, DemoExportStatus.QUEUED)
    monkeypatch.setattr(cli_module, "build_database", lambda *_a, **_k: object())
    monkeypatch.setattr(cli_module, "queue_demo_export", lambda *_a: run)
    monkeypatch.setattr(cli_module, "run_demo_export", export)
    return seen


# --- 動手之前 -----------------------------------------------------------------------------------


@pytest.mark.parametrize("args", [(), ("--point-to", "2-1")], ids=["export", "point-to"])
@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        (
            {"RADAR_DEMO_OBJECT_STORE_BUCKET": ""},
            "- 缺少環境變數 RADAR_DEMO_OBJECT_STORE_BUCKET",
        ),
        (
            {"RADAR_OBJECT_STORE_BUCKET": "test-public-bucket"},
            "RADAR_DEMO_OBJECT_STORE_BUCKET 和 RADAR_OBJECT_STORE_BUCKET 是同一個 bucket",
        ),
    ],
    ids=["missing", "same-bucket"],
)
def test_incomplete_settings_stop_before_touching_anything(
    site: FakeObjectStore,
    tmp_path: Path,
    args: tuple[str, ...],
    changes: dict[str, str],
    problem: str,
) -> None:
    output = tmp_path / "out"

    result = _invoke(output, *args, **changes)

    assert result.exit_code == 1
    assert "RADAR_DEMO_PUBLISH 開著，但示範站的儲存空間沒設好，沒有匯出：" in result.output
    assert problem in result.output
    # 只寫環境變數名稱，不寫值。
    for value in ("test-public-bucket", "hidden.example.org", "test-access-key"):
        assert value not in result.output
    assert not output.exists()
    assert site.site_calls == []


@pytest.mark.parametrize("error_type", ["ReadTimeoutError", "AccessDenied", "NoSuchBucket"])
def test_an_unreachable_store_stops_before_a_new_export_is_queued(
    site: ScriptedSite, tmp_path: Path, error_type: str
) -> None:
    # 金鑰或 bucket 填錯：`site` 讓連資料庫、排入都會報錯，這裡沒報＝真的還沒碰。
    site.before = fail_at(1, DemoSiteStoreError(error_type))
    output = tmp_path / "out"

    result = _invoke(output)

    assert result.exit_code == 1
    assert f"讀不到示範站的儲存空間（{error_type}），沒有匯出" in result.output
    assert "已經排入" not in result.output
    assert site.steps == 1
    assert not output.exists()


def test_the_switch_off_never_builds_the_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 關著時，示範站的設定全部沒填、甚至填錯都不影響。
    monkeypatch.setattr(cli_module, "build_demo_site_store", _never("build_demo_site_store"))
    seen = _service(monkeypatch)

    result = _invoke(
        tmp_path, RADAR_DEMO_PUBLISH="false", RADAR_DEMO_OBJECT_STORE_ENDPOINT_URL="not a url"
    )

    assert result.exit_code == 0, result.output
    assert (seen["site"], seen["setup"].publish) == (None, False)
    assert "公開站" not in result.output


# --- 匯出的結果 ---------------------------------------------------------------------------------


def test_success_says_the_public_site_is_updated(
    site: ScriptedSite, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _service(monkeypatch)

    result = _invoke(tmp_path, RADAR_DEMO_EXPORT_KEEP="7")

    assert result.exit_code == 0, result.output
    assert "公開站已經是 2-1" in result.output
    assert seen["site"] is site
    assert (seen["setup"].publish, seen["setup"].keep) == (True, 7)
    assert site.site_calls == [("read", DEMO_SITE_MANIFEST_KEY)]


@pytest.mark.parametrize(
    ("error", "expected", "unexpected"),
    [
        (
            DemoSiteSyncPendingError("2-1", "ReadTimeoutError", done=3, total=7),
            [
                "公開站沒有更新：本機已經換成 2-1，但沒有傳完（ReadTimeoutError",
                "資料檔確認好 3／7 個",
                "不用重跑",
            ],
            "可能已經換成",
        ),
        (
            DemoSiteSyncPendingError("2-1", "ReadTimeoutError", unsure=True, done=7, total=7),
            ["公開站可能已經換成 2-1，也可能還是原來那一版", "不用重跑"],
            "公開站沒有更新",
        ),
        (
            DemoSiteRejectedError(DemoExportFailure.PUBLISH_CONFLICT, "公開站沒有更新，請重新匯出"),
            ["匯出失敗（publish_conflict）：公開站沒有更新，請重新匯出"],
            "不用重跑",
        ),
        (
            DemoSiteUnavailableError("AccessDenied"),
            [
                "讀不到示範站的儲存空間（AccessDenied），沒有匯出",
                "已經排入，1 小時後由 worker 接手",
            ],
            "公開站已經是",
        ),
    ],
    ids=["pending", "unsure", "rejected", "unavailable-after-queueing"],
)
def test_every_stop_says_what_visitors_see(
    site: ScriptedSite,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    expected: list[str],
    unexpected: str,
) -> None:
    _service(monkeypatch, error=error)

    result = _invoke(tmp_path)

    assert result.exit_code == 1
    for text in expected:
        assert text in result.output
    assert unexpected not in result.output


# --- `--point-to` -------------------------------------------------------------------------------


def _pointing(
    monkeypatch: pytest.MonkeyPatch, outcome: PointToResult | Exception
) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    def point(*args: Any, **kwargs: Any) -> PointToResult:
        seen.update(kwargs, export_id=args[3], output=args[4])
        kwargs["notify"]("先講的話")
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(cli_module, "build_database", lambda *_a, **_k: object())
    monkeypatch.setattr(cli_module, "point_demo_export", point)
    return seen


def test_point_to_does_not_export(
    site: ScriptedSite, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _pointing(monkeypatch, PointToResult("2-1", True, True, 0))

    result = _invoke(tmp_path, "--point-to", "2-1")

    assert result.exit_code == 0, result.output
    assert (seen["export_id"], seen["output"], seen["site"]) == ("2-1", tmp_path, site)
    assert result.output.splitlines()[-3:] == [
        "先講的話",
        "示範站已經指到 2-1",
        "下一次每週匯出會再發佈新的一版；要停在這一版，就關掉 RADAR_DEMO_PUBLISH",
    ]


def test_point_to_reports_what_to_watch_out_for(
    site: ScriptedSite, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pointing(monkeypatch, PointToResult("2-1", False, False, 1))

    result = _invoke(tmp_path, "--point-to", "2-1")

    assert result.exit_code == 0, result.output
    assert "已經是 2-1 這一版，沒有要換的（沒有重新檢查內容）" in result.output
    assert "本機沒有這一版完整的檔" in result.output
    assert "還有 1 筆匯出沒做完" in result.output


def test_point_to_with_the_switch_off_uses_only_the_local_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_module, "build_demo_site_store", _never("build_demo_site_store"))
    seen = _pointing(monkeypatch, PointToResult("2-1", True, True, 0))

    result = _invoke(tmp_path, "--point-to", "2-1", RADAR_DEMO_PUBLISH="false")

    assert result.exit_code == 0, result.output
    assert seen["site"] is None
    assert "RADAR_DEMO_PUBLISH" not in result.output


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            DemoPointToRefusedError("2-1 用現在的規則檢查沒過：", ["2-1/home.json：某個問題"]),
            ["沒有換：2-1 用現在的規則檢查沒過：", "- 2-1/home.json：某個問題"],
        ),
        (
            DemoExportError(DemoExportFailure.MANIFEST_UNREADABLE, "本機的讀不懂"),
            ["沒有換（manifest_unreadable）：本機的讀不懂"],
        ),
        (
            DemoPointToPendingError("2-1", "ReadTimeoutError"),
            [
                "公開站還沒確認換好（ReadTimeoutError）：本機已經指到 2-1",
                "請再跑一次同一個指令",
            ],
        ),
        (
            RuntimeError("postgresql://someone@db.example.org/radar"),
            ["沒有做完（RuntimeError）"],
        ),
    ],
    ids=["refused", "local-unreadable", "pending", "unknown"],
)
def test_point_to_failures_exit_1(
    site: ScriptedSite,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    expected: list[str],
) -> None:
    _pointing(monkeypatch, error)

    result = _invoke(tmp_path, "--point-to", "2-1")

    assert result.exit_code == 1
    for text in expected:
        assert text in result.output
    assert "示範站已經指到" not in result.output
    assert "db.example.org" not in result.output
