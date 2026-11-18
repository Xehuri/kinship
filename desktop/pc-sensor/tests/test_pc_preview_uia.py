# -*- coding: utf-8 -*-
"""预览 UIA 读取：假桥接下的文本装配、上限、超时隔离、序列化与平台降级。

本机是 Linux（无 Windows），所有用例只用鸭子类型的假桥接，不依赖真实
UI Automation；真实 Windows 行为由 ``WindowsUiaBridge`` 在 win32 上承担。
"""

import hashlib
import os
import subprocess
import sys
import threading
import time

import pytest

from pc_sensor.preview import uia
from pc_sensor.preview.uia import (
    UIA_TEXT_MAX_CHARS,
    UiaNode,
    UiaReader,
    UiaSnapshot,
    WindowsUiaBridge,
)

PC_SENSOR_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SNAPSHOT_DICT_KEYS = {
    "app",
    "title",
    "url",
    "hwnd",
    "window_rect",
    "elements",
    "chars",
    "truncated",
    "elapsed_ms",
    "text_hash",
    "error",
    "text",
    "nodes",
}
NODE_DICT_KEYS = {"role", "name", "value", "rect", "depth"}


def _node(role="", name="", value="", rect=None, depth=0):
    """构造一个符合桥接协议的节点 dict。"""
    return {
        "role": role,
        "name": name,
        "value": value,
        "rect": rect,
        "depth": depth,
    }


class _FakeBridge:
    """鸭子类型假桥接：可配置节点树、前台窗口、异常与卡顿。"""

    def __init__(
        self,
        nodes=None,
        foreground=None,
        *,
        error=None,
        block_seconds=0.0,
        block_calls=0,
    ):
        self.nodes = list(nodes or [])
        self.foreground_info = dict(
            foreground
            if foreground is not None
            else {"hwnd": 4242, "process": "demo.exe", "title": "演示窗口"}
        )
        self.error = error
        self.block_seconds = block_seconds
        self.block_calls = block_calls
        self.read_calls = 0
        self.foreground_calls = 0
        self.last_limits = None
        self.last_hwnd = None
        self._lock = threading.Lock()

    def foreground(self):
        """返回配置好的前台窗口信息。"""
        self.foreground_calls += 1
        return dict(self.foreground_info)

    def read_tree(self, hwnd, limits):
        """按配置返回节点树；可模拟单次/多次卡顿与异常。"""
        with self._lock:
            self.read_calls += 1
            call = self.read_calls
            self.last_limits = dict(limits or {})
            self.last_hwnd = hwnd
        if self.block_seconds and call <= self.block_calls:
            time.sleep(self.block_seconds)
        if self.error is not None:
            raise self.error
        return [dict(node) for node in self.nodes]


class _FailingForegroundBridge(_FakeBridge):
    """前台窗口读取直接抛异常的假桥接。"""

    def foreground(self):
        raise RuntimeError("模拟前台窗口探测崩溃")


class _FailingReadTreeBridge(_FakeBridge):
    """读树直接抛异常的假桥接（覆盖 read_tree 内部异常路径）。"""

    def read_tree(self, hwnd, limits):
        raise RuntimeError("模拟读取崩溃")


