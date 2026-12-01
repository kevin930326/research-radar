"""兩條腿的權重與全文檢索腿的比對方式（epic-4c PR B、ADR-0067）的設定驗證：不連資料庫。

- 預設值（設定檔沒寫）＝原本的行為：權重 1、1，比對方式 `all`。
- `config/retrieval.yaml` 真的寫了這三個鍵：權重是字串、比對方式是 `all`；讀進來是 `Decimal` 與
  `TextMatch`。
- 每一種不收的情況都在讀檔時擋下（「檔名：欄位路徑：原因」）：浮點數、整數、布林、負數、超過上限、
  超過 3 位小數、不是數字、NaN／無限大、兩個都是 0、比對方式不是小寫的 `all`／`any`。
- 權重存成去掉尾端 0 的寫法（`"1.0"` 和 `"1"` 是同一個值）；`model_dump` 再驗回來不變。

資料全是測試自己編的。
"""

from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from radar.config import RETRIEVAL_FILE, ConfigError, load_retrieval_config
from radar.domain.retrieval import RetrievalConfig, TextMatch
from tests.llm_support import ROOT

REAL_ENV = {"RADAR_CONFIG_DIR": str(ROOT / "config")}
# 原本（這個 PR 之前）的設定檔內容：沒有新的三個鍵。
BEFORE = """vector_min_similarity: "0.2"
leg_limit: 100
rrf_k: 60
page_size: 20
qa_paper_count: 12
query_max_length: 500
"""
WITH_LEGS = BEFORE + 'vector_weight: "1"\ntext_weight: "1"\ntext_match: all\n'


def _load(tmp_path: Path, text: str) -> RetrievalConfig:
    (tmp_path / RETRIEVAL_FILE).write_text(text, encoding="utf-8")
    return load_retrieval_config({"RADAR_CONFIG_DIR": str(tmp_path)})


def _problems(tmp_path: Path, text: str) -> list[str]:
    with pytest.raises(ConfigError) as caught:
        _load(tmp_path, text)
    problems = list(caught.value.problems)
    assert problems
    assert all(problem.startswith(f"{RETRIEVAL_FILE}：") for problem in problems)
    return problems


def test_missing_keys_default_to_the_old_behaviour(tmp_path: Path) -> None:
    config = _load(tmp_path, BEFORE)

    assert (config.vector_weight, config.text_weight, config.text_match) == (
        Decimal(1),
        Decimal(1),
        TextMatch.ALL,
    )
    assert config == _load(tmp_path, WITH_LEGS)


def test_real_config_writes_the_three_keys_as_the_old_behaviour() -> None:
    raw = yaml.safe_load((ROOT / "config" / RETRIEVAL_FILE).read_text(encoding="utf-8"))
    config = load_retrieval_config(REAL_ENV)

    # 權重寫成字串（不是 YAML 的數字），比對方式是 all。
    assert (raw["vector_weight"], raw["text_weight"], raw["text_match"]) == ("1", "1", "all")
    assert type(config.vector_weight) is Decimal
    assert type(config.text_weight) is Decimal
    assert type(config.text_match) is TextMatch
    assert (config.vector_weight, config.text_weight, config.text_match) == (
        Decimal(1),
        Decimal(1),
        TextMatch.ALL,
    )


@pytest.mark.parametrize(
    ("written", "stored"),
    [
        ('"1"', "1"),
        ('"1.0"', "1"),
        ('"10.000"', "10"),
        ('"0.125"', "0.125"),
        ('"2.50"', "2.5"),
        ('"0"', "0"),
        ('"-0"', "0"),
        ('" 0.5 "', "0.5"),
    ],
)
def test_weights_are_stored_without_trailing_zeros(
    tmp_path: Path, written: str, stored: str
) -> None:
    config = _load(tmp_path, BEFORE + f"vector_weight: {written}\n")

    assert str(config.vector_weight) == stored
    assert RetrievalConfig.model_validate(config.model_dump()) == config


@pytest.mark.parametrize("field", ["vector_weight", "text_weight"])
@pytest.mark.parametrize(
    "value",
    [
        "0.5",  # YAML 的浮點數
        "1",  # YAML 的整數
        "true",  # 布林
        '"-0.1"',
        '"10.001"',
        '"11"',
        '"0.0001"',  # 超過 3 位小數
        '"NaN"',
        '"Infinity"',
        '"abc"',
        '""',
        "null",
    ],
)
def test_each_bad_weight_is_rejected_at_load(tmp_path: Path, field: str, value: str) -> None:
    problems = _problems(tmp_path, BEFORE + f"{field}: {value}\n")

    assert any(problem.startswith(f"{RETRIEVAL_FILE}：{field}：") for problem in problems), problems


@pytest.mark.parametrize(
    ("vector", "text"), [('"0"', '"0"'), ('"0.000"', '"0"'), ('"-0"', '"0.0"')]
)
def test_both_weights_zero_is_rejected(tmp_path: Path, vector: str, text: str) -> None:
    problems = _problems(tmp_path, BEFORE + f"vector_weight: {vector}\ntext_weight: {text}\n")

    assert problems == [
        f"{RETRIEVAL_FILE}：（最上層）：vector_weight 與 text_weight 不能都是 0（至少要留一條腿）"
    ]


@pytest.mark.parametrize(("vector", "text"), [('"0"', '"1"'), ('"1"', '"0"')])
def test_one_weight_zero_is_allowed(tmp_path: Path, vector: str, text: str) -> None:
    config = _load(tmp_path, BEFORE + f"vector_weight: {vector}\ntext_weight: {text}\n")

    assert {config.vector_weight, config.text_weight} == {Decimal(0), Decimal(1)}


@pytest.mark.parametrize("value", ["ALL", "Any", "some", "true", "1", '""', "null", "[any]"])
def test_bad_text_match_is_rejected_at_load(tmp_path: Path, value: str) -> None:
    problems = _problems(tmp_path, BEFORE + f"text_match: {value}\n")

    assert any(problem.startswith(f"{RETRIEVAL_FILE}：text_match：") for problem in problems)


def test_text_match_any_loads_as_the_enum(tmp_path: Path) -> None:
    assert _load(tmp_path, BEFORE + "text_match: any\n").text_match is TextMatch.ANY


def test_python_floats_are_rejected_even_outside_yaml() -> None:
    base = RetrievalConfig.model_validate(
        yaml.safe_load(BEFORE) | {"vector_weight": Decimal("0.5")}
    )
    assert base.vector_weight == Decimal("0.5")
    with pytest.raises(ValueError, match="權重要寫成字串"):
        RetrievalConfig.model_validate(yaml.safe_load(BEFORE) | {"vector_weight": 0.5})
