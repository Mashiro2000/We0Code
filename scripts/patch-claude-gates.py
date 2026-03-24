#!/usr/bin/env python3
"""
解锁 Claude Code 隐藏功能的通用补丁脚本

支持的功能补丁:
  - cron  : /loop 定时任务 (tengu_kairos_cron)
  - btw   : /btw 旁白提问命令 (tengu_marble_whisper2)
  - brief : Brief UI 简洁显示模式 (tengu_kairos_brief)
  - all   : 以上全部

支持:
  - 操作系统: macOS / Windows / Linux
  - 安装方式: bun 官方二进制 / npm 全局安装 / pnpm 全局安装

原理:
  将对应 feature gate 的默认值从 !1 (false) 替换为 !0 (true)，
  等长字节替换，不改变文件大小。

用法:
  python patch-claude-gates.py                    # 交互式，补丁全部功能
  python patch-claude-gates.py --patch cron btw   # 只补丁指定功能
  python patch-claude-gates.py --auto             # 自动补丁，无需确认
  python patch-claude-gates.py --restore          # 从备份恢复
  python patch-claude-gates.py --status           # 仅查看当前状态
"""

import sys
import os
import re
import shutil
import platform
import subprocess
from pathlib import Path

# ── 补丁定义表 ────────────────────────────────────────────────────────

PATCHES = {
    "cron": {
        "name":        "/loop (Kairos Cron) 定时任务",
        "gate":        "tengu_kairos_cron",
        "old":         b'tengu_kairos_cron",!1',
        "new":         b'tengu_kairos_cron",!0',
        "target_re":   re.compile(rb'tengu_kairos_cron",!1(?!_config)'),
        "patched_re":  re.compile(rb'tengu_kairos_cron",!0(?!_config)'),
        "backup_suffix": ".kairos-bak",
    },
    "btw": {
        "name":        "/btw 旁白提问 (Marble Whisper2)",
        "gate":        "tengu_marble_whisper2",
        "old":         b'tengu_marble_whisper2",!1',
        "new":         b'tengu_marble_whisper2",!0',
        "target_re":   re.compile(rb'tengu_marble_whisper2",!1'),
        "patched_re":  re.compile(rb'tengu_marble_whisper2",!0'),
        "backup_suffix": ".whisper2-bak",
    },
    "brief": {
        "name":        "Brief UI 模式 (Kairos Brief)",
        "gate":        "tengu_kairos_brief",
        "old":         b'tengu_kairos_brief",!1',
        "new":         b'tengu_kairos_brief",!0',
        "target_re":   re.compile(rb'tengu_kairos_brief",!1(?!_config)'),
        "patched_re":  re.compile(rb'tengu_kairos_brief",!0(?!_config)'),
        "backup_suffix": ".btw-bak",
    },
}

# ── 平台检测 ──────────────────────────────────────────────────────────

SYSTEM = platform.system()
IS_WINDOWS = SYSTEM == "Windows" or "MSYS" in os.environ.get("MSYSTEM", "") or "MINGW" in platform.platform()


def home() -> Path:
    return Path.home()


def run_cmd(cmd: list[str], fallback: str = "") -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=10, shell=IS_WINDOWS)
        return r.stdout.strip() if r.returncode == 0 else fallback
    except Exception:
        return fallback


# ── 安装探测 ──────────────────────────────────────────────────────────

class Installation:
    def __init__(self, kind: str, target: Path, description: str):
        self.kind = kind
        self.source = target
        self.target = self._resolve(target)
        self.description = description

    def _resolve(self, path: Path) -> Path:
        try:
            return path.resolve(strict=True)
        except OSError:
            return path

    def backup_path(self, suffix: str) -> Path:
        return self.target.parent / (self.target.name + suffix)

    def __repr__(self):
        return f"[{self.kind}] {self.description}\n       文件: {self.target}"


