"""v2.39：``docs/EVENT_MATRIX.md`` 的漂移闸（生成器 + 三方一致 + 反向对照）。

四件事，任何一条失守都等于"矩阵又不是真的单一事实源了"：

1. ``tools/gen_event_matrix.py --check`` 必须在当前仓库返回 0；
2. ``EVENT_LEVELS`` / ``data/phrases.json`` / 人工列三方的 **id 集合**逐一对齐；
3. **反向对照**：对内存里的生成结果做变异（改冷却 / 删一行），比对函数必须判红，
   且**绝不写盘**（用变异前后的目标文件字节比对证明）；
4. AUTO 标记必须成对，AUTO 区块之外的**人工内容**在重新生成后原样保留
   （用临时目录跑 CLI，不覆盖真文件）。
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

PLUGIN_DIR = Path(__file__).resolve().parents[1]
TOOL_PATH = PLUGIN_DIR / "tools" / "gen_event_matrix.py"
TARGET = PLUGIN_DIR / "docs" / "EVENT_MATRIX.md"


def _load_tool():
    spec = importlib.util.spec_from_file_location("gen_event_matrix", TOOL_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses 在 exec 期间会按 ``cls.__module__`` 回查 sys.modules；必须先进表。
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


GEN = _load_tool()


def _run_tool(*args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, str(TOOL_PATH), *args],
        cwd=PLUGIN_DIR,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=False,
    )


def test_check_mode_passes_on_the_committed_matrix():
    """生成器 --check 与磁盘文件逐字节一致（漂移就说明有人手改了 AUTO 区）。"""
    result = _run_tool("--check")
    assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"


def test_committed_matrix_is_utf8_without_bom_and_lf():
    """磁盘文件必须是 UTF-8 无 BOM、LF、结尾恰好一个换行（--check 的硬前提）。"""
    raw = TARGET.read_bytes()
    assert GEN.check_file_encoding(raw) == [], f"编码不规范：{GEN.check_file_encoding(raw)}"
    raw.decode("utf-8")


def test_code_phrases_and_manual_cover_the_same_event_ids():
    """三方 id 集合必须完全相同；缺一个 / 多一个都报出具体 id。"""
    code = GEN.load_code_constants(PLUGIN_DIR)
    code_ids = set(code["EVENT_LEVELS"])
    phrase_ids = set(GEN.load_phrase_ids(PLUGIN_DIR))
    manual = GEN.load_manual(PLUGIN_DIR)
    manual_ids = {row.event_id for row in manual.rows}

    assert len(code_ids) == 35, f"EVENT_LEVELS 应为 35 个事件，实际 {len(code_ids)}：{sorted(code_ids)}"

    extra = phrase_ids - code_ids
    missing = code_ids - phrase_ids
    assert not extra, f"phrases.json 多出这些事件 id：{sorted(extra)}"
    assert not missing, f"phrases.json 缺这些事件 id：{sorted(missing)}"

    extra_manual = manual_ids - code_ids
    missing_manual = code_ids - manual_ids
    assert not extra_manual, f"人工列多出这些事件 id：{sorted(extra_manual)}"
    assert not missing_manual, f"人工列缺这些事件 id：{sorted(missing_manual)}"

    level_mismatch = {
        row.event_id: (row.level, code["EVENT_LEVELS"][row.event_id])
        for row in manual.rows
        if row.level != code["EVENT_LEVELS"][row.event_id]
    }
    assert level_mismatch == {}, f"人工列的档位与代码不一致（人工 / 代码）：{level_mismatch}"


def test_reverse_control_flags_mutated_cooldown_and_deleted_row():
    """对内存里的生成结果做变异，比对函数必须有牙；全程不写盘。

    ⛔ 不许写死具体冷却值（2026-11-10 变异 8.0→9.0 时该用例自挂过）：
    「同类冷却」列按表头动态定位，数值按 ``float() + 1.0`` 算。
    """
    matrix = GEN.collect(PLUGIN_DIR)
    generated = GEN.render(matrix, generated_at="2026-11-10 23:00")
    before = TARGET.read_bytes()

    header = next(
        (line for line in generated.splitlines() if "事件 id" in line and "同类冷却" in line),
        None,
    )
    if header is None:
        pytest.fail("表结构变了：找不到含「事件 id / 同类冷却」的表头")
    header_cells = header.split("|")
    try:
        id_index = next(index for index, cell in enumerate(header_cells) if cell.strip() == "事件 id")
        cooldown_index = next(index for index, cell in enumerate(header_cells) if cell.strip() == "同类冷却")
    except StopIteration:
        pytest.fail(f"表结构变了：表头缺少「事件 id」或「同类冷却」列：{header}")

    row = next(
        (
            line
            for line in generated.splitlines(keepends=True)
            if len(line.split("|")) == len(header_cells) and line.split("|")[id_index].strip() == "`you_hit`"
        ),
        None,
    )
    if row is None:
        pytest.fail("表结构变了：找不到 `you_hit` 的表格行")
    row_cells = row.split("|")
    old_value = row_cells[cooldown_index].strip()
    try:
        new_value = f"{float(old_value) + 1.0:.1f}"
    except ValueError:
        pytest.fail(f"表结构变了：「同类冷却」列不是数字：{old_value!r}")
    row_cells[cooldown_index] = f" {new_value} "
    mutated = generated.replace(row, "|".join(row_cells), 1)
    assert mutated != generated, "把「同类冷却」按 float + 1.0 变异后，生成结果没有变化"

    report = GEN.compare_documents(generated, mutated)
    rendered_report = "\n".join(report)
    assert report, f"冷却 {old_value} → {new_value} 必须被判成漂移"
    assert old_value in rendered_report and new_value in rendered_report, rendered_report
    assert "you_hit" in rendered_report, rendered_report

    removed_row = next((line for line in generated.splitlines(keepends=True) if "`you_hit`" in line), None)
    assert removed_row is not None, "生成结果里没有 you_hit 行"
    without_row = generated.replace(removed_row, "", 1)
    report = GEN.compare_documents(generated, without_row)
    assert report, "删掉 you_hit 行必须被判成漂移"
    assert "you_hit" in "\n".join(report)

    assert TARGET.read_bytes() == before, "反向对照只许在内存里做，不许写盘"


def test_auto_markers_are_paired_and_outside_content_survives_regeneration(tmp_path):
    """AUTO 标记成对；前后手写内容在重新生成后仍在（临时文件，不碰真文件）。"""
    target = tmp_path / "EVENT_MATRIX.md"
    first = _run_tool("--out", str(target))
    assert first.returncode == 0, f"stdout={first.stdout}\nstderr={first.stderr}"

    original = target.read_text(encoding="utf-8")
    assert original.count(GEN.AUTO_BEGIN) == 1
    assert original.count(GEN.AUTO_END) == 1
    assert original.index(GEN.AUTO_BEGIN) < original.index(GEN.AUTO_END)

    preamble = "> 人工前言：这段必须保留。\n\n"
    appendix = "\n## 人工附录\n\n这段也必须保留。\n"
    target.write_bytes((preamble + original + appendix).encode("utf-8"))

    second = _run_tool("--out", str(target))
    assert second.returncode == 0, f"stdout={second.stdout}\nstderr={second.stderr}"

    regenerated = target.read_text(encoding="utf-8")
    assert regenerated.count(GEN.AUTO_BEGIN) == 1
    assert regenerated.count(GEN.AUTO_END) == 1
    assert regenerated.startswith(preamble), "AUTO 之前的人工前言被吞掉了"
    assert "## 人工附录" in regenerated and "这段也必须保留。" in regenerated, "AUTO 之后的人工附录被吞掉了"
    assert regenerated.index(GEN.AUTO_BEGIN) < regenerated.index(GEN.AUTO_END)
