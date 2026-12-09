"""dbox init：给 AI 执行的一次性设置，以及第一次运行 dbox 时自动设置（12-02）。"""
import json
import os
import stat
import subprocess
import sys
import tomllib


def _bin(tmp_path, *names):
    """A PATH with fake `claude`/`gh`/… executables only."""
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    for n in names:
        f = d / n
        f.write_text("#!/bin/sh\nexit 0\n")
        f.chmod(f.stat().st_mode | stat.S_IXUSR)
    return str(d)


def _run(tmp_path, args, path, stdin=None):
    env = {"HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / "cfg"), "XDG_DATA_HOME": str(tmp_path / "share"),
           "PATH": path + ":/usr/bin:/bin", "LANG": "en_US.UTF-8", "LC_ALL": "en_US.UTF-8"}
    return subprocess.run([sys.executable, "-m", "dbox", *args], capture_output=True, text=True,
                          env=env, input=stdin, timeout=60)


def test_init_picks_claude_when_present_and_writes_a_valid_config(tmp_path):
    proc = _run(tmp_path, ["init", "--json", "--github-user", "octo"], _bin(tmp_path, "claude", "codex"))
    report = json.loads(proc.stdout.strip().splitlines()[-1])
    assert report["agent"] == "claude" and report["config_written"] is True
    cfg = tomllib.loads((tmp_path / "cfg" / "dbox" / "config.toml").read_text())
    assert cfg["agent"]["pool"] == "claude" and cfg["models"]["claude"]["order"] == ["default"]
    assert cfg["github"]["user"] == "octo"
    assert cfg["claude"]["cli"].endswith("/bin/claude")          # absolute: survives a bare launchd PATH
    assert os.path.isdir(report["data_dir"])
    assert report["ok"] is True and proc.returncode == 0          # lark-cli / gh missing is optional


def test_init_with_only_codex_installed_asks_for_claude_code(tmp_path):
    """The engine drives Claude Code only: Codex alone is not enough."""
    proc = _run(tmp_path, ["init", "--json"], _bin(tmp_path, "codex"))
    report = json.loads(proc.stdout.strip().splitlines()[-1])
    assert proc.returncode == 2 and report["ok"] is False and "Claude Code" in report["error"]
    assert not (tmp_path / "cfg" / "dbox" / "config.toml").exists()


def test_init_without_any_agent_says_what_to_install(tmp_path):
    proc = _run(tmp_path, ["init", "--json"], _bin(tmp_path))
    report = json.loads(proc.stdout.strip().splitlines()[-1])
    assert proc.returncode == 2 and report["ok"] is False and "Claude Code" in report["error"]
    assert not (tmp_path / "cfg" / "dbox" / "config.toml").exists()


def test_init_never_overwrites_without_force(tmp_path):
    path = _bin(tmp_path, "claude")
    _run(tmp_path, ["init", "--json"], path)
    cfg_file = tmp_path / "cfg" / "dbox" / "config.toml"
    cfg_file.write_text(cfg_file.read_text() + "\n# my edit\n")
    report = json.loads(_run(tmp_path, ["init", "--json"], path).stdout.strip().splitlines()[-1])
    assert report["config_written"] is False and "# my edit" in cfg_file.read_text()
    report = json.loads(_run(tmp_path, ["init", "--json", "--force"], path).stdout.strip().splitlines()[-1])
    assert report["config_written"] is True and "# my edit" not in cfg_file.read_text()


def test_doctor_checks_claude_code(tmp_path):
    path = _bin(tmp_path, "claude")
    _run(tmp_path, ["init", "--json"], path)
    proc = _run(tmp_path, ["doctor"], path)
    assert proc.returncode == 0, proc.stdout
    assert "agent (claude)" in proc.stdout


def test_first_launch_sets_itself_up_then_opens_the_ui(tmp_path):
    import pty
    import select
    import signal
    import time

    path = _bin(tmp_path, "claude")
    pid, fd = pty.fork()
    if pid == 0:
        os.environ.update({"HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
                           "XDG_DATA_HOME": str(tmp_path / "share"), "PATH": path + ":/usr/bin:/bin",
                           "LANG": "en_US.UTF-8", "LC_ALL": "en_US.UTF-8", "TERM": "xterm-256color",
                           "DBOX_NO_SPLASH": "1", "DBOX_LANG": "zh"})
        os.execv(sys.executable, [sys.executable, "-m", "dbox"])
    out = b""

    def pump(sec):
        nonlocal out
        end = time.time() + sec
        while time.time() < end:
            r, _, _ = select.select([fd], [], [], 0.1)
            if r:
                try:
                    out += os.read(fd, 65536)
                except OSError:
                    return

    try:
        pump(6)
        text = out.decode("utf-8", "ignore")
        assert "第一次运行 dbox" in text and "按回车进入 dbox" in text
        assert (tmp_path / "cfg" / "dbox" / "config.toml").exists()
        os.write(fd, b"\r")
        pump(4)
        assert "轮到我" in out.decode("utf-8", "ignore")       # the UI came up after Enter
    finally:
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)


def test_set_config_value_keeps_everything_else(tmp_path, monkeypatch):
    from dbox import cli, paths
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text('lang = "en"\n[agent]\npool = "gpt"\n[models.gpt]\norder = ["default"]\n'
                        '[lark]\napp_id = "cli_x"\n')
    monkeypatch.setattr(paths, "config_file", lambda: cfg_file)
    cli.set_config_value("lark", "user_id", "ou_example")
    cfg = tomllib.loads(cfg_file.read_text())
    assert cfg["lark"] == {"app_id": "cli_x", "user_id": "ou_example"}
    assert cfg["lang"] == "en" and cfg["agent"]["pool"] == "gpt" and cfg["models"]["gpt"]["order"] == ["default"]


def test_whoami_asks_the_dbox_app_for_the_owners_open_id(monkeypatch):
    from dbox.lark import client as lark_client
    seen = {}

    def transport(method, url, headers, body):
        if url.endswith("/auth/v3/tenant_access_token/internal"):
            return {"code": 0, "tenant_access_token": "t", "expire": 7200}
        seen.update(method=method, url=url, body=json.loads(body))
        return {"code": 0, "data": {"user_list": [{"email": "me@example.com", "user_id": "ou_example"}]}}

    c = lark_client.LarkClient({"lark": {"app_id": "cli_x", "app_secret_cmd": "echo s"}}, transport=transport)
    assert c.open_id_by_email("me@example.com") == ("ou_example", None)
    assert "batch_get_id?user_id_type=open_id" in seen["url"] and seen["body"] == {"emails": ["me@example.com"]}
