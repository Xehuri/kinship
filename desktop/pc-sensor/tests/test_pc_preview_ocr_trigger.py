# -*- coding: utf-8 -*-
"""OCR 触发条件可配置（契约 §1）：配置归一化、七步判定、ocr_skip 文案与状态字段。"""

import json

from pc_sensor.preview.service import (
    DEFAULT_PREVIEW_CONFIG,
    MIN_UIA_CHARS,
    OCR_FORCE_PROCESS_LIMIT,
    OCR_MIN_CHARS_MAX,
    OCR_MIN_INTERVAL_SECONDS,
    OCR_MIN_LINES_MAX,
    PreviewService,
    frame_summary,
)
from test_pc_preview_fakes import (
    FakeCapturer,
    FakeOcrChain,
    FakeUia,
    make_service,
    solid_image,
)

WHITE = (255, 255, 255)
GRAY = (128, 128, 128)

# 默认触发配置（契约 §1.1 / §1.4：min_chars=0 不按字符数判断、min_lines=7）
DEFAULT_TRIGGER = {
    "mode": "auto",
    "min_chars": 0,
    "min_lines": 7,
    "force_processes": [],
}


def _service(tmp_path, **overrides) -> PreviewService:
    """构造可重复抓屏的服务（默认一直抓到白图）。"""
    overrides.setdefault("capturer", FakeCapturer(repeat=solid_image(WHITE)))
    return make_service(tmp_path, **overrides)


def _rate_limit_reason() -> str:
    """契约 §1.3 的限流文案（秒数取实际常量）。"""
    return f"OCR 限流：距上次识别不足 {OCR_MIN_INTERVAL_SECONDS:g} 秒，本帧跳过"


# ============================================================
# 配置：默认值 / patch / 边界 / 非法值
# ============================================================


def test_trigger_config_defaults(tmp_path):
    """四项触发配置有默认值，且缺省时不缺键。"""
    service = _service(tmp_path)
    config = service.config

    assert config["ocr_trigger_mode"] == "auto"
    assert config["ocr_min_chars"] == 0
    assert config["ocr_min_lines"] == 7
    assert config["ocr_force_processes"] == []
    assert DEFAULT_PREVIEW_CONFIG["ocr_min_chars"] == MIN_UIA_CHARS == 0
    assert DEFAULT_PREVIEW_CONFIG["ocr_min_lines"] == 7
    assert {
        "ocr_trigger_mode",
        "ocr_min_chars",
        "ocr_min_lines",
        "ocr_force_processes",
    } <= set(DEFAULT_PREVIEW_CONFIG)


def test_old_config_file_gets_trigger_defaults(tmp_path):
    """旧版 preview_config.json 没有四个新键时自动补默认值。"""
    path = tmp_path / "preview_config.json"
    path.write_text(
        json.dumps({"interval_seconds": 20, "ocr_engine": "tesseract"}),
        encoding="utf-8",
    )

    service = PreviewService(str(path))

    assert service.config["ocr_trigger_mode"] == "auto"
    assert service.config["ocr_min_chars"] == 0
    assert service.config["ocr_min_lines"] == 7
    assert service.config["ocr_force_processes"] == []


def test_config_patch_accepts_four_keys_and_persists(tmp_path):
    """preview.config.set 的 patch 接受四个键，归一化后落盘。"""
    service = _service(tmp_path)

    updated = service.update_config(
        {
            "ocr_trigger_mode": "  ALWAYS ",
            "ocr_min_chars": 120,
            "ocr_min_lines": 3,
            "ocr_force_processes": [" Chrome.EXE ", "chrome.exe", "", "Code.exe"],
        }
    )

    assert updated["ocr_trigger_mode"] == "always"
    assert updated["ocr_min_chars"] == 120
    assert updated["ocr_min_lines"] == 3
    assert updated["ocr_force_processes"] == ["chrome.exe", "code.exe"]
    saved = json.loads((tmp_path / "preview_config.json").read_text(encoding="utf-8"))
    assert saved["ocr_trigger_mode"] == "always"
    assert saved["ocr_min_chars"] == 120
    assert saved["ocr_min_lines"] == 3
    assert saved["ocr_force_processes"] == ["chrome.exe", "code.exe"]