def find_bun_installations() -> list[Installation]:
    results = []
    candidates = (
        [home() / ".local" / "bin" / "claude.exe"] if IS_WINDOWS
        else [home() / ".claude" / "local" / "claude", home() / ".local" / "bin" / "claude"]
    )
    for p in candidates:
        if p.is_file():
            results.append(Installation("bun", p, f"Bun 官方安装 ({p})"))
    return results


def find_npm_installations() -> list[Installation]:
    npm_root = run_cmd(["npm", "root", "-g"])
    if not npm_root:
        return []
    cli_js = Path(npm_root) / "@anthropic-ai" / "claude-code" / "cli.js"
    if cli_js.is_file():
        return [Installation("npm", cli_js, f"npm 全局安装 ({cli_js})")]
    return []


def find_pnpm_installations() -> list[Installation]:
    pnpm_root = run_cmd(["pnpm", "root", "-g"])
    if not pnpm_root:
        return []
    cli_direct = Path(pnpm_root) / "@anthropic-ai" / "claude-code" / "cli.js"
    if cli_direct.is_file():
        real_path = cli_direct.resolve()
        return [Installation("pnpm", real_path, f"pnpm 全局安装 ({real_path})")]
    pnpm_dir = Path(pnpm_root).parent / ".pnpm"
    if pnpm_dir.is_dir():
        for cli_js in pnpm_dir.rglob("@anthropic-ai/claude-code/cli.js"):
            if cli_js.is_file():
                return [Installation("pnpm", cli_js, f"pnpm 全局安装 ({cli_js})")]
    return []


def find_all_installations() -> list[Installation]:
    result = []
    result.extend(find_bun_installations())
    result.extend(find_npm_installations())
    result.extend(find_pnpm_installations())
    return result


# ── 补丁工具 ──────────────────────────────────────────────────────────

def get_patch_status(data: bytes, patch: dict) -> str:
    has_old = bool(patch["target_re"].search(data))
    has_new = bool(patch["patched_re"].search(data))
    if has_old and not has_new:
        return "unpatched"
    if has_new and not has_old:
        return "patched"
    if has_old and has_new:
        return "partial"
    return "unknown"


STATUS_LABEL = {
    "unpatched": "未补丁",
    "patched":   "已补丁",
    "partial":   "部分补丁",
    "unknown":   "版本不兼容",
}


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


def apply_patch(inst: Installation, patch: dict) -> bool:
    data = inst.target.read_bytes()
    count = 0

    def replace(m):
        nonlocal count
        count += 1
        return m.group(0).replace(b"!1", b"!0", 1)

    patched = patch["target_re"].sub(replace, data)

    if count == 0:
        status = get_patch_status(data, patch)
        if status == "patched":
            print(f"    ✓ [{patch['gate']}] 已经补丁过了，跳过。")
            return True
        print(f"    ✗ [{patch['gate']}] 未找到目标字符串，可能版本不兼容。")
        return False

    backup = inst.backup_path(patch["backup_suffix"])
    shutil.copy2(inst.target, backup)
    print(f"    已备份到 {backup}")

    try:
        inst.target.write_bytes(patched)
    except PermissionError:
        print(f"    文件被占用，使用重命名方式替换...")
        if not _write_via_rename(inst.target, patched):
            return False

    ok, message = resign_if_needed(inst.target)
    if not ok:
        print(f"    ✗ 补丁已写入，但重签名失败: {message}")
        return False
    if message:
        print(f"    {message}")

    print(f"    ✓ [{patch['gate']}] 补丁成功，共替换 {count} 处。")
    return True


def restore_backup(inst: Installation, patch: dict) -> bool:
    backup = inst.backup_path(patch["backup_suffix"])
    if not backup.is_file():
        print(f"    ✗ [{patch['gate']}] 未找到备份文件 {backup}")
        return False

    backup_data = backup.read_bytes()
    try:
        inst.target.write_bytes(backup_data)
    except PermissionError:
        print(f"    文件被占用，使用重命名方式替换...")
        if not _write_via_rename(inst.target, backup_data):
            return False

    ok, message = resign_if_needed(inst.target)
    if not ok:
        print(f"    ✗ 恢复已写入，但重签名失败: {message}")
        return False
    if message:
        print(f"    {message}")

    print(f"    ✓ [{patch['gate']}] 已从备份恢复。")
    return True


