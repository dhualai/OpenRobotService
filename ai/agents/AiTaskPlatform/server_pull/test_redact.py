"""脱敏测试：该藏的藏住，不该动的（IP / 车号 / 任务号 / 时间戳）原样保留。"""
from __future__ import annotations

import pytest

from ai.agents.AiTaskPlatform.server_pull.redact import redact_entries, redact_text


@pytest.mark.parametrize("raw,secret", [
    ("login password=Abc12345 ok", "Abc12345"),
    ("login password: Abc12345 ok", "Abc12345"),
    ('{"password": "Abc12345", "user": "a"}', "Abc12345"),
    ("passwd='Abc12345'", "Abc12345"),
    ("api_key=sk-live-123456789", "sk-live-123456789"),
    ("access-key = AKIA1234567890", "AKIA1234567890"),
    ("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig", "eyJhbGciOiJIUzI1NiJ9"),
    ("mysql://root:Pa55w0rd@10.0.0.5:3306/db", "Pa55w0rd"),
    ("token=abcdef123456&x=1", "abcdef123456"),
])
def test_secrets_are_masked_but_key_name_stays(raw, secret):
    out, n = redact_text(raw)
    assert secret not in out and n >= 1
    assert "***" in out or "已隐藏" in out


def test_key_name_is_kept_so_model_knows_a_field_was_hidden():
    out, _ = redact_text("password=Abc12345")
    assert out == "password=***"


def test_private_key_block_is_removed():
    raw = "x\n-----BEGIN RSA PRIVATE KEY-----\nMIIEow\nabc\n-----END RSA PRIVATE KEY-----\ny"
    out, n = redact_text(raw)
    assert "MIIEow" not in out and "已隐藏私钥" in out and n == 1
    assert out.startswith("x\n") and out.endswith("\ny")


def test_phone_and_email_are_masked():
    out, n = redact_text("联系人 13812345678 邮箱 zhang.san@example.com")
    assert "13812345678" not in out and "zhang.san@example.com" not in out and n == 2


@pytest.mark.parametrize("keep", [
    "2026-12-03 22:20:00,955 [INFO] XQE-2 任务 34156 下发",
    "连接 10.10.10.202:22 成功",
    "robot 1004 pathId=None task_node_id=3",
    "epoch 1764778800123 毫秒时间戳",          # 13 位，不能被当成手机号
    "task_id=12345678901234",                    # 14 位长数字不是手机号
    "version 1.3.12345678901",                   # 点号相邻的长数字不是手机号
])
def test_diagnostic_facts_are_left_alone(keep):
    out, n = redact_text(keep)
    assert out == keep and n == 0


def test_tokens_in_normal_words_are_not_mangled():
    # 含 token 一词但不是凭据赋值：不动
    text = "tokenizer loaded, passwords policy reloaded"
    assert redact_text(text)[0] == text


def test_redact_entries_counts_total_without_leaking_values():
    out, n = redact_entries(["password=a1b2c3d4", "clean line", "token=zzzzzzzz"])
    assert n == 2 and out[1] == "clean line"
    assert "a1b2c3d4" not in "".join(out) and "zzzzzzzz" not in "".join(out)


def test_empty_input_is_safe():
    assert redact_text("") == ("", 0)
    assert redact_text(None) == ("", 0)
    assert redact_entries([]) == ([], 0)
