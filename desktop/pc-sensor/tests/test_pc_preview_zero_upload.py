# -*- coding: utf-8 -*-
"""预览包零上传静态检查：源码不得引用上报链路或对外网络客户端。"""

import pathlib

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


def test_preview_service_does_not_import_network_clients_at_runtime():
    import pc_sensor.preview.service as service_module

    source = pathlib.Path(service_module.__file__).read_text(encoding="utf-8")
    for token in ("urllib", "requests", "http.client", "socket"):
        assert token not in source
