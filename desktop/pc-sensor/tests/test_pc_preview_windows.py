# -*- coding: utf-8 -*-
"""顶层窗口枚举（preview.windows）：非 Windows 降级与假实现下的去重 / 过滤。"""

import pytest

from pc_sensor.preview.windows import (
    WINDOWS_LIMIT_MAX,
    WINDOWS_ONLY_DETAIL,
    WindowEnumerator,
)
from test_pc_preview_fakes import FakeWindows, fake_window, make_service


class _FakeEnumerator(WindowEnumerator):
    """Windows 平台上的假枚举器：只覆盖 ctypes 部分，保留去重与 limit 逻辑。"""

    def __init__(self, raw, platform="win32") -> None:
        super().__init__(platform=platform)
        self.raw = list(raw)
        self.calls = 0

    def _enumerate(self):
        self.calls += 1
        return [dict(item) for item in self.raw]


# ============================================================
# 平台判断
# ============================================================


def test_unavailable_on_non_windows():
    """非 Windows 平台：可用性为 False，中文原因，空数组，且不碰 ctypes.windll。"""
    enumerator = WindowEnumerator()

    assert enumerator.available is False
    assert enumerator.detail == WINDOWS_ONLY_DETAIL
    assert enumerator.list() == {
        "available": False,
        "detail": WINDOWS_ONLY_DETAIL,
        "windows": [],
    }


@pytest.mark.parametrize("platform", ["linux", "darwin", "cygwin"])
def test_unavailable_on_explicit_non_windows_platform(platform):
    """显式注入非 Windows 平台标识时不尝试调用 windll。"""
    enumerator = WindowEnumerator(platform=platform)

    assert enumerator.available is False
    assert enumerator.list(50)["windows"] == []


def test_available_on_windows_platform():
    """平台标识为 win32 时可用（不实际枚举，避免在 Linux 上调 windll）。"""
    enumerator = WindowEnumerator(platform="win32")

    assert enumerator.available is True
    assert enumerator.detail == ""


# ============================================================
# 去重 / 过滤 / limit（假枚举器）
# ============================================================


def test_list_dedupes_by_process_and_title():
    """按「进程名（不区分大小写）+ 标题」去重，保留首次出现的顺序。"""
    raw = [
        fake_window(11, "记事本", "notepad.exe", 100),
        fake_window(12, "记事本", "Notepad.EXE", 200),
        fake_window(13, "示例页面", "chrome.exe", 300),
        fake_window(14, "示例页面", "chrome.exe", 301),
    ]
    enumerator = _FakeEnumerator(raw)

    result = enumerator.list()

    assert result["available"] is True
    assert result["detail"] == ""
    assert [item["hwnd"] for item in result["windows"]] == [11, 13]


def test_list_keeps_same_process_with_different_titles():
    """同进程不同标题是两个不同窗口，不能合并。"""
    raw = [
        fake_window(21, "标题 A", "chrome.exe", 300),
        fake_window(22, "标题 B", "chrome.exe", 300),
    ]

    windows = _FakeEnumerator(raw).list()["windows"]

    assert [item["title"] for item in windows] == ["标题 A", "标题 B"]


def test_list_clamps_limit():
    """limit 夹紧到 1..50，且在去重之后截断。"""
    raw = [fake_window(index, f"窗口 {index}", "chrome.exe", index) for index in range(60)]
    enumerator = _FakeEnumerator(raw)

    assert len(enumerator.list()["windows"]) == 20
    assert len(enumerator.list(0)["windows"]) == 1
    assert len(enumerator.list(-3)["windows"]) == 1
    assert len(enumerator.list(999)["windows"]) == WINDOWS_LIMIT_MAX
    assert len(enumerator.list(2)["windows"]) == 2


def test_list_entry_shape():
    """条目字段与顺序固定：hwnd / title / process / pid。"""
    entry = _FakeEnumerator([fake_window(31, "记事本", "notepad.exe", 4242)]).list()[
        "windows"
    ][0]

    assert list(entry) == ["hwnd", "title", "process", "pid"]
    assert entry == {"hwnd": 31, "title": "记事本", "process": "notepad.exe", "pid": 4242}


