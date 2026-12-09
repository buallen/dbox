"""[time] tz：引擎的「现在」、执行记录的时间戳、续跑窗口、死进程回收都按同一个时区算。

默认是本机时区；配了就按配置（如 Asia/Singapore）。这里把本机时区设成 UTC，
确认配了 Asia/Singapore 之后各处不再按本机时区算偏 8 小时。
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from dbox import config as config_mod
from dbox.engine import agent, core

SG = ZoneInfo("Asia/Singapore")


@pytest.fixture
def utc_machine():
    old = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()
    yield
    if old is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = old
    time.tzset()


@pytest.fixture
def sg(engine, reconfigure, utc_machine):
    return reconfigure(time={"tz": "Asia/Singapore"})


def _sg_stamp(delta=timedelta()):
    return (datetime.now(SG) + delta).strftime("%Y-%m-%d %H:%M")


def _dead_pid():
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


def _insert_run(**cols):
    with agent._runs_conn() as c:
        keys = ", ".join(cols)
        rid = c.execute(f"INSERT INTO runs({keys}) VALUES ({','.join('?' * len(cols))})", tuple(cols.values())).lastrowid
        c.commit()
    return rid


def test_default_is_the_machine_zone(engine, reconfigure, utc_machine):
    reconfigure(time={"tz": ""})
    assert core.now().utcoffset() == timedelta(0)


def test_configured_zone_drives_now_and_ts(sg):
    assert core.now().utcoffset() == timedelta(hours=8)
    got = datetime.strptime(core.ts(), "%Y-%m-%d %H:%M").replace(tzinfo=SG)
    assert abs((datetime.now(SG) - got).total_seconds()) < 120


def test_reap_reads_engine_stamps_in_the_configured_zone(sg):
    rid = _insert_run(item_id="D01", instruction="看一下", status="running", pid=_dead_pid(),
                      started_at=_sg_stamp(timedelta(minutes=-20)))
    assert rid in agent.reap_dead_runs()
    with agent._runs_conn() as c:
        finished = c.execute("SELECT finished_at FROM runs WHERE id=?", (rid,)).fetchone()[0]
    got = datetime.strptime(finished, "%Y-%m-%d %H:%M").replace(tzinfo=SG)
    assert abs((datetime.now(SG) - got).total_seconds()) < 120


def test_reap_keeps_a_run_that_just_started(sg):
    rid = _insert_run(item_id="D01", instruction="看一下", status="running", pid=_dead_pid(),
                      started_at=_sg_stamp(timedelta(minutes=-1)))
    assert rid not in agent.reap_dead_runs()


def test_resume_window_is_measured_in_the_configured_zone(sg):
    old = _insert_run(item_id="D01", instruction="看一下", status="failed", started_at=_sg_stamp(timedelta(hours=-8)),
                      finished_at=_sg_stamp(timedelta(hours=-7)), error="退出码 143")
    fresh = _insert_run(item_id="D02", instruction="看一下", status="failed", started_at=_sg_stamp(timedelta(hours=-2)),
                        finished_at=_sg_stamp(timedelta(hours=-1)), error="退出码 143")
    ids = [r["id"] for r in agent.resume_candidates(hours=6)]
    assert fresh in ids
    assert old not in ids


def test_lark_query_start_carries_the_configured_offset(engine, reconfigure, utc_machine, monkeypatch):
    seen = []
    monkeypatch.setattr(core, "lark_json", lambda args: (seen.append(args), ([], None))[1])
    reconfigure(time={"tz": ""})
    core.check_lark_chat({"chat": "oc_1"})
    reconfigure(time={"tz": "Asia/Singapore"})
    core.check_lark_chat({"chat": "oc_1"})
    starts = [a[a.index("--start") + 1] for a in seen]
    assert starts[0].endswith("+00:00") and starts[1].endswith("+08:00")


def test_unknown_zone_is_a_config_error():
    with pytest.raises(config_mod.ConfigError):
        config_mod._validate({"time": {"tz": "Mars/Olympus"}})


# ---- 留空时的本机时区：带夏令时规则的 ZoneInfo，按调用时取 ----

def test_local_zone_prefers_the_tz_environment_variable(tmp_path):
    z = config_mod.local_zone(env={"TZ": "America/New_York"}, localtime=str(tmp_path / "none"))
    assert getattr(z, "key", "") == "America/New_York"
    jan, jul = datetime(2026, 1, 15, tzinfo=z), datetime(2026, 7, 15, tzinfo=z)
    assert jan.utcoffset() != jul.utcoffset()                    # 有夏令时规则，不是固定偏移


def test_local_zone_reads_the_etc_localtime_link(tmp_path):
    real = tmp_path / "usr" / "share" / "zoneinfo" / "Europe" / "Berlin"
    real.parent.mkdir(parents=True)
    real.write_bytes(b"")
    link = tmp_path / "localtime"
    link.symlink_to(real)
    z = config_mod.local_zone(env={}, localtime=str(link))
    assert getattr(z, "key", "") == "Europe/Berlin"


def test_local_zone_falls_back_to_a_fixed_offset(tmp_path):
    z = config_mod.local_zone(env={}, localtime=str(tmp_path / "missing"))
    assert datetime.now(z).utcoffset() is not None


def test_empty_tz_follows_the_machine_at_call_time(engine, reconfigure, utc_machine):
    reconfigure(time={"tz": ""})
    assert core.now().utcoffset() == timedelta(0)
    os.environ["TZ"] = "Asia/Tokyo"                            # 常驻进程运行中本机时区变了
    time.tzset()
    assert core.now().utcoffset() == timedelta(hours=9)


# ---- 数据目录的时区标记 ----

def test_new_data_dir_gets_a_tz_marker(tmp_path):
    box = tmp_path / "box"
    assert config_mod.check_tz_marker(box, {"time": {"tz": "Asia/Singapore"}}) is None
    assert json.loads((box / "meta.json").read_text())["tz"] == "Asia/Singapore"


def test_new_data_dir_records_the_local_zone_when_tz_is_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Berlin")
    box = tmp_path / "box"
    assert config_mod.check_tz_marker(box, {"time": {"tz": ""}}) is None
    assert json.loads((box / "meta.json").read_text())["tz"] == "Europe/Berlin"


def test_old_data_without_marker_and_without_config_warns_and_does_not_guess(tmp_path):
    box = tmp_path / "box"
    box.mkdir()
    (box / "items.json").write_text('{"items": []}')
    warning = config_mod.check_tz_marker(box, {"time": {"tz": ""}})
    assert warning and "旧数据的时间没有时区标记" in warning and "[time] tz" in warning
    assert not (box / "meta.json").exists()


def test_old_data_with_configured_tz_gets_marked(tmp_path):
    box = tmp_path / "box"
    box.mkdir()
    (box / "agent.db").write_bytes(b"")
    assert config_mod.check_tz_marker(box, {"time": {"tz": "Asia/Singapore"}}) is None
    assert json.loads((box / "meta.json").read_text())["tz"] == "Asia/Singapore"


def test_every_command_warns_on_unmarked_old_data(tmp_path, monkeypatch, capsys):
    from dbox import cli
    monkeypatch.setattr(config_mod.paths, "config_file", lambda: tmp_path / "none.toml")
    box = tmp_path / "box"
    box.mkdir()
    (box / "items.json").write_text('{"version": 1, "items": []}')
    cli.main(["--data", str(box), "list", "--json"])
    assert "旧数据的时间没有时区标记" in capsys.readouterr().err


@pytest.mark.parametrize("zone,label", [("Asia/Singapore", "UTC+8"), ("Asia/Shanghai", "UTC+8"),
                                        ("Asia/Kolkata", "UTC+5:30"), ("America/Phoenix", "UTC-7"), ("UTC", "UTC+0")])
def test_prompt_time_zone_label(engine, reconfigure, zone, label):
    st = reconfigure(time={"tz": zone})
    assert st.tz_label == label
    assert st.P("时间一律 {TZ}") == f"时间一律 {label}"