# ── 主逻辑 ────────────────────────────────────────────────────────────

def show_status(installations: list[Installation], selected_patches: list[dict]):
    print(f"\n检测到 {len(installations)} 个 Claude Code 安装：\n")
    for inst in installations:
        print(f"  {inst}")
        data = inst.target.read_bytes()
        for patch in selected_patches:
            status = get_patch_status(data, patch)
            has_backup = "有备份" if inst.backup_path(patch["backup_suffix"]).is_file() else "无备份"
            print(f"    {patch['name']:30s}  {STATUS_LABEL[status]}  {has_backup}")
        print()


def process_all(installations: list[Installation], selected_patches: list[dict], mode: str):
    for inst in installations:
        print(f"\n→ 处理: {inst}")
        # 多个 patch 只需一次重签名，先全部写入再签
        data = inst.target.read_bytes()
        any_changed = False

        for patch in selected_patches:
            if mode == "patch":
                ok = apply_patch(inst, patch)
            else:
                ok = restore_backup(inst, patch)
            if ok:
                any_changed = True

    print(f"\n完成。重启 claude 生效。")


def interactive_confirm(inst: Installation, selected_patches: list[dict], mode: str):
    action = "应用补丁" if mode == "patch" else "恢复备份"
    print(f"\n检测到 1 个安装: {inst}")
    data = inst.target.read_bytes()
    for patch in selected_patches:
        status = get_patch_status(data, patch)
        print(f"  {patch['name']:30s}  {STATUS_LABEL[status]}")

    try:
        confirm = input(f"\n是否{action}？(y/N): ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print("\n已取消。")
        return

    if confirm != "y":
        print("已取消。")
        return

    print()
    for patch in selected_patches:
        if mode == "patch":
            apply_patch(inst, patch)
        else:
            restore_backup(inst, patch)
    print(f"\n完成。重启 claude 生效。")


def main():
    print("=" * 60)
    print("  Claude Code Feature Gate 解锁补丁")
    print("=" * 60)
    print(f"  系统: {SYSTEM} | Python {platform.python_version()}")
    print()

    # ── 解析参数 ──
    mode = "patch"
    auto = False
    status_only = False
    patch_keys: list[str] = []

    args = sys.argv[1:]
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--restore":
            mode = "restore"
        elif arg == "--auto":
            auto = True
        elif arg == "--status":
            status_only = True
        elif arg == "--patch":
            i += 1
            while i < len(args) and not args[i].startswith("--"):
                patch_keys.append(args[i])
                i += 1
            continue
        i += 1

    # 默认补丁全部
    if not patch_keys or "all" in patch_keys:
        patch_keys = list(PATCHES.keys())

    selected_patches = []
    for key in patch_keys:
        if key not in PATCHES:
            print(f"未知补丁: {key}，可选: {', '.join(PATCHES.keys())}, all")
            sys.exit(1)
        selected_patches.append(PATCHES[key])

    print(f"  目标补丁: {', '.join(p['name'] for p in selected_patches)}")
    print()

    # ── 扫描安装 ──
    print("正在扫描 Claude Code 安装...")
    installations = find_all_installations()

    if not installations:
        print("\n未检测到任何 Claude Code 安装。")
        print("支持的安装方式: bun 官方安装 / npm -g / pnpm add -g")
        sys.exit(1)

    if status_only:
        show_status(installations, selected_patches)
        return

    if auto or len(installations) > 1:
        if not auto:
            show_status(installations, selected_patches)
        process_all(installations, selected_patches, mode)
    else:
        interactive_confirm(installations[0], selected_patches, mode)

    if not auto:
        try:
            input("\n按回车键退出...")
        except (EOFError, KeyboardInterrupt):
            pass


if __name__ == "__main__":
    main()