def test_list_returns_unavailable_when_enumeration_raises(monkeypatch):
    """枚举抛异常时降级为 available=false + 中文原因，不向上抛。"""
    enumerator = WindowEnumerator(platform="win32")

    def _boom():
        raise RuntimeError("EnumWindows 挂了")

    monkeypatch.setattr(enumerator, "_enumerate", _boom)

    result = enumerator.list()

    assert result["available"] is False
    assert result["windows"] == []
    assert "枚举窗口失败" in result["detail"]
    assert "EnumWindows 挂了" in result["detail"]


# ============================================================
# 服务层 preview.windows
# ============================================================


def test_service_windows_passthrough(tmp_path):
    """服务把枚举器结果规整成契约形状，limit 默认 20。"""
    windows = FakeWindows(
        [
            fake_window(41, "记事本", "notepad.exe", 100),
            fake_window(42, "示例页面", "chrome.exe", 200),
        ]
    )
    service = make_service(tmp_path, windows=windows)

    result = service.windows()

    assert set(result) == {"available", "detail", "windows"}
    assert result["available"] is True
    assert result["detail"] == ""
    assert [item["hwnd"] for item in result["windows"]] == [41, 42]
    assert list(result["windows"][0]) == ["hwnd", "title", "process", "pid"]
    assert windows.limits == [20]


def test_service_windows_clamps_limit(tmp_path):
    """服务层 limit 夹紧到 1..50（RPC 参数之外的兜底）。"""
    windows = FakeWindows([fake_window(51, "记事本", "notepad.exe", 100)])
    service = make_service(tmp_path, windows=windows)

    service.windows(0)
    service.windows(-1)
    service.windows(999)
    service.windows("很多")

    assert windows.limits == [1, 1, 50, 20]


def test_service_windows_unavailable_passthrough(tmp_path):
    """非 Windows 的不可用原因原样透出。"""
    windows = FakeWindows(available=False, detail=WINDOWS_ONLY_DETAIL)
    service = make_service(tmp_path, windows=windows)

    assert service.windows() == {
        "available": False,
        "detail": WINDOWS_ONLY_DETAIL,
        "windows": [],
    }


def test_service_windows_failure_degrades(tmp_path):
    """枚举器抛异常时给中文原因与空数组。"""
    service = make_service(tmp_path, windows=FakeWindows(error="枚举炸了"))

    result = service.windows()

    assert result["available"] is False
    assert result["windows"] == []
    assert "窗口枚举失败" in result["detail"]
    assert "枚举炸了" in result["detail"]


def test_service_windows_without_list_method(tmp_path):
    """注入对象没有 list() 时按不可用处理。"""
    service = make_service(tmp_path, windows=object())

    result = service.windows()

    assert result == {"available": False, "detail": "窗口枚举不可用", "windows": []}


def test_service_windows_filters_non_dict_entries(tmp_path):
    """枚举结果里的非对象条目被丢弃，不污染协议输出。"""

    class _MixedWindows(FakeWindows):
        def list(self, limit=20):
            return {
                "available": True,
                "detail": "",
                "windows": [
                    fake_window(61, "记事本", "notepad.exe", 100),
                    "坏数据",
                    None,
                ][: int(limit)],
            }

    service = make_service(tmp_path, windows=_MixedWindows())

    result = service.windows()

    assert [item["hwnd"] for item in result["windows"]] == [61]


def test_service_uses_real_enumerator_by_default(tmp_path):
    """不注入枚举器时用真实实现（本机 Linux 上自动不可用）。"""
    from pc_sensor.preview.service import PreviewService

    service = PreviewService(str(tmp_path / "preview_config.json"))

    result = service.windows()

    assert result["available"] is False
    assert result["windows"] == []
    assert result["detail"]


if __name__ == "__main__":  # pragma: no cover - 手动运行入口
    raise SystemExit(pytest.main([__file__, "-q"]))


def test_service_truncates_provider_output(tmp_path):
    """即使枚举器忽略 limit，服务也按 limit 截断（契约兜底）。"""

    class _VerboseWindows(FakeWindows):
        def list(self, limit=20):
            return {
                "available": True,
                "detail": "",
                "windows": [
                    fake_window(index, f"窗口 {index}", "chrome.exe", index)
                    for index in range(5)
                ],
            }

    service = make_service(tmp_path, windows=_VerboseWindows())

    assert len(service.windows(2)["windows"]) == 2
    assert len(service.windows()["windows"]) == 5