def test_read_assembles_text_value_first_skips_empty_and_dedupes_adjacent():
    nodes = [
        _node("Window", name="窗口标题", rect=[0, 0, 800, 600], depth=0),
        _node("Text", name="重复行", depth=1),
        _node("Text", name="重复行", depth=1),
        _node("Edit", name="输入框", value="按 value 优先", depth=2),
        _node("Button", name="", value="", depth=2),
        _node("Text", name="", value="", depth=2),
        _node("Link", name="链接", depth=1),
    ]
    bridge = _FakeBridge(nodes)
    reader = UiaReader(bridge)

    snap = reader.read()

    assert snap.error == ""
    assert [node.role for node in snap.nodes] == [
        "Window",
        "Text",
        "Text",
        "Edit",
        "Button",
        "Text",
        "Link",
    ]
    assert snap.text == "窗口标题\n重复行\n按 value 优先\n链接"
    assert snap.chars == len(snap.text)
    assert snap.text_hash == hashlib.sha1(snap.text.encode("utf-8")).hexdigest()[:16]
    assert snap.truncated is False
    assert snap.hwnd == 4242
    assert snap.app == "demo.exe"
    assert snap.title == "演示窗口"
    assert snap.window_rect == (0, 0, 800, 600)
    assert snap.nodes[0].rect == (0, 0, 800, 600)
    assert snap.nodes[3].value == "按 value 优先"
    assert bridge.foreground_calls == 1
    assert bridge.last_hwnd == 4242
    assert bridge.last_limits == {
        "max_elements": 400,
        "max_depth": 12,
        "timeout_ms": 1500,
    }
    assert isinstance(snap.elapsed_ms, int) and snap.elapsed_ms >= 0


def test_empty_tree_returns_empty_text_without_error_and_keeps_available():
    reader = UiaReader(_FakeBridge([]))

    snap = reader.read()

    assert snap.nodes == []
    assert snap.text == ""
    assert snap.text_hash == ""
    assert snap.chars == 0
    assert snap.truncated is False
    assert snap.error == ""
    assert reader.available is True
    assert reader.detail == ""
    assert reader.last_snapshot is snap


def test_reader_state_engine_and_last_snapshot_on_injected_bridge():
    reader = UiaReader(_FakeBridge([]))
    assert reader.name == "uia"
    assert reader.available is True
    assert reader.engine == "uiautomation"
    assert reader.last_snapshot is None
    snap = reader.read()
    assert reader.last_snapshot is snap


def test_read_tree_exception_becomes_chinese_error_and_does_not_raise():
    reader = UiaReader(_FailingReadTreeBridge())

    snap = reader.read()

    assert "UIA 读取失败" in snap.error
    assert "模拟读取崩溃" in snap.error
    assert snap.nodes == []
    assert snap.text == ""
    assert reader.available is True  # 一次失败不改变可用语义
    assert "最近一次读取失败" in reader.detail


def test_foreground_exception_becomes_chinese_error_and_does_not_raise():
    reader = UiaReader(_FailingForegroundBridge())

    snap = reader.read()

    assert "UIA 读取失败" in snap.error
    assert "模拟前台窗口探测崩溃" in snap.error
    assert snap.nodes == []


def test_timeout_returns_empty_snapshot_marks_isolation_and_rebuilds_worker():
    bridge = _FakeBridge(
        [_node("Text", name="超时后恢复", depth=0)],
        block_seconds=0.5,
        block_calls=1,
    )
    reader = UiaReader(bridge, timeout_ms=100)

    first = reader.read()

    assert first.error == "UIA 读取超时（100 ms）"
    assert first.nodes == []
    assert first.text == ""
    assert first.text_hash == ""
    assert "超时" in reader.detail
    assert "已隔离第 1 次" in reader.detail

    second = reader.read()

    assert second.error == ""
    assert second.text == "超时后恢复"
    assert bridge.read_calls == 2  # 第二次读取确实重走了 worker
    assert reader.detail == ""
    assert reader.last_snapshot is second


def test_repeated_timeouts_increment_isolation_count():
    bridge = _FakeBridge(
        [_node("Text", name="仍在卡", depth=0)],
        block_seconds=0.4,
        block_calls=2,
    )
    reader = UiaReader(bridge, timeout_ms=80)

    assert reader.read().error == "UIA 读取超时（80 ms）"
    assert "已隔离第 1 次" in reader.detail
    assert reader.read().error == "UIA 读取超时（80 ms）"
    assert "已隔离第 2 次" in reader.detail


def test_max_elements_truncates_and_sets_truncated():
    nodes = [_node("Text", name=f"行{index}", depth=index) for index in range(5)]
    reader = UiaReader(_FakeBridge(nodes), max_elements=3)

    snap = reader.read()

    assert [node.name for node in snap.nodes] == ["行0", "行1", "行2"]
    assert snap.text == "行0\n行1\n行2"
    assert len(snap.nodes) == 3
    assert snap.truncated is True


