"""从当前请求绑定的沙箱导出文件，或列出沙箱目录。"""

from pathlib import PurePosixPath
from uuid import uuid4

from langchain_core.tools import tool

from ..backends.sandbox_holder import get_sandbox
from ..artifacts import DOWNLOAD_ROOT as DOWNLOAD_DIR, download_directory, download_url, valid_filename
from ..log_utils import agent_logger
from ..runtime_context import get_current_user_id


@tool
def download_sandbox_file(remote_path: str, filename: str = "") -> str:
    """导出当前会话沙箱里的文件，并返回 HTTP 下载链接。

    Args:
        remote_path: 沙箱内的文件路径（如 /workspace/charts/chart.png）
        filename: 下载文件名（默认使用远端文件名）
    """
    sandbox = get_sandbox()
    if sandbox is None:
        return "文件下载失败：当前会话没有可用的沙箱。"

    filename = filename or PurePosixPath(remote_path).name
    if not valid_filename(filename):
        return "文件下载失败：请提供有效的文件名，不要包含目录路径。"

    try:
        result, = sandbox.download_files([remote_path])
        if result.error == "file_not_found":
            return f"文件不存在于当前沙箱中: {remote_path}"
        if result.error or result.content is None:
            return f"无法读取沙箱文件: {remote_path}"

        directory = download_directory(get_current_user_id(), DOWNLOAD_DIR)
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / filename
        try:
            with target.open("xb") as output:
                output.write(result.content)
        except FileExistsError:
            # 保留先前导出的文件，避免跨会话同名覆盖。
            target = target.with_name(f"{target.stem}-{uuid4().hex[:12]}{target.suffix}")
            with target.open("xb") as output:
                output.write(result.content)
    except Exception:
        agent_logger.exception("Sandbox download failed")
        return f"文件下载失败: {remote_path}"

    size = len(result.content)
    url = download_url(target.name)
    agent_logger.info(f"File downloaded from sandbox: {remote_path} -> {target} ({size} bytes)")
    return (
        "✅ 文件已从沙箱下载!\n"
        f"沙箱路径: {remote_path}\n"
        f"文件大小: {size / 1024:.1f} KB\n"
        f"下载链接: {url}"
    )


@tool
def list_sandbox_files(path: str = "/workspace") -> str:
    """列出当前会话沙箱内指定目录的文件。

    Args:
        path: 沙箱内的目录路径（默认 /workspace）
    """
    sandbox = get_sandbox()
    if sandbox is None:
        return "当前会话没有可用的沙箱。"
    try:
        entries = sandbox.list_dir(path)
    except Exception:
        agent_logger.exception("Sandbox directory listing failed")
        return f"无法列出沙箱目录: {path}"
    return f"沙箱目录 {path}:\n" + "\n".join(entries) if entries else f"目录为空: {path}"
