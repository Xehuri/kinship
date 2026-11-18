# -*- coding: utf-8 -*-
"""Windows UI Automation 结构化文本读取（本地数据预览，仅内存）。

把前台窗口的 UI Automation 树读成结构化节点与纯文本，供数据预览的
``uia`` 数据源使用。节点、文本、hash 全部只在内存中流转，不写文件、不上传。

实现依据：

- ``uia-spec.md``（uiautomation 2.0.29 / comtypes 1.5.0 源码实测规格）；
- ``preview-contract-v2.md`` 第 6 节与「增补 1.3」的字段契约与硬约束。

硬约束（与契约一致）：

- 顶层不 import ``uiautomation`` / ``comtypes``：Linux 上必须能导入本模块并
  跑单元测试，真正读取时才在工作线程里懒导入；
- 每次 ``read()`` 在新建工作线程里执行，调用方 ``join(timeout_ms)``；超时
  返回带中文 error 的空快照并把 worker 标记 stale，下次读取重建；
- 任何内部异常都转成快照的 ``error`` 字符串，绝不向调用方抛出；
- 节点上限 ``max_elements``、深度上限 ``max_depth``、文本上限 4000 字符，
  超限置 ``truncated=True``；
- ``text_hash`` 为最终文本的 sha1 前 16 位，空文本为空串。
"""

import ctypes
import hashlib
import logging
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger("pc_sensor.preview.uia")

# 预览契约：最终文本上限（字符）
UIA_TEXT_MAX_CHARS = 4000
# 单字段（role/name/value）保留上限：防止异常实现塞进 MB 级字符串把
# snapshot_dict 的 JSON 行撑爆（协议单条 JSON 行上限 16 MiB）
UIA_FIELD_MAX_CHARS = 2048
# 默认上限（与 UiaReader 构造参数一致）
UIA_DEFAULT_MAX_ELEMENTS = 400
UIA_DEFAULT_MAX_DEPTH = 12
UIA_DEFAULT_TIMEOUT_MS = 1500
# 非 Windows 平台的可用性原因（契约要求是人能看懂的中文）
UIA_WINDOWS_ONLY_DETAIL = "UI Automation 仅 Windows 支持"
# url 启发式：可接受的 URL 前缀（spec §2 Q5 的 _looks_like_url 清单）
_URL_PREFIXES = (
    "http://",
    "https://",
    "file://",
    "about:",
    "chrome://",
    "edge://",
    "view-source:",
)
# url 启发式：地址栏 / 搜索框控件的 AutomationId 或 Name 关键词
_URL_HINTS = ("address", "url", "omnibox", "地址", "搜索")


@dataclass
class UiaNode:
    """UI Automation 树里的一个节点（字段契约见 preview-contract-v2 §6）。"""

    role: str = ""
    name: str = ""
    value: str = ""
    rect: tuple[int, int, int, int] | None = None
    depth: int = 0


@dataclass
class UiaSnapshot:
    """一次 UIA 读取的结果（失败时 error 非空、其余字段保持空值）。"""

    app: str = ""
    title: str = ""
    url: str = ""
    hwnd: int = 0
    window_rect: tuple[int, int, int, int] | None = None
    nodes: list[UiaNode] = field(default_factory=list)
    text: str = ""
    text_hash: str = ""
    chars: int = 0
    truncated: bool = False
    elapsed_ms: int = 0
    error: str = ""