def test_config_patch_clamps_boundaries(tmp_path):
    """char / line 门槛夹紧到 0..4000 / 0..400。"""
    service = _service(tmp_path)

    low = service.update_config({"ocr_min_chars": -10, "ocr_min_lines": -1})
    assert low["ocr_min_chars"] == 0
    assert low["ocr_min_lines"] == 0

    high = service.update_config(
        {"ocr_min_chars": OCR_MIN_CHARS_MAX + 9999, "ocr_min_lines": OCR_MIN_LINES_MAX + 9999}
    )
    assert high["ocr_min_chars"] == OCR_MIN_CHARS_MAX
    assert high["ocr_min_lines"] == OCR_MIN_LINES_MAX

    exact = service.update_config(
        {"ocr_min_chars": OCR_MIN_CHARS_MAX, "ocr_min_lines": OCR_MIN_LINES_MAX}
    )
    assert exact["ocr_min_chars"] == 4000
    assert exact["ocr_min_lines"] == 400


def test_config_patch_invalid_values_fall_back_to_default(tmp_path):
    """非法值回退默认：未知模式 / 非数字阈值 / 非列表进程名单。"""
    service = _service(tmp_path)

    updated = service.update_config(
        {
            "ocr_trigger_mode": "sometimes",
            "ocr_min_chars": "很多字",
            "ocr_min_lines": None,
            "ocr_force_processes": "chrome.exe",
        }
    )

    assert updated["ocr_trigger_mode"] == "auto"
    assert updated["ocr_min_chars"] == 0
    assert updated["ocr_min_lines"] == 7
    assert updated["ocr_force_processes"] == []


def test_force_process_list_is_trimmed_lowercased_deduped_and_capped(tmp_path):
    """强制进程名单：去空白、小写、去重、最多 20 项，非字符串项丢弃。"""
    service = _service(tmp_path)
    raw = [f" P{index}.EXE " for index in range(30)]
    raw.insert(0, "chrome.exe")
    raw.insert(1, " Chrome.exe")
    raw.append(123)
    raw.append("")

    updated = service.update_config({"ocr_force_processes": raw})

    names = updated["ocr_force_processes"]
    assert len(names) == OCR_FORCE_PROCESS_LIMIT == 20
    assert names[0] == "chrome.exe"
    assert names[1] == "p0.exe"
    assert all(name == name.strip().lower() for name in names)
    assert len(set(names)) == len(names)
    assert all(isinstance(name, str) for name in names)


# ============================================================
# _should_ocr 七步顺序（契约 §1.2）
# ============================================================


def test_should_ocr_always_mode_wins(tmp_path):
    """第 1 步：always 模式即使树文本很丰富也跑 OCR。"""
    service = _service(tmp_path)
    service.update_config({"ocr_trigger_mode": "always", "ocr_min_chars": 4000})

    assert service._should_ocr("chrome.exe", "界面文本" * 100, object(), service.config)


def test_should_ocr_force_process_and_terminal(tmp_path):
    """第 2 步：强制进程名单（basename、不区分大小写）与内置终端名单都跑 OCR。"""
    service = _service(tmp_path)
    rich_text = "界面文本" * 100
    # 关掉行数门槛，单独验证第 2 步（默认门槛是 7 行）
    service.update_config({"ocr_min_lines": 0, "ocr_force_processes": ["notepad.exe"]})

    assert service._should_ocr(
        r"C:\Windows\System32\NOTEPAD.EXE", rich_text, object(), service.config
    )
    assert service._should_ocr("windowsterminal.exe", rich_text, object(), service.config)
    assert not service._should_ocr("chrome.exe", rich_text, object(), service.config)


def test_should_ocr_empty_text_runs(tmp_path):
    """第 3 步：树文本为空时跑 OCR（哪怕快照存在）。"""
    service = _service(tmp_path)

    assert service._should_ocr("chrome.exe", "", object(), service.config)


def test_should_ocr_missing_snapshot_runs(tmp_path):
    """第 4 步：读不到树（snapshot is None）时跑 OCR，即使文本字符数已够。"""
    service = _service(tmp_path)

    assert service._should_ocr("chrome.exe", "字" * 200, None, service.config)


def test_should_ocr_char_threshold(tmp_path):
    """第 5 步：字符数低于 ocr_min_chars 跑 OCR，达到门槛则跳过。"""
    service = _service(tmp_path)
    service.update_config({"ocr_min_chars": 10, "ocr_min_lines": 0})

    assert service._should_ocr("chrome.exe", "字" * 9, object(), service.config)
    assert not service._should_ocr("chrome.exe", "字" * 10, object(), service.config)


