#!/usr/bin/env python3
"""
解锁 Claude Code 的 /loop (Kairos Cron) 功能补丁脚本

支持:
  - 操作系统: macOS / Windows / Linux
  - 安装方式: bun 官方二进制 / npm 全局安装 / pnpm 全局安装

原理:
  将 isKairosCronEnabled 函数中 td("tengu_kairos_cron",!1,...) 的默认值
  从 !1 (false) 替换为 !0 (true)，等长字节替换，不改变文件大小。
  这样即使 Statsig 服务端没有下发该 feature gate，功能也会默认启用。

用法:
  python patch-claude-kairos-cron.py          # 交互式选择
  python patch-claude-kairos-cron.py --auto   # 自动补丁所有找到的安装
  python patch-claude-kairos-cron.py --restore # 从备份恢复
"""

import sys
import os
import re
import shutil
import platform
import subprocess
from pathlib import Path

# ── 补丁定义 ──────────────────────────────────────────────────────────

# 匹配: tengu_kairos_cron",!1  (不匹配 tengu_kairos_cron_config)
PATCH_TARGET_RE = re.compile(rb'tengu_kairos_cron",!1(?!_config)')
PATCHED_RE = re.compile(rb'tengu_kairos_cron",!0(?!_config)')

PATCH_OLD = b'tengu_kairos_cron",!1'
PATCH_NEW = b'tengu_kairos_cron",!0'


def get_patch_status(data: bytes) -> str:
    has_old = bool(PATCH_TARGET_RE.search(data))
    has_new = bool(PATCHED_RE.search(data))
    if has_old and not has_new:
        return "unpatched"
    if has_new and not has_old:
        return "patched"
    if has_old and has_new:
        return "partial"
    return "unknown"


def patch_bytes(data: bytes) -> tuple[bytes, int]:
    count = 0

    def replace(match: re.Match[bytes]) -> bytes:
        nonlocal count
        count += 1
        return match.group(0).replace(b"!1", b"!0", 1)

    return PATCH_TARGET_RE.sub(replace, data), count


def resolve_patch_target(path: Path) -> Path:
    try:
        return path.resolve(strict=True)
    except OSError:
        return path


def resign_if_needed(path: Path) -> tuple[bool, str]:
    if SYSTEM != "Darwin":
        return True, ""
    result = subprocess.run(
        ["codesign", "--force", "--sign", "-", str(path)],
        capture_output=True, text=True,
    )
    if result.returncode == 0:
        return True, "已完成 macOS ad-hoc 重签名。"
    message = (result.stderr or result.stdout).strip() or "codesign 执行失败"
    return False, message


BACKUP_SUFFIX = ".kairos-bak"

# ── 平台检测 ──────────────────────────────────────────────────────────

SYSTEM = platform.system()
IS_WINDOWS = SYSTEM == "Windows" or "MSYS" in os.environ.get("MSYSTEM", "") or "MINGW" in platform.platform()


def home() -> Path:
    return Path.home()


def run_cmd(cmd: list[str], fallback: str = "") -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=10,
                           shell=IS_WINDOWS)
        return r.stdout.strip() if r.returncode == 0 else fallback
    except Exception:
        return fallback


# ── 安装探测 ──────────────────────────────────────────────────────────

class Installation:
    def __init__(self, kind: str, target: Path, description: str):
        self.kind = kind
        self.source = target
        self.target = resolve_patch_target(target)
        self.description = description
        self.backup = self.target.parent / (self.target.name + BACKUP_SUFFIX)

    def __repr__(self):
        return f"[{self.kind}] {self.description}\n       文件: {self.target}"


def find_bun_installations() -> list[Installation]:
    results = []
    candidates: list[Path] = []

    if IS_WINDOWS:
        candidates.append(home() / ".local" / "bin" / "claude.exe")
    else:
        candidates.append(home() / ".claude" / "local" / "claude")
        candidates.append(home() / ".local" / "bin" / "claude")

    for p in candidates:
        if p.is_file():
            results.append(Installation(
                "bun", p,
                f"Bun 官方安装 ({p})"
            ))
    return results