def test_max_depth_truncates_and_sets_truncated():
    nodes = [_node("Text", name=f"层{index}", depth=index) for index in range(5)]
    reader = UiaReader(_FakeBridge(nodes), max_depth=2)

    snap = reader.read()

    assert [node.depth for node in snap.nodes] == [0, 1, 2]
    assert snap.truncated is True


def test_max_depth_zero_keeps_root_only():
    nodes = [_node("Text", name=f"层{index}", depth=index) for index in range(3)]
    reader = UiaReader(_FakeBridge(nodes), max_depth=0)

    snap = reader.read()

    assert len(snap.nodes) == 1
    assert snap.truncated is True


def test_text_limit_truncates_at_4000_chars_and_hashes_final_text():
    lines = ["甲" * 1400, "乙" * 1400, "丙" * 1400]
    nodes = [_node("Text", name=line, depth=index) for index, line in enumerate(lines)]
    reader = UiaReader(_FakeBridge(nodes))

    snap = reader.read()

    expected = "\n".join(lines)
    assert len(expected) > UIA_TEXT_MAX_CHARS
    assert snap.text == expected[:UIA_TEXT_MAX_CHARS]
    assert snap.chars == UIA_TEXT_MAX_CHARS
    assert snap.truncated is True
    assert snap.text_hash == hashlib.sha1(
        snap.text.encode("utf-8")
    ).hexdigest()[:16]


def test_rect_list_is_converted_and_invalid_rects_become_none():
    nodes = [
        _node("Window", name="根", rect=[1, 2, 3, 4], depth=0),
        _node("Text", name="列表矩形", rect=[5, 6, 7, 8], depth=1),
        _node("Text", name="元组矩形", rect=(9, 10, 11, 12), depth=1),
        _node("Text", name="None 矩形", rect=None, depth=1),
        _node("Text", name="长度不对", rect=[1, 2, 3], depth=1),
        _node("Text", name="不可转换", rect=["a", "b", "c", "d"], depth=1),
        _node("Text", name="标量矩形", rect=5, depth=1),
    ]
    reader = UiaReader(_FakeBridge(nodes))

    snap = reader.read()

    rects = {node.name: node.rect for node in snap.nodes}
    assert rects["根"] == (1, 2, 3, 4)
    assert rects["列表矩形"] == (5, 6, 7, 8)
    assert rects["元组矩形"] == (9, 10, 11, 12)
    assert rects["None 矩形"] is None
    assert rects["长度不对"] is None
    assert rects["不可转换"] is None
    assert rects["标量矩形"] is None
    # 根矩形非法时 window_rect 也不得伪造
    assert snap.window_rect == (1, 2, 3, 4)


def test_window_rect_falls_back_to_invalid_root_rect_being_none():
    nodes = [_node("Window", name="根", rect=[1, 2, 3], depth=0)]
    reader = UiaReader(_FakeBridge(nodes))

    snap = reader.read()

    assert snap.window_rect is None


def test_root_metadata_extras_are_used_when_hwnd_is_explicit():
    root = _node("Window", name="根控件", rect=[0, 0, 10, 10], depth=0)
    root.update(
        {
            "process": "extra.exe",
            "title": "来自根节点的标题",
            "window_rect": [5, 5, 20, 20],
        }
    )
    bridge = _FakeBridge([root])
    reader = UiaReader(bridge)

    snap = reader.read(hwnd=777)

    assert bridge.foreground_calls == 0
    assert bridge.last_hwnd == 777
    assert snap.hwnd == 777
    assert snap.app == "extra.exe"
    assert snap.title == "来自根节点的标题"
    assert snap.window_rect == (5, 5, 20, 20)
    # 节点 rect 仍按节点自身数据；window_rect 才来自根节点额外元信息
    assert snap.nodes[0].rect == (0, 0, 10, 10)