def test_should_ocr_line_threshold(tmp_path):
    """第 6 步：非空行数低于 ocr_min_lines 跑 OCR（按 normalize_text 后的行数算）。"""
    service = _service(tmp_path)
    # 关掉字符门槛，只看行数
    service.update_config({"ocr_min_chars": 0, "ocr_min_lines": 3})

    two_lines = "第一行内容\n第二行内容"
    assert service._should_ocr("chrome.exe", two_lines, object(), service.config)
    # 空行不计入行数
    with_blank = "第一行内容\n\n\n第二行内容"
    assert service._should_ocr("chrome.exe", with_blank, object(), service.config)
    three_lines = "第一行内容\n第二行内容\n第三行内容"
    assert not service._should_ocr("chrome.exe", three_lines, object(), service.config)


def test_should_ocr_skips_when_text_is_enough(tmp_path):
    """第 7 步：字符数与行数都达标时跳过 OCR。"""
    service = _service(tmp_path)
    service.update_config({"ocr_min_chars": 5, "ocr_min_lines": 2})
    text = "第一行够长\n第二行够长"

    assert not service._should_ocr("chrome.exe", text, object(), service.config)


def test_should_ocr_uses_current_config_when_omitted(tmp_path):
    """不传 config 时读当前配置（便于旧调用方过渡）。"""
    service = _service(tmp_path)
    service.update_config({"ocr_trigger_mode": "always"})

    assert service._should_ocr("chrome.exe", "字" * 200, object()) is True


# ============================================================
# 采集路径：ocr_skip 文案两种变体 + 限流
# ============================================================


def test_capture_skip_reason_without_line_gate(tmp_path):
    """min_lines=0：文案省略行数与行数门槛。"""
    text = "字" * 100
    ocr = FakeOcrChain()
    service = _service(tmp_path, uia=FakeUia(text=text), ocr_chain=ocr)
    # 默认门槛是 0 字 / 7 行；这里显式给出字符门槛并关掉行数门槛
    service.update_config({"ocr_min_chars": 40, "ocr_min_lines": 0})

    assert service.capture_once("manual") is True

    assert ocr.calls == 0
    frame = service.frames(1)["frames"][0]
    assert frame["ocr_skip"] == f"文本已够用：{len(text)} 字（门槛 40 字）"
    assert service.history()["frames"][0]["ocr_skip"] == frame["ocr_skip"]


def test_capture_skip_reason_with_line_gate(tmp_path):
    """min_lines>0：文案同时给字符数与行数门槛。"""
    text = "\n".join("行" * 5 for _ in range(9))
    ocr = FakeOcrChain()
    service = _service(tmp_path, uia=FakeUia(text=text), ocr_chain=ocr)
    service.update_config({"ocr_min_chars": 0, "ocr_min_lines": 5})

    assert service.capture_once("manual") is True

    assert ocr.calls == 0
    frame = service.frames(1)["frames"][0]
    assert (
        frame["ocr_skip"]
        == f"文本已够用：{len(text)} 字 / 9 行（门槛 0 字 / 5 行）"
    )


def test_capture_skip_reason_when_rate_limited(tmp_path):
    """8 秒限流：第二帧记录限流文案，且没有 OCR 结果。"""
    ocr = FakeOcrChain(text="短")
    capturer = FakeCapturer([solid_image(WHITE), solid_image(GRAY)])
    service = make_service(
        tmp_path, capturer=capturer, uia=FakeUia(text="短"), ocr_chain=ocr
    )

    assert service.capture_once("manual") is True
    assert ocr.calls == 1
    assert service.frames(1)["frames"][0]["ocr_skip"] == ""

    assert service.capture_once("manual") is True

    frame = service.frames(1)["frames"][0]
    assert ocr.calls == 1
    assert frame["ocr"] is None
    assert frame["ocr_skip"] == _rate_limit_reason()
    assert service.history()["frames"][0]["ocr_skip"] == _rate_limit_reason()