def _safe_int(value: Any) -> int:
    """尽力把值转成 int，失败返回 0。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _positive(value: Any, default: int) -> int:
    """取正整数配置，非法或非正时退回默认值。"""
    number = _safe_int(value)
    return number if number > 0 else default


def _elapsed_ms(started: float) -> int:
    """自 started（time.monotonic）以来的毫秒数。"""
    return max(0, int(round((time.monotonic() - started) * 1000)))


def _text(value: Any) -> str:
    """把任意字段归一化为去首尾空白、去 NUL、限长的字符串。"""
    if value is None:
        return ""
    text = str(value).replace("\x00", "").strip()
    if len(text) > UIA_FIELD_MAX_CHARS:
        text = text[:UIA_FIELD_MAX_CHARS]
    return text


def _to_rect(value: Any) -> tuple[int, int, int, int] | None:
    """把桥接返回的 [l, t, r, b] / (l, t, r, b) 转成四元组。

    None、长度不为 4、元素无法转 int 时一律返回 None（契约要求非法 rect
    只降级为空，不影响节点本身）。
    """
    if value is None:
        return None
    try:
        items = list(value)
    except TypeError:
        return None
    if len(items) != 4:
        return None
    try:
        left, top, right, bottom = (int(item) for item in items)
    except (TypeError, ValueError):
        return None
    return (left, top, right, bottom)


def _safe(getter: Any, default: Any) -> Any:
    """单字段兜底：COMError / KeyError / 任意异常都退化成默认值。

    spec §6 坑 4/5：``GetChildren`` 与属性 getter 会裸抛 COMError，
    ``ControlTypeName`` 遇到未知类型还会抛 KeyError，所以字段级独立兜底。
    """
    try:
        return getter()
    except Exception:  # noqa: BLE001 - 单字段失败一律退化为默认值
        return default


def _limit_nodes(
    items: list[dict[str, Any]],
    max_elements: int,
    max_depth: int,
) -> tuple[list[dict[str, Any]], bool]:
    """按节点数与深度上限裁剪节点列表，返回 (保留节点, 是否截断)。"""
    kept: list[dict[str, Any]] = []
    truncated = False
    for item in items:
        if _safe_int(item.get("depth")) > max_depth:
            truncated = True
            continue
        if len(kept) >= max_elements:
            truncated = True
            break
        kept.append(item)
    return kept, truncated


def _looks_like_url(text: str) -> bool:
    """判断一段文本是否像 URL（只做前缀与长度判断，不解析）。"""
    if not text or len(text) > 2048:
        return False
    return text.strip().lower().startswith(_URL_PREFIXES)


def _guess_url(items: list[dict[str, Any]]) -> str:
    """从已采集节点里启发式猜 URL（不再发额外 COM 调用）。

    顺序按 spec §2 Q5：优先 Document 控件的 value，其次地址栏类 Edit
    控件的 value；拿不到返回空串，所有失败都不报错。
    """
    for item in items:
        role = _text(item.get("role")).lower()
        if "document" in role:
            value = _text(item.get("value"))
            if _looks_like_url(value):
                return value
    for item in items:
        role = _text(item.get("role")).lower()
        if "edit" not in role:
            continue
        hint = f"{_text(item.get('automation_id'))} {_text(item.get('name'))}".lower()
        value = _text(item.get("value"))
        if any(token in hint for token in _URL_HINTS) and _looks_like_url(value):
            return value
    return ""


def _assemble_text(nodes: list[UiaNode]) -> tuple[str, bool]:
    """按遍历顺序拼文本：value 优先、跳过空串、相邻去重、4000 字符截断。"""
    lines: list[str] = []
    previous = ""
    for node in nodes:
        piece = node.value or node.name
        if not piece or piece == previous:
            continue
        lines.append(piece)
        previous = piece
    text = "\n".join(lines)
    if len(text) > UIA_TEXT_MAX_CHARS:
        return text[:UIA_TEXT_MAX_CHARS], True
    return text, False


def _text_hash(text: str) -> str:
    """final text 的 sha1 前 16 位；空文本返回空串（契约 §3/§4）。"""
    if not text:
        return ""
    return hashlib.sha1(text.encode("utf-8", "surrogatepass")).hexdigest()[:16]


class WindowsUiaBridge:
    """Windows UI Automation 真实现（只在 win32 上被真正使用）。

    鸭子类型接口与测试注入的假桥接一致：

    - ``foreground() -> dict``：轻量前台窗口读取（只走 Win32 ctypes 与
      psutil，不碰 UIA，供 ``probe()`` 使用）；
    - ``read_tree(hwnd, limits) -> list[dict]``：在工作线程里读取整棵窗口树，
      节点 dict 含 ``role/name/value/rect/depth``，另外附带 ``automation_id``
      / ``class_name`` / ``offscreen`` 供 url 启发式与诊断使用；根节点额外
      附带 ``title/process/process_id/window_rect``（窗口元信息）。

    非 Windows 平台可安全导入与构造，所有方法返回空结果，不导入
    uiautomation / comtypes。
    """

    name = "uiautomation"

    def __init__(self) -> None:
        self._auto: Any | None = None
        self._comtypes: Any | None = None
        self._imported_in: threading.Thread | None = None
        self._broken = False
        self.detail = ""

    @property
    def available(self) -> bool:
        """平台与依赖是否可用（依赖导入失败后永久不可用）。"""
        return sys.platform == "win32" and not self._broken

    # ---- 前台窗口（轻量，不走 UIA） ---------------------------------

    def foreground(self) -> dict[str, Any]:
        """读取当前前台窗口的 hwnd / process / title；失败返回 {}。"""
        if sys.platform != "win32":
            return {}
        try:
            user32 = ctypes.windll.user32
            hwnd = int(user32.GetForegroundWindow() or 0)
        except Exception as e:  # noqa: BLE001 - 探测失败只返回空结果
            logger.debug("读取前台窗口句柄失败: %s", e)
            return {}
        if hwnd <= 0:
            return {}
        return self._window_info(hwnd)

    @staticmethod
    def _user32() -> Any:
        """取 user32（只在 win32 路径上调用）。"""
        return ctypes.windll.user32

    def _window_info(self, hwnd: int) -> dict[str, Any]:
        """组装窗口元信息（pid 由 Win32 取，进程名走 psutil）。"""
        pid = self._window_pid(hwnd)
        return {
            "hwnd": int(hwnd),
            "process": self._process_name(pid),
            "title": self._window_title(hwnd),
        }

    def _window_title(self, hwnd: int) -> str:
        """用 Win32 GetWindowTextW 读取窗口标题；失败返回空串。"""
        try:
            user32 = self._user32()
            length = int(user32.GetWindowTextLengthW(hwnd)) + 1
            buffer = ctypes.create_unicode_buffer(length)
            user32.GetWindowTextW(hwnd, buffer, length)
            return str(buffer.value or "")
        except Exception as e:  # noqa: BLE001 - 标题只作展示，失败不报错
            logger.debug("读取窗口标题失败: %s", e)
            return ""

    def _window_pid(self, hwnd: int) -> int:
        """用 Win32 GetWindowThreadProcessId 读取窗口所属进程 ID。"""
        try:
            from ctypes import wintypes

            pid = wintypes.DWORD()
            self._user32().GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            return int(pid.value)
        except Exception as e:  # noqa: BLE001 - 失败返回 0
            logger.debug("读取窗口进程 ID 失败: %s", e)
            return 0

    @staticmethod
    def _process_name(pid: int) -> str:
        """进程 ID -> 进程名（psutil）；失败返回空串。"""
        if pid <= 0:
            return ""
        try:
            import psutil

            return str(psutil.Process(pid).name() or "")
        except Exception as e:  # noqa: BLE001 - 进程已退出/权限不足都忽略
            logger.debug("读取进程名失败: %s", e)
            return ""

    def _window_rect(self, hwnd: int) -> list[int] | None:
        """用 Win32 GetWindowRect 读取窗口矩形；失败返回 None。"""
        try:
            from ctypes import wintypes

            rect = wintypes.RECT()
            if not self._user32().GetWindowRect(hwnd, ctypes.byref(rect)):
                return None
            return [
                int(rect.left),
                int(rect.top),
                int(rect.right),
                int(rect.bottom),
            ]
        except Exception as e:  # noqa: BLE001 - 失败时退回控件 BoundingRectangle
            logger.debug("读取窗口矩形失败: %s", e)
            return None

    # ---- 依赖懒导入 ---------------------------------------------------

    def _ensure_uiautomation(self) -> Any:
        """懒导入 uiautomation/comtypes，并完成 spec §3.1 的四条初始化规则。

        1. 导入前把 ``sys.stdout`` 临时指向 ``sys.stderr``（uiautomation 的
           Logger 会直接写 stdout，见 uiautomation.py:3176-3194），
           try/finally 恢复；
        2. 导入前设 ``sys.coinit_flags = 0``（COINIT_MULTITHREADED），让
           comtypes 在导入线程自动初始化时走 MTA
           （comtypes/__init__.py:146-160）；
        3. 导入后 ``comtypes.client.gen_dir = None``，类型库代码只留内存
           （comtypes/client/_generate.py:196-206），不写盘；
        4. 导入后 ``Logger.SetLogFile("")``，关掉默认的
           ``@AutomationLog.txt``（uiautomation.py:3124、3199-3208）。
        """
        auto = self._auto
        if auto is not None:
            return auto
        original_stdout = sys.stdout
        try:
            sys.coinit_flags = 0
            if sys.stderr is not None:
                sys.stdout = sys.stderr
            import comtypes
            import comtypes.client

            comtypes.client.gen_dir = None
            import uiautomation as auto_module

            auto_module.Logger.SetLogFile("")
        except BaseException as e:  # noqa: BLE001 - 依赖不可用时转中文原因
            self._broken = True
            self.detail = f"UI Automation 依赖导入失败: {e}"
            logger.warning("%s", self.detail)
            raise
        finally:
            sys.stdout = original_stdout
        self._auto = auto_module
        self._comtypes = comtypes
        self._imported_in = threading.current_thread()
        return auto_module

    # ---- 树读取 -------------------------------------------------------

    def read_tree(self, hwnd: int, limits: dict[str, Any]) -> list[dict[str, Any]]:
        """在工作线程里读取窗口的 UI Automation 树（深度优先，带上限）。

        工作线程内显式 ``CoInitializeEx(COINIT_MULTITHREADED)`` 并在结束时
        ``CoUninitialize()``（try/finally）；本线程就是 comtypes 导入线程时
        跳过重复初始化（导入期已按 ``sys.coinit_flags`` 初始化为 MTA）。

        硬约束：**任何路径都不得让 uiautomation 的日志进入 stdout**——
        引擎的 stdout 是 stdio JSON-RPC 协议行专用。uiautomation 的
        ``Logger.Write/WriteLine`` 会直接 ``sys.stdout.write``
        （uiautomation.py:3176-3194、100/106、6476），``_AutomationClient``
        首次创建失败也会抛前打印（uiautomation.py:60-76）。因此这里把
        「懒导入 + 首次 COM 调用 + 整棵树的遍历」全部包在 stdout -> stderr
        的重定向里（try/finally 恢复）；这是本模块唯一会触达
        uiautomation 的路径，其它方法（``foreground`` / ``probe``）只用
        Win32 ctypes 与 psutil，不产生 stdout 输出。
        """
        if sys.platform != "win32":
            return []
        original_stdout = sys.stdout
        try:
            if sys.stderr is not None:
                sys.stdout = sys.stderr
            auto = self._ensure_uiautomation()
            comtypes = self._comtypes
            initialized_here = self._imported_in is not threading.current_thread()
            if initialized_here:
                comtypes.CoInitializeEx(flags=comtypes.COINIT_MULTITHREADED)
            try:
                return self._walk(auto, _safe_int(hwnd), limits)
            finally:
                if initialized_here:
                    try:
                        comtypes.CoUninitialize()
                    except Exception as e:  # noqa: BLE001 - 收尾失败不影响结果
                        logger.debug("CoUninitialize 失败: %s", e)
        finally:
            sys.stdout = original_stdout

    def _walk(self, auto: Any, hwnd: int, limits: dict[str, Any]) -> list[dict[str, Any]]:
        """显式栈的深度优先遍历：保持子节点原顺序，带节点/深度/时间上限。"""
        max_elements = _positive(
            (limits or {}).get("max_elements"), UIA_DEFAULT_MAX_ELEMENTS
        )
        max_depth = max(0, _safe_int((limits or {}).get("max_depth")))
        budget_ms = _positive((limits or {}).get("timeout_ms"), UIA_DEFAULT_TIMEOUT_MS)
        started = time.monotonic()

        # 只用 ControlFromHandle + GetChildren，绝不使用搜索式控件/Exists，
        # 否则会进入 Refind 的 10 秒循环（uiautomation.py:35、6928-6936）。
        root = auto.ControlFromHandle(hwnd)
        if root is None:
            raise RuntimeError("无法从窗口句柄创建 UIA 元素（窗口可能已关闭）")

        nodes: list[dict[str, Any]] = []
        stack: list[tuple[Any, int]] = [(root, 0)]
        while stack:
            if len(nodes) >= max_elements:
                break
            if (time.monotonic() - started) * 1000.0 > budget_ms:
                break
            control, depth = stack.pop()
            try:
                nodes.append(
                    self._read_node(auto, control, depth, hwnd if depth == 0 else 0)
                )
            except Exception as e:  # noqa: BLE001 - 单节点异常跳过（spec §5/§6）
                logger.debug("跳过 UIA 节点: %s", e)
                continue
            if depth >= max_depth:
                continue
            try:
                children = control.GetChildren()
            except Exception as e:  # noqa: BLE001 - 已关闭/跨进程失败按叶子处理
                logger.debug("读取 UIA 子节点失败，按叶子处理: %s", e)
                continue
            for child in reversed(children or []):
                stack.append((child, depth + 1))
        return nodes

    def _read_node(
        self,
        auto: Any,
        control: Any,
        depth: int,
        window_hwnd: int = 0,
    ) -> dict[str, Any]:
        """读取单个节点；每个字段独立兜底，密码框不取值。

        spec §4.2/§6 坑 13：``IsPassword`` 为真时必须完全跳过 value 读取，
        否则等于泄露密码。``IsOffscreen`` 只作诊断字段，不参与过滤
        （Chrome 滚动后 rect/offscreen 都会过期，spec §6 坑 12）。
        """
        name = _text(_safe(lambda: control.Name, ""))
        value = ""
        if not bool(_safe(lambda: control.IsPassword, False)):
            # base Control 没有 GetValuePattern，只能走 GetPattern
            # （uiautomation.py:6862-6876，COMError 由库内部兜成 None）
            pattern = _safe(
                lambda: control.GetPattern(auto.PatternId.ValuePattern), None
            )
            if pattern is not None:
                value = _text(_safe(lambda: pattern.Value, ""))
            if not value:
                value = _text(
                    _safe(
                        lambda: control.GetPropertyValue(
                            auto.PropertyId.ValueValueProperty
                        ),
                        "",
                    )
                )
        node: dict[str, Any] = {
            "role": self._role(control),
            "name": name,
            "value": value,
            "rect": self._bounding_rect(control),
            "depth": depth,
            "automation_id": _text(_safe(lambda: control.AutomationId, "")),
            "class_name": _text(_safe(lambda: control.ClassName, "")),
            "offscreen": bool(_safe(lambda: control.IsOffscreen, False)),
        }
        if window_hwnd:
            # 根节点 = 窗口元素：补窗口元信息（标题/进程/窗口矩形）
            window_rect = self._window_rect(window_hwnd)
            pid = _safe_int(_safe(lambda: control.ProcessId, 0))
            if pid <= 0:
                pid = self._window_pid(window_hwnd)
            node.update(
                {
                    "process_id": pid,
                    "process": self._process_name(pid),
                    "title": self._window_title(window_hwnd) or name,
                    "window_rect": window_rect,
                }
            )
            if window_rect is not None:
                # 契约：window_rect 用 GetWindowRect 或根控件 BoundingRectangle，
                # 根节点矩形与窗口矩形对齐更稳，优先 GetWindowRect
                node["rect"] = window_rect
        return node

    @staticmethod
    def _role(control: Any) -> str:
        """控件角色：ControlTypeName，未知类型用数值兜底。

        ``ControlTypeName`` 是 ``ControlTypeNames[self.ControlType]``，未知
        类型抛 KeyError（uiautomation.py:6938-6943）；契约示例用
        ``Document`` / ``Edit``，这里去掉 ``ControlTypeName`` 的 ``Control``
        后缀对齐示例。
        """
        try:
            role = str(control.ControlTypeName or "")
        except Exception:  # noqa: BLE001 - KeyError / COMError 都退回数值命名
            role = ""
        if not role:
            role = _safe(lambda: "ControlType_%d" % int(control.ControlType), "")
        if role.endswith("Control") and role != "Control":
            role = role[: -len("Control")]
        return role

    @staticmethod
    def _bounding_rect(control: Any) -> list[int] | None:
        """读取 BoundingRectangle 并转成 [l, t, r, b]；失败返回 None。"""

        def read() -> list[int]:
            box = control.BoundingRectangle
            return [int(box.left), int(box.top), int(box.right), int(box.bottom)]

        return _safe(read, None)


class UiaReader:
    """UI Automation 读取器：线程隔离、超时快照、文本装配与序列化。

    ``bridge`` 为 None 时按平台选择实现：win32 用 ``WindowsUiaBridge``，
    其它平台标记不可用并给出中文原因。测试可注入鸭子类型的假桥接。
    """

    name = "uia"

    def __init__(
        self,
        bridge: Any | None = None,
        *,
        max_elements: int = 400,
        max_depth: int = 12,
        timeout_ms: int = 1500,
    ) -> None:
        self._max_elements = _positive(max_elements, UIA_DEFAULT_MAX_ELEMENTS)
        self._max_depth = max(0, _safe_int(max_depth))
        self._timeout_ms = _positive(timeout_ms, UIA_DEFAULT_TIMEOUT_MS)
        self._detail = ""
        self._last: UiaSnapshot | None = None
        self._worker: threading.Thread | None = None
        self._stale = False
        self._timeout_count = 0
        self._closed = False
        if bridge is not None:
            self._bridge: Any | None = bridge
            self._available = True
        elif sys.platform == "win32":
            self._bridge = WindowsUiaBridge()
            self._available = True
        else:
            self._bridge = None
            self._available = False
            self._detail = UIA_WINDOWS_ONLY_DETAIL

    # ---- 状态 ---------------------------------------------------------

    @property
    def available(self) -> bool:
        """平台/依赖/桥接是否可用（读取失败不影响该语义）。"""
        if not self._available:
            return False
        bridge = self._bridge
        if bridge is None:
            return False
        return bool(getattr(bridge, "available", True))

    @property
    def engine(self) -> str:
        """可用时返回 ``uiautomation``，否则空串。"""
        return "uiautomation" if self.available else ""

    @property
    def detail(self) -> str:
        """中文原因：不可用 / 最近失败 / 超时已隔离 N 次；正常为空串。"""
        if self._detail:
            return self._detail
        bridge = self._bridge
        return str(getattr(bridge, "detail", "") or "")

    @property
    def last_snapshot(self) -> UiaSnapshot | None:
        """最近一次 ``read()`` 的结果（含失败/超时快照）。"""
        return self._last

    # ---- 轻量探测 -----------------------------------------------------

    def probe(self) -> dict[str, Any]:
        """只读前台窗口元信息（不走 UIA 树）；不可用或失败返回 {}。"""
        bridge = self._bridge
        if bridge is None or not self.available:
            return {}
        try:
            info = bridge.foreground() or {}
        except Exception as e:  # noqa: BLE001 - 探测失败只返回空结果
            logger.warning("UIA 前台窗口探测失败: %s", e)
            return {}
        if not isinstance(info, dict):
            return {}
        hwnd = _safe_int(info.get("hwnd"))
        if hwnd <= 0:
            return {}
        return {
            "hwnd": hwnd,
            "process": _text(info.get("process")),
            "title": _text(info.get("title")),
        }

    # ---- 读取 ---------------------------------------------------------

    def read(self, *, hwnd: int = 0, app: str = "", title: str = "") -> UiaSnapshot:
        """读取一次窗口树；整段流程在新建工作线程里执行，超时即放弃。

        ``hwnd`` 为 0 时先读前台窗口；``app`` / ``title`` 是调用方已知的
        窗口信息（优先级高于桥接返回值）。任何内部异常都转成快照 ``error``。
        """
        started = time.monotonic()
        target = _safe_int(hwnd)
        if self._closed:
            return self._remember(
                UiaSnapshot(
                    app=_text(app),
                    title=_text(title),
                    hwnd=target,
                    elapsed_ms=_elapsed_ms(started),
                    error="UIA 读取器已关闭",
                )
            )
        bridge = self._bridge
        if bridge is None or not self.available:
            return self._remember(
                UiaSnapshot(
                    app=_text(app),
                    title=_text(title),
                    hwnd=target,
                    elapsed_ms=_elapsed_ms(started),
                    error=self.detail or "UI Automation 不可用",
                )
            )

        box: dict[str, Any] = {}
        worker = threading.Thread(
            target=self._run_worker,
            args=(bridge, target, app, title, box),
            name="pc-sensor-uia-read",
            daemon=True,
        )
        self._worker = worker
        try:
            worker.start()
        except Exception as e:  # noqa: BLE001 - 线程创建失败也转 error
            self._detail = f"UIA 工作线程启动失败: {e}"
            logger.warning("%s", self._detail)
            return self._remember(
                UiaSnapshot(
                    app=_text(app),
                    title=_text(title),
                    hwnd=target,
                    elapsed_ms=_elapsed_ms(started),
                    error=f"UIA 读取失败: {e}",
                )
            )

        # 契约：调用方 join(timeout) 后不等待；超时即把 worker 标记 stale，
        # 下次 read() 重建（新增线程），已放弃的 daemon 线程不再被 join。
        worker.join(self._timeout_ms / 1000.0)
        if worker.is_alive():
            return self._timeout_snapshot(target, app, title, started)

        snapshot = box.get("snapshot")
        if isinstance(snapshot, UiaSnapshot):
            snapshot.elapsed_ms = _elapsed_ms(started)
            self._stale = False
            self._detail = ""
            return self._remember(snapshot)

        message = str(box.get("error") or "未知错误")
        if message == "AssertionError":
            # uiautomation 在 UIAutomationCore 类型库加载失败时只抛无消息断言，
            # 这里补一句可操作的提示，避免状态页只显示 "AssertionError"。
            message = "AssertionError（多为 UIAutomationCore 类型库加载失败，详见 pc-sensor.log）"
        detail = f"最近一次读取失败: {message}"
        if detail != self._detail:
            # 预览循环每 2 秒一次，同一失败只告警一次（detail 仍如实更新）
            logger.warning("UIA 读取失败: %s", message)
        self._detail = detail
        return self._remember(
            UiaSnapshot(
                app=_text(app),
                title=_text(title),
                hwnd=target,
                elapsed_ms=_elapsed_ms(started),
                error=f"UIA 读取失败: {message}",
            )
        )

    def _run_worker(
        self,
        bridge: Any,
        hwnd: int,
        app: str,
        title: str,
        box: dict[str, Any],
    ) -> None:
        """工作线程入口：结果写进 box，异常绝不外抛（也绝不写线程 stderr）。"""
        try:
            box["snapshot"] = self._read_once(bridge, hwnd, app, title)
        except BaseException as e:  # noqa: BLE001 - 工作线程绝不向调用方抛
            message = str(e) or type(e).__name__
            box["error"] = message
            logger.debug("UIA 工作线程异常 %s: %s", type(e).__name__, e)

    def _read_once(
        self,
        bridge: Any,
        hwnd: int,
        app: str,
        title: str,
    ) -> UiaSnapshot:
        """真正的读取与装配（只在工作线程里执行，纯函数式，只读 reader 配置）。"""
        target = hwnd
        info: dict[str, Any] = {}
        if target <= 0:
            raw_info = bridge.foreground() or {}
            if not isinstance(raw_info, dict):
                raise RuntimeError("前台窗口信息格式非法")
            info = raw_info
            target = _safe_int(info.get("hwnd"))
        if target <= 0:
            raise RuntimeError("未读到前台窗口")

        limits = {
            "max_elements": self._max_elements,
            "max_depth": self._max_depth,
            "timeout_ms": self._timeout_ms,
        }
        raw_nodes = bridge.read_tree(target, limits)
        if raw_nodes is None:
            raw_nodes = []
        if not isinstance(raw_nodes, (list, tuple)):
            raise RuntimeError("UIA 桥接返回的节点不是列表")

        # 节点 dict 至少含 role/name/value/rect/depth；额外键（automation_id
        # 等）供 url 启发式使用，转换 UiaNode 时丢弃。
        node_dicts = [item for item in raw_nodes if isinstance(item, dict)]
        kept, limit_truncated = _limit_nodes(
            node_dicts, self._max_elements, self._max_depth
        )
        root = node_dicts[0] if node_dicts else {}

        nodes = [
            UiaNode(
                role=_text(item.get("role")),
                name=_text(item.get("name")),
                value=_text(item.get("value")),
                rect=_to_rect(item.get("rect")),
                depth=max(0, _safe_int(item.get("depth"))),
            )
            for item in kept
        ]
        text, text_truncated = _assemble_text(nodes)

        window_rect = _to_rect(root.get("window_rect"))
        if window_rect is None and nodes and nodes[0].depth == 0:
            window_rect = nodes[0].rect

        return UiaSnapshot(
            app=_text(app)
            or _text(info.get("process"))
            or _text(root.get("process")),
            title=_text(title)
            or _text(info.get("title"))
            or _text(root.get("title")),
            url=_text(root.get("url")) or _guess_url(kept),
            hwnd=target,
            window_rect=window_rect,
            nodes=nodes,
            text=text,
            text_hash=_text_hash(text),
            chars=len(text),
            truncated=limit_truncated or text_truncated,
            error="",
        )

    def _timeout_snapshot(
        self,
        hwnd: int,
        app: str,
        title: str,
        started: float,
    ) -> UiaSnapshot:
        """超时：返回中文 error 的空快照，标记 stale 并在 detail 记隔离次数。"""
        self._stale = True
        self._timeout_count += 1
        self._worker = None
        detail = (
            f"UIA 读取超时（{self._timeout_ms} ms），已隔离第 {self._timeout_count} 次"
        )
        if detail != self._detail:
            logger.warning("%s", detail)
        self._detail = detail
        return self._remember(
            UiaSnapshot(
                app=_text(app),
                title=_text(title),
                hwnd=hwnd,
                elapsed_ms=_elapsed_ms(started),
                error=f"UIA 读取超时（{self._timeout_ms} ms）",
            )
        )

    def _remember(self, snapshot: UiaSnapshot) -> UiaSnapshot:
        """记录最近一次快照并原样返回。"""
        self._last = snapshot
        return snapshot

    # ---- 序列化与关闭 -------------------------------------------------

    def snapshot_dict(
        self,
        snap: UiaSnapshot,
        *,
        nodes_limit: int = 0,
    ) -> dict[str, Any]:
        """按契约 §4 的序列化形状输出；``nodes_limit>0`` 时只输出前 N 个节点。"""
        all_nodes = snap.nodes or []
        limit = _safe_int(nodes_limit)
        shown = all_nodes[:limit] if limit > 0 else all_nodes
        return {
            "app": snap.app,
            "title": snap.title,
            "url": snap.url,
            "hwnd": snap.hwnd,
            "window_rect": list(snap.window_rect) if snap.window_rect else None,
            "elements": len(all_nodes),
            "chars": snap.chars,
            "truncated": snap.truncated,
            "elapsed_ms": snap.elapsed_ms,
            "text_hash": snap.text_hash,
            "error": snap.error,
            "text": snap.text,
            "nodes": [
                {
                    "role": node.role,
                    "name": node.name,
                    "value": node.value,
                    "rect": list(node.rect) if node.rect else None,
                    "depth": node.depth,
                }
                for node in shown
            ],
        }

    def close(self) -> None:
        """停止读取器（幂等）：有界等待当前 worker，不阻塞预览循环。"""
        self._closed = True
        worker = self._worker
        self._worker = None
        if worker is not None and worker.is_alive():
            worker.join(0.2)