def test_supplied_app_and_title_override_bridge_and_root_metadata():
    root = _node("Window", name="根控件", depth=0)
    root.update({"process": "root.exe", "title": "根标题"})
    reader = UiaReader(_FakeBridge([root]))

    snap = reader.read(hwnd=9, app="caller.exe", title="调用方标题")

    assert snap.app == "caller.exe"
    assert snap.title == "调用方标题"


def test_url_heuristic_prefers_document_value():
    nodes = [
        _node("Window", name="浏览器", rect=[0, 0, 100, 100], depth=0),
        _node("Document", name="页面", value="https://example.com/page", depth=1),
    ]
    snap = UiaReader(_FakeBridge(nodes)).read()
    assert snap.url == "https://example.com/page"


def test_url_heuristic_falls_back_to_address_bar_edit():
    nodes = [
        _node("Window", name="浏览器", depth=0),
        {
            "role": "Edit",
            "name": "",
            "value": "https://example.org/search?q=1",
            "rect": None,
            "depth": 1,
            "automation_id": "AddressAndSearchBar",
        },
    ]
    snap = UiaReader(_FakeBridge(nodes)).read()
    assert snap.url == "https://example.org/search?q=1"


def test_url_heuristic_ignores_ordinary_edits_and_non_urls():
    nodes = [
        _node("Window", name="窗口", depth=0),
        _node("Edit", name="备注", value="https://example.com/", depth=1),
        _node("Document", name="文档", value="不是网址的正文", depth=1),
    ]
    snap = UiaReader(_FakeBridge(nodes)).read()
    assert snap.url == ""


def test_snapshot_dict_has_contract_fields_and_limits_nodes():
    reader = UiaReader(_FakeBridge([]))
    snap = UiaSnapshot(
        app="demo.exe",
        title="标题",
        url="https://example.com",
        hwnd=66,
        window_rect=(0, 0, 100, 50),
        nodes=[
            UiaNode(role="Window", name="根", value="", rect=(0, 0, 100, 50)),
            UiaNode(role="Text", name="第一行", value="", rect=None, depth=1),
            UiaNode(role="Edit", name="", value="第二行", rect=(1, 2, 3, 4), depth=2),
        ],
        text="根\n第一行\n第二行",
        text_hash="abc123",
        chars=9,
        truncated=False,
        elapsed_ms=12,
        error="",
    )

    payload = reader.snapshot_dict(snap)
    assert set(payload) == SNAPSHOT_DICT_KEYS
    assert payload["elements"] == 3
    assert payload["window_rect"] == [0, 0, 100, 50]
    assert len(payload["nodes"]) == 3
    assert payload["nodes"][1]["rect"] is None
    assert payload["nodes"][2]["rect"] == [1, 2, 3, 4]
    for node_payload in payload["nodes"]:
        assert set(node_payload) == NODE_DICT_KEYS

    limited = reader.snapshot_dict(snap, nodes_limit=2)
    assert limited["elements"] == 3  # 计数始终是全量节点
    assert len(limited["nodes"]) == 2
    assert limited["nodes"][0]["role"] == "Window"
    assert limited["nodes"][1]["name"] == "第一行"

    assert reader.snapshot_dict(snap, nodes_limit=0)["nodes"] == payload["nodes"]


def test_snapshot_dict_of_failed_snapshot_keeps_empty_shape():
    reader = UiaReader(_FakeBridge([]))
    payload = reader.snapshot_dict(UiaSnapshot(error="坏了", hwnd=7))
    assert set(payload) == SNAPSHOT_DICT_KEYS
    assert payload["elements"] == 0
    assert payload["nodes"] == []
    assert payload["window_rect"] is None
    assert payload["error"] == "坏了"


def test_probe_returns_normalized_foreground_info():
    bridge = _FakeBridge(foreground={"hwnd": "9", "process": "x.exe", "title": "窗口"})
    reader = UiaReader(bridge)

    assert reader.probe() == {"hwnd": 9, "process": "x.exe", "title": "窗口"}
    assert bridge.foreground_calls == 1