def test_capture_ocr_skip_empty_when_ocr_ran(tmp_path):
    """OCR 真的跑了：ocr_skip 为空串（识别不到字也不写原因）。"""
    ocr = FakeOcrChain(text="屏幕上的正文")
    service = _service(tmp_path, uia=FakeUia(text="短"), ocr_chain=ocr)

    assert service.capture_once("manual") is True

    frame = service.frames(1)["frames"][0]
    assert ocr.calls == 1
    assert frame["ocr_skip"] == ""

    no_text = _service(tmp_path / "empty", uia=FakeUia(text="短"), ocr_chain=FakeOcrChain(text=""))
    assert no_text.capture_once("manual") is True
    assert no_text.frames(1)["frames"][0]["ocr"] is not None
    assert no_text.frames(1)["frames"][0]["ocr_skip"] == ""


def test_capture_ocr_skip_empty_when_ocr_source_disabled(tmp_path):
    """OCR 源关闭：不判触发、ocr_skip 为空串。"""
    ocr = FakeOcrChain()
    service = _service(tmp_path, uia=FakeUia(text="短"), ocr_chain=ocr)
    service.update_config({"sources": {"ocr": False}})

    assert service.capture_once("manual") is True

    frame = service.frames(1)["frames"][0]
    assert ocr.calls == 0
    assert frame["ocr_skip"] == ""


def test_always_mode_runs_ocr_on_rich_text(tmp_path):
    """always 模式：丰富文本也跑 OCR，文本来源变成 hybrid。"""
    ocr = FakeOcrChain(text="OCR 补充文本")
    service = _service(
        tmp_path, uia=FakeUia(text="界面文本" * 20), ocr_chain=ocr
    )
    service.update_config({"ocr_trigger_mode": "always"})

    assert service.capture_once("manual") is True

    assert ocr.calls == 1
    frame = service.frames(1)["frames"][0]
    assert frame["text_source"] == "hybrid"
    assert "OCR 补充文本" in frame["text"]
    assert frame["ocr_skip"] == ""


def test_force_process_triggers_ocr_on_rich_text(tmp_path):
    """强制进程名单里的应用即使文本丰富也跑 OCR。"""
    ocr = FakeOcrChain(text="记事本正文")
    service = _service(
        tmp_path, uia=FakeUia(app="NOTEPAD.EXE", text="界面文本" * 20), ocr_chain=ocr
    )
    service.update_config({"ocr_force_processes": ["notepad.exe"]})

    assert service.capture_once("manual") is True

    assert ocr.calls == 1
    assert service.frames(1)["frames"][0]["text_source"] == "hybrid"


# ============================================================
# preview.status.ocr.trigger
# ============================================================


def test_status_ocr_trigger_defaults(tmp_path):
    """status.ocr.trigger 透出默认触发配置（snake_case）。"""
    service = _service(tmp_path)

    trigger = service.status()["ocr"]["trigger"]

    assert trigger == DEFAULT_TRIGGER
    assert list(trigger) == ["mode", "min_chars", "min_lines", "force_processes"]


def test_status_ocr_trigger_reflects_patch(tmp_path):
    """patch 之后 status.ocr.trigger 回显归一化后的值。"""
    service = _service(tmp_path)
    service.update_config(
        {
            "ocr_trigger_mode": "always",
            "ocr_min_chars": 120,
            "ocr_min_lines": 5,
            "ocr_force_processes": ["Notepad.exe"],
        }
    )

    assert service.status()["ocr"]["trigger"] == {
        "mode": "always",
        "min_chars": 120,
        "min_lines": 5,
        "force_processes": ["notepad.exe"],
    }


# ============================================================
# preview.history / preview.frame / frame_summary
# ============================================================


def test_history_and_frame_record_carry_ocr_skip(tmp_path):
    """history 摘要与 frame 完整记录都带 ocr_skip 字段。"""
    service = _service(tmp_path, uia=FakeUia(text="字" * 100))
    # 默认 0 字 / 7 行门槛会让单行文本跑 OCR；显式关掉行数门槛来验证跳过文案
    service.update_config({"ocr_min_lines": 0})
    assert service.capture_once("manual") is True

    summary = service.history()["frames"][0]
    frame_id = summary["id"]
    record = service.frame(frame_id)

    assert list(summary)[-1] == "ocr_skip"
    assert summary["ocr_skip"].startswith("文本已够用：100 字")
    assert record["ocr_skip"] == summary["ocr_skip"]


def test_frame_summary_ocr_skip_defaults_to_empty_string():
    """旧帧没有 ocr_skip 字段时摘要按空串处理。"""
    summary = frame_summary({})

    assert summary["ocr_skip"] == ""
    assert list(summary)[-1] == "ocr_skip"
