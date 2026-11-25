# -*- coding: utf-8 -*-
"""预览包守线静态检查：源码不得直接依赖上报链路或对外网络客户端。

可选的「上传到服务器」（``upload_enabled``）不是本包的依赖：预览包只调用
组合根注入的投递回调（``upload_sink``），自己既不认识上报链路，也不发请求。
"""

import pathlib
import re

PREVIEW_DIR = (
    pathlib.Path(__file__).resolve().parent.parent / "pc_sensor" / "preview"
)
EXPECTED_MODULES = {
    "__init__.py",
    "store.py",
    "capture.py",
    "ocr.py",
    "clipboard.py",
    "activity.py",
    "apps.py",
    "service.py",
    "uia.py",
}
# 出现任一子串即视为引用了上报链路或对外网络能力
FORBIDDEN_TOKENS = (
    "uploader",
    "enqueue",
    "manager",
    "transport",
    "urllib",
    "requests",
    "http.client",
    "socket",
)
# 允许的本地子进程调用（OCR / 剪贴板 / xdotool），不得出现任何网络 URL
ALLOWED_SUBPROCESS = ("tesseract", "xclip", "wl-paste", "xsel", "pbpaste", "xdotool")


def test_preview_package_has_expected_modules():
    assert PREVIEW_DIR.is_dir()
    names = {path.name for path in PREVIEW_DIR.glob("*.py")}
    assert EXPECTED_MODULES <= names


def test_preview_sources_have_no_upload_or_network_references():
    """包内不出现上报链路/网络客户端的任何 token（可选上传只经注入回调）。"""
    for path in sorted(PREVIEW_DIR.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        for token in FORBIDDEN_TOKENS:
            assert token not in source, f"{path.name} 含禁止引用: {token}"


def test_preview_sources_are_utf8_without_bom():
    for path in sorted(PREVIEW_DIR.glob("*.py")):
        raw = path.read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf"), f"{path.name} 带 UTF-8 BOM"
        raw.decode("utf-8")


def test_preview_never_references_upload_entry_points():
    joined = "\n".join(
        path.read_text(encoding="utf-8") for path in sorted(PREVIEW_DIR.glob("*.py"))
    )
    for pattern in (
        "from ..uploader",
        "from pc_sensor.uploader",
        "from .manager",
        "from ..manager",
        "from pc_sensor.transport",
        "import pc_sensor.transport",
    ):
        assert pattern not in joined


def test_preview_only_calls_local_helpers_via_subprocess():
    ocr = (PREVIEW_DIR / "ocr.py").read_text(encoding="utf-8")
    clipboard = (PREVIEW_DIR / "clipboard.py").read_text(encoding="utf-8")
    apps = (PREVIEW_DIR / "apps.py").read_text(encoding="utf-8")
    combined = ocr + clipboard + apps
    assert "subprocess.run" in combined
    assert "shell=True" not in combined
    for token in ("http://", "https://", "ftp://"):
        assert token not in combined
    assert any(helper in combined for helper in ALLOWED_SUBPROCESS)


def test_uia_source_guards_protocol_stdout():
    """UIA 依赖会往 stdout 打日志：源码必须关掉日志文件与 stdout 输出。

    这是协议红线（stdout 只允许 JSON-RPC 行），一旦被删，引擎会输出脏行。
    """
    uia = (PREVIEW_DIR / "uia.py").read_text(encoding="utf-8")
    assert "SetLogFile" in uia, "uia.py 必须关闭 uiautomation 的日志文件"
    assert "sys.stdout" in uia, "uia.py 必须把 uiautomation 的 stdout 输出改道"
    assert "gen_dir" in uia, "uia.py 必须禁用 comtypes 的磁盘代码缓存（gen_dir = None）"


def test_preview_sources_do_not_write_user_data():
    """预览数据只存内存：源码不得出现写文件的 open 调用。"""
    write_open = re.compile(r"""open\([^)]*["']w""")
    os_remove = "os.remove("
    for path in sorted(PREVIEW_DIR.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        matches = write_open.findall(source)
        if path.name == "service.py":
            # 只有 preview_config.json 允许落盘（原子写入在 _save_config 内）
            assert len(matches) == 1, "service.py 只允许写配置文件这一处写模式 open"
            continue
        assert not matches, f"{path.name} 不得直接写文件"
        if path.name == "uia.py":
            assert os_remove not in source, "uia.py 不得删除磁盘文件"


def test_preview_service_does_not_import_network_clients_at_runtime():
    import pc_sensor.preview.service as service_module

    source = pathlib.Path(service_module.__file__).read_text(encoding="utf-8")
    for token in ("urllib", "requests", "http.client", "socket"):
        assert token not in source
