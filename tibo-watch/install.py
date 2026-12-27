"""在已放置程序的服务器上，以管理员身份运行 python3 install.py --env-file <已有飞书配置路径>。"""
import argparse
import os
from pathlib import Path
import shlex
import subprocess

from notify import HOOK


def run(*args, **kwargs):
    subprocess.run(args, check=True, **kwargs)


def read_hook(envfile):
    for line in envfile.read_text().splitlines():
        key, sep, value = line.removeprefix("export ").partition("=")
        if key.strip() == "FEISHU_WEBHOOK_URL" and sep:
            values = shlex.split(value, comments=True)
            if len(values) == 1 and HOOK.fullmatch(values[0]):
                return values[0]
    raise SystemExit("未找到有效的飞书群机器人配置")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", type=Path, required=True)
    args = parser.parse_args()
    if os.geteuid() != 0 or Path(__file__).resolve().parent != Path("/opt/tibo-watch"):
        raise SystemExit("请在 /opt/tibo-watch 目录中以管理员身份安装")
    os.chdir("/opt/tibo-watch")
    units = ["tibo-watch.service", "tibo-watch.timer"]
    for unit in units:
        target = Path("/etc/systemd/system") / unit
        if target.exists() or target.is_symlink():
            raise SystemExit("检测到现有配置，未覆盖")
    hook = read_hook(args.env_file)
    run("systemd-analyze", "verify", *["./"+name for name in units])
    os.umask(0o077)
    config = Path("/etc/tibo-watch")
    config.mkdir(mode=0o700, exist_ok=True)
    if config.is_symlink() or config.stat().st_uid or config.stat().st_mode & 0o077:
        raise SystemExit("凭据目录须仅管理员可访问")
    cred = config / "feishu.cred"
    if cred.exists():
        raise SystemExit("凭据已存在，未覆盖")
    run("systemd-creds", "encrypt", "--with-key=host", "--name=feishu", "-", str(cred), input=hook.encode())
    for unit in units:
        run("install", "-m", "0644", unit, "/etc/systemd/system/" + unit)
    run("systemctl", "daemon-reload")
    run("systemctl", "enable", "--now", "tibo-watch.timer")
    run("systemctl", "start", "tibo-watch.service")


if __name__ == "__main__":
    main()