def test_probe_returns_empty_dict_on_exception_or_missing_window():
    assert UiaReader(_FailingForegroundBridge()).probe() == {}
    assert UiaReader(_FakeBridge(foreground={})).probe() == {}
    assert UiaReader(_FakeBridge(foreground={"hwnd": 0})).probe() == {}


def test_read_without_foreground_window_reports_error_without_raising():
    reader = UiaReader(_FakeBridge([], foreground={}))

    snap = reader.read()

    assert snap.text == ""
    assert "UIA 读取失败" in snap.error
    assert "未读到前台窗口" in snap.error
    assert "未读到前台窗口" in reader.detail


@pytest.mark.skipif(sys.platform == "win32", reason="非 Windows 平台的降级断言")
def test_default_reader_off_windows_is_unavailable_with_chinese_detail():
    reader = UiaReader()

    assert reader.available is False
    assert reader.engine == ""
    assert reader.detail == "UI Automation 仅 Windows 支持"
    assert reader.probe() == {}

    snap = reader.read()

    assert snap.nodes == []
    assert snap.text == ""
    assert snap.hwnd == 0
    assert snap.error == "UI Automation 仅 Windows 支持"
    assert reader.last_snapshot is snap
    assert reader.available is False


@pytest.mark.skipif(sys.platform == "win32", reason="非 Windows 断言")
def test_windows_bridge_is_inert_off_windows_and_imports_nothing():
    bridge = WindowsUiaBridge()

    assert bridge.available is False
    assert bridge.foreground() == {}
    assert bridge.read_tree(123, {}) == []
    assert "uiautomation" not in sys.modules
    assert "comtypes" not in sys.modules


def test_importing_module_does_not_import_uiautomation_or_comtypes():
    assert "uiautomation" not in sys.modules
    assert "comtypes" not in sys.modules
    # 读取路径在非 Windows 上也不得触发懒导入
    UiaReader().read()
    assert "uiautomation" not in sys.modules
    assert "comtypes" not in sys.modules


def test_read_and_probe_write_nothing_to_stdout(capsys):
    """stdout 是 stdio JSON-RPC 协议行专用：读取/探测不得打印任何内容。"""
    reader = UiaReader(_FakeBridge([_node("Text", name="内容", depth=0)]))

    reader.probe()
    reader.read()
    reader.read()

    captured = capsys.readouterr()
    assert captured.out == ""


@pytest.mark.skipif(sys.platform == "win32", reason="非 Windows 断言")
def test_importing_module_in_fresh_interpreter_is_clean():
    script = (
        "import sys\n"
        "sys.path.insert(0, '.')\n"
        "from pc_sensor.preview import uia\n"
        "assert 'uiautomation' not in sys.modules\n"
        "assert 'comtypes' not in sys.modules\n"
        "reader = uia.UiaReader()\n"
        "assert reader.available is False\n"
        "snapshot = reader.read()\n"
        "assert snapshot.error\n"
        "assert 'uiautomation' not in sys.modules\n"
        "assert 'comtypes' not in sys.modules\n"
        "print('clean')\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=PC_SENSOR_DIR,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "clean"


def test_close_is_idempotent_and_read_after_close_reports_error():
    reader = UiaReader(_FakeBridge([]))

    reader.close()
    reader.close()

    snap = reader.read()

    assert snap.error == "UIA 读取器已关闭"
    assert snap.nodes == []
    assert reader.last_snapshot is snap


def test_reader_limits_are_normalized_to_sane_values():
    reader = UiaReader(
        _FakeBridge([]),
        max_elements=0,
        max_depth=-3,
        timeout_ms=0,
    )
    assert reader.available is True
    # 非法值退回默认值后不应影响读取
    assert reader.read().error == ""
    assert uia.UIA_DEFAULT_MAX_ELEMENTS == 400
    assert uia.UIA_DEFAULT_MAX_DEPTH == 12
    assert uia.UIA_DEFAULT_TIMEOUT_MS == 1500