def find_npm_installations() -> list[Installation]:
    results = []
    npm_root = run_cmd(["npm", "root", "-g"])
    if not npm_root:
        return results

    cli_js = Path(npm_root) / "@anthropic-ai" / "claude-code" / "cli.js"
    if cli_js.is_file():
        results.append(Installation(
            "npm", cli_js,
            f"npm 全局安装 ({cli_js})"
        ))
    return results


def find_pnpm_installations() -> list[Installation]:
    results = []
    pnpm_root = run_cmd(["pnpm", "root", "-g"])
    if not pnpm_root:
        return results

    cli_direct = Path(pnpm_root) / "@anthropic-ai" / "claude-code" / "cli.js"
    if cli_direct.is_file():
        real_path = cli_direct.resolve()
        results.append(Installation(
            "pnpm", real_path,
            f"pnpm 全局安装 ({real_path})"
        ))
        return results

    pnpm_dir = Path(pnpm_root).parent / ".pnpm"
    if pnpm_dir.is_dir():
        for cli_js in pnpm_dir.rglob("@anthropic-ai/claude-code/cli.js"):
            if cli_js.is_file():
                results.append(Installation(
                    "pnpm", cli_js,
                    f"pnpm 全局安装 ({cli_js})"
                ))
                break
    return results


def find_all_installations() -> list[Installation]:
    all_inst: list[Installation] = []
    all_inst.extend(find_bun_installations())
    all_inst.extend(find_npm_installations())
    all_inst.extend(find_pnpm_installations())
    return all_inst


# ── 补丁逻辑 ──────────────────────────────────────────────────────────

def check_status(inst: Installation) -> str:
    return get_patch_status(inst.target.read_bytes())


def _write_via_rename(target: Path, data: bytes) -> bool:
    tmp_path = target.with_suffix(target.suffix + ".tmp")
    old_path = target.with_suffix(target.suffix + ".old")

    for p in (tmp_path, old_path):
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass

    tmp_path.write_bytes(data)
    try:
        target.rename(old_path)
    except OSError:
        tmp_path.unlink(missing_ok=True)
        print(f"  ✗ 无法重命名 {target.name}，请关闭 claude 后重试。")
        return False

    tmp_path.rename(target)

    try:
        old_path.unlink(missing_ok=True)
    except OSError:
        pass
    return True


def apply_patch(inst: Installation) -> bool:
    data = inst.target.read_bytes()
    patched, count = patch_bytes(data)

    if count == 0:
        status = get_patch_status(data)
        if status == "patched":
            print(f"  ✓ 已经补丁过了，跳过。")
            return True
        print(f"  ✗ 未找到目标字符串，可能版本不兼容。")
        return False

    # 备份
    shutil.copy2(inst.target, inst.backup)
    print(f"  已备份到 {inst.backup}")

    try:
        inst.target.write_bytes(patched)
    except PermissionError:
        print(f"  文件被占用，使用重命名方式替换...")
        if not _write_via_rename(inst.target, patched):
            return False

    ok, message = resign_if_needed(inst.target)
    if not ok:
        print(f"  ✗ 补丁已写入，但重签名失败: {message}")
        return False
    if message:
        print(f"  {message}")

    print(f"  ✓ 补丁成功，共替换 {count} 处。")
    return True


def restore_backup(inst: Installation) -> bool:
    if not inst.backup.is_file():
        print(f"  ✗ 未找到备份文件 {inst.backup}")
        return False

    backup_data = inst.backup.read_bytes()

    try:
        inst.target.write_bytes(backup_data)
    except PermissionError:
        print(f"  文件被占用，使用重命名方式替换...")
        if not _write_via_rename(inst.target, backup_data):
            return False

    ok, message = resign_if_needed(inst.target)
    if not ok:
        print(f"  ✗ 恢复已写入，但重签名失败: {message}")
        return False
    if message:
        print(f"  {message}")

    print(f"  ✓ 已从备份恢复。")
    return True


