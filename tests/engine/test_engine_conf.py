"""engine/conf.py: who "me" is comes from config, read at call time."""
from __future__ import annotations

import copy
import os

import pytest

from dbox import config as config_mod
from dbox.engine import conf


def _cfg(**me):
    cfg = copy.deepcopy(config_mod.DEFAULTS)
    cfg["me"].update(me)
    return cfg


@pytest.fixture
def ada(tmp_path):
    st = conf.configure(_cfg(name="Ada", aliases=["Ada", "Ada Wu"], email="ada.wu@example.com",
                             lark_cli_open_id="ou_me_cli"), tmp_path)
    yield st
    conf.configure(copy.deepcopy(config_mod.DEFAULTS), tmp_path)


def test_is_me_accepts_stored_kan_key_and_me_key():
    assert conf.is_me({"who": "Kan", "kan": True})
    assert conf.is_me({"who": "Ada", "me": True})
    assert conf.is_me({"who": "我", "mine": True})      # what the built-in watchers write
    assert not conf.is_me({"who": "Bob", "kan": False})
    assert not conf.is_me(None)


def test_is_me_agrees_with_bucket_on_every_flag():
    from dbox import bucket
    for msg in ({"kan": True}, {"me": True}, {"mine": True}, {"kan": False}, {}):
        assert conf.is_me(msg) == bucket._is_me(msg), msg


def test_msg_time_reads_iso_and_space_alike():
    assert conf.msg_time("2026-12-09T14:31:00") == "2026-12-09 14:31:00"
    assert conf.msg_time(None) == ""


def test_me_actors_shared_with_bucket():
    from dbox import bucket
    assert conf.ME_ACTORS is bucket.ME_ACTORS
    assert "kan" in conf.ME_ACTORS and "me" in conf.ME_ACTORS


def test_address_regex_uses_aliases(ada):
    for text in ("Ada，帮看一下", "Ada Wu 我在等", "Hi Ada, quick one", "@Ada 看下"):
        assert ada.me_address_re.match(text), text
    for text in ("Ada 说可以", "Adam, hi", "Bob，帮看一下", "Ada's PR"):
        assert not ada.me_address_re.match(text), text


def test_at_regex_and_name_regex(ada):
    assert ada.me_at_re.search('<at user_id="ou_me_cli">Ada</at>')
    assert not ada.me_at_re.search('<at user_id="ou_other">Bob</at>')
    assert ada.name_re.search("assigned to ada.wu today")
    assert ada.search_query == "Ada"


def test_no_aliases_matches_nothing(tmp_path):
    st = conf.configure(_cfg(), tmp_path)
    assert st.me_name == "我"
    assert not st.me_address_re.match("我，看下")
    assert not st.name_re.search("anything")
    assert st.search_query == ""


def test_prompt_template_and_paths(ada, tmp_path):
    assert ada.P("给 {ME}{ME_ROLE} 出选项") == "给 Ada 出选项"
    assert ada.data == str(tmp_path / "items.json")
    assert ada.agent_db == str(tmp_path / "agent.db")
    env = ada.env()
    assert env["DBOX_DATA_DIR"] == str(tmp_path)
    assert env["PYTHONPATH"].split(":")[0] == ada.pkg_root


def test_model_falls_back_to_pool_order(tmp_path):
    cfg = _cfg()
    cfg["agent"]["model"] = ""
    cfg["models"] = {"claude": {"order": ["default", "big-model", "small-model"]}}
    st = conf.configure(cfg, tmp_path)
    assert (st.model, st.light_model) == ("big-model", "small-model")


def test_prompt_templates_render_without_leftover_placeholders(engine):
    """Every prompt / schema template goes through Settings.P: no `{ME}`, `{ATTACH}`... may reach the model."""
    import json
    import re

    from dbox.engine import agent, core, larkd

    leftover = re.compile(r'\{[A-Z][A-Z_]*\}')
    attach = os.path.join(engine.box, 'attachments')
    rendered = engine.P(agent.RUN_RULES) + engine.P(json.dumps(agent.RUN_SCHEMA, ensure_ascii=False))
    assert not leftover.findall(rendered)
    assert f'{attach}/<事项号>/' in rendered          # the same directory build_context lists files from
    for mod in (agent, core, larkd):
        for name, value in vars(mod).items():
            if name.startswith('__'):
                continue
            if isinstance(value, (dict, list)):
                value = json.dumps(value, ensure_ascii=False, default=str)
            if isinstance(value, str) and ('{ME' in value or '{ATTACH}' in value):
                assert not leftover.findall(engine.P(value)), f'{mod.__name__}.{name}'


def test_name_regex_is_case_insensitive_and_bounds_the_email_local_part(ada):
    assert ada.name_re.search("assigned to Ada.Wu today")
    assert ada.name_re.search("ping ADA about it")
    assert ada.name_re.search("cc ada.wu@example.com")
    assert ada.name_re.search("找ada.wu看下")                   # 紧挨中文也算
    assert not ada.name_re.search("see nevada.wuhan notes")      # 邮箱前缀嵌在别的词里不算
    assert not ada.name_re.search("token xada.wu2 rotated")
    assert not ada.name_re.search("Adam and Canada")
