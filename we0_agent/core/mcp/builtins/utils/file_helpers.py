"""文件操作相关的工具函数"""
from pathlib import Path


def build_file_not_found_error(filepath: Path) -> str:
    """
    构建文件不存在时的错误消息,并提供相似文件建议

    Args:
        filepath: 文件路径

    Returns:
        包含建议的错误消息字符串
    """
    dir_path = filepath.parent
    base_name = filepath.name.lower()

    error_msg = f"File not found: {filepath}"

    # 如果父目录存在,查找相似文件
    if dir_path.exists():
        dir_entries = [entry.name for entry in dir_path.iterdir()]
        suggestions = [
            str(dir_path / entry)
            for entry in dir_entries
            if base_name in entry.lower() or entry.lower() in base_name
        ][:3]

        if suggestions:
            error_msg += "\n\nDid you mean one of these?\n" + "\n".join(suggestions)

    return error_msg