# ── 交互式菜单 ────────────────────────────────────────────────────────

STATUS_LABEL = {
    "unpatched": "未补丁",
    "patched":   "已补丁",
    "partial":   "部分补丁",
    "unknown":   "版本不兼容",
}


def interactive_menu(installations: list[Installation], mode: str = "patch"):
    action = "补丁" if mode == "patch" else "恢复"
    print(f"\n检测到 {len(installations)} 个 Claude Code 安装：\n")

    statuses = []
    for i, inst in enumerate(installations, 1):
        status = check_status(inst)
        statuses.append(status)
        has_backup = "有备份" if inst.backup.is_file() else "无备份"
        print(f"  {i}. [{inst.kind:4s}] {STATUS_LABEL[status]} | {has_backup}")
        print(f"         {inst.target}\n")

    if len(installations) > 1:
        print(f"  0. 全部{action}")
    print()

    while True:
        try:
            choice = input(f"请选择要{action}的目标 (输入编号，q 退出): ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n已取消。")
            return

        if choice.lower() == "q":
            print("已取消。")
            return

        try:
            num = int(choice)
        except ValueError:
            print("请输入有效编号。")
            continue

        if num == 0 and len(installations) > 1:
            targets = list(range(len(installations)))
            break
        elif 1 <= num <= len(installations):
            targets = [num - 1]
            break
        else:
            print("编号超出范围。")
            continue

    for idx in targets:
        inst = installations[idx]
        print(f"\n→ 处理: {inst}")
        if mode == "patch":
            apply_patch(inst)
        else:
            restore_backup(inst)

    print(f"\n完成。重启 claude 生效。")


def auto_mode(installations: list[Installation], mode: str = "patch"):
    for inst in installations:
        print(f"\n→ 处理: {inst}")
        if mode == "patch":
            apply_patch(inst)
        else:
            restore_backup(inst)
    print(f"\n完成。重启 claude 生效。")


# ── 入口 ──────────────────────────────────────────────────────────────

def main():
    print("=" * 60)
    print("  Claude Code /loop (Kairos Cron) 功能解锁补丁")
    print("=" * 60)
    print(f"  系统: {SYSTEM} | Python {platform.python_version()}")
    print(f"  原理: td(\"tengu_kairos_cron\",!1,...) → !0")
    print()

    mode = "patch"
    auto = False
    for arg in sys.argv[1:]:
        if arg == "--restore":
            mode = "restore"
        elif arg == "--auto":
            auto = True

    print("正在扫描 Claude Code 安装...")
    installations = find_all_installations()

    if not installations:
        print("\n未检测到任何 Claude Code 安装。")
        print("支持的安装方式: bun 官方安装 / npm -g / pnpm add -g")
        sys.exit(1)

    if auto:
        auto_mode(installations, mode)
    elif len(installations) == 1:
        inst = installations[0]
        print(f"\n检测到 1 个安装:")
        print(f"  {inst}")
        status = check_status(inst)
        print(f"  状态: {STATUS_LABEL[status]}")

        if mode == "patch" and status == "patched":
            print("\n已经补丁过了，无需操作。")
            _pause_if_needed(auto)
            return
        if mode == "restore" and not inst.backup.is_file():
            print("\n未找到备份，无法恢复。")
            _pause_if_needed(auto)
            return

        action = "应用补丁" if mode == "patch" else "恢复备份"
        try:
            confirm = input(f"\n是否{action}？(y/N): ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\n已取消。")
            return

        if confirm == "y":
            print()
            if mode == "patch":
                apply_patch(inst)
            else:
                restore_backup(inst)
            print(f"\n完成。重启 claude 生效。")
        else:
            print("已取消。")
    else:
        interactive_menu(installations, mode)

    _pause_if_needed(auto)


def _pause_if_needed(auto: bool):
    if auto:
        return
    try:
        input("\n按回车键退出...")
    except (EOFError, KeyboardInterrupt):
        pass


if __name__ == "__main__":
    main()
