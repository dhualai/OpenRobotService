# -*- coding: utf-8 -*-
"""手册/FAQ 切块回归：真实 ### 子标题优先，命令/路径行不能当子标题。"""
from __future__ import annotations

from pathlib import Path

from ai.ingestion.parsers.kb_markdown import KBDomainIngester


def _ing(tmp_path: Path) -> KBDomainIngester:
    return KBDomainIngester(domain="team", kb_root=tmp_path)


def test_manual_h3_sections_preferred_over_command_short_lines(tmp_path):
    long_win = ("这里是 Windows 部署的详细说明文字，包含镜像参数、网络模式与验证步骤。" * 60)
    manual = (
        "# USP 实施与操作手册\n\n"
        "## **0.1 文档信息**\n\n说明\n\n"
        "## **1.8 部署USP**\n\n"
        "### **1.8.1 物理机部署（Ubuntu）**\n\n"
        "1. 解压离线包\n\ntar -xzf usp-encrypt-v2.x.x.tar.gz\n\n"
        "cd offline_deploy\n\nsudo bash deploy.sh v2.x.x\n\nip a\n\n"
        "### **1.8.2 物理机部署（Windows）**\n\n"
        "**安装 WSL2**\n\nsystemctl status\n\n"
        f"{long_win}\n\n"
        "docker create \\\n--name usp_app \\\n-p 8080:80\n\n"
        "workspace/\n\n└── offline_deploy/\n\n"
        "### **1.8.3 虚拟机部署**\n\n"
        "sudo -i\n\ncd /path/to/offline_deploy\n\nbash deploy_fresh.sh v2.x.x\n"
    )
    entries = _ing(tmp_path)._split_manual(manual, "USP/manual", "USP/manual/manual.md")
    titles = [e.title for e in entries]
    assert any("1.8.1 物理机部署（Ubuntu）" in t for t in titles)
    assert any("1.8.2 物理机部署（Windows）" in t for t in titles)
    assert any("1.8.3 虚拟机部署" in t for t in titles)
    # 命令、路径、目录树不能再变成 chunk 标题
    for bad in ("systemctl status", "ip a", "workspace/", "docker create"):
        assert not any(bad in t for t in titles), f"{bad} 被误当成标题: {titles}"
    # 长 Windows 段按 prompt 截断上限拆开，每块都在 1500 字以内
    win_chunks = [e for e in entries if "1.8.2 物理机部署（Windows）" in e.title]
    assert len(win_chunks) >= 2
    assert all(len(e.content) <= 1500 for e in entries)
    assert any("tar -xzf usp-encrypt" in e.content for e in entries)


def test_manual_bullets_still_split_flat_item_names(tmp_path):
    body = "机器人操作说明。\n\n"
    for name in ("取消任务", "暂停车辆", "解除车辆", "禁用车辆"):
        body += f"- {name}\n\n  - {name}的详细说明：{('操作背景与影响说明。' * 70)}\n\n"
    manual = (
        "# USP 实施与操作手册\n\n## **0.1 文档信息**\n\n说明\n\n"
        f"## **2.3 机器人操作**\n\n{body}"
    )
    entries = _ing(tmp_path)._split_manual(manual, "USP/manual", "USP/manual/manual.md")
    titles = [e.title for e in entries]
    assert any(t.endswith(" > 取消任务") for t in titles)
    assert any(t.endswith(" > 暂停车辆") for t in titles)
    assert all(len(e.content) <= 1500 for e in entries)


def test_manual_long_instruction_bullets_not_used_as_titles(tmp_path):
    body = "前提说明。\n\n"
    for i in range(6):
        body += f"- 进入【外设】→【外设管理】页面，点击新增并配置第 {i} 项动作参数和状态地址\n\n"
    manual = (
        "# USP 实施与操作手册\n\n## **0.1 文档信息**\n\n说明\n\n"
        f"## **7.8 通用外设对接与验收**\n\n{body}\n" + "\n\n".join(["补充说明文字。" * 20] * 12)
    )
    entries = _ing(tmp_path)._split_manual(manual, "USP/manual", "USP/manual/manual.md")
    assert entries
    assert all("进入【外设】" not in e.title for e in entries)
    assert all(len(e.content) <= 1500 for e in entries)


def test_faq_lead_in_merged_into_first_question_not_fake_chunk(tmp_path):
    faq = (
        "# USP 常见问题\n\n"
        "> **版本适用**：内容按 USP v2.11.2 核对（2026-12-16）。旧版本页面入口可能有差异。\n\n"
        "## USP部署与启动\n\n"
        "### USP部署有哪几种方式？\n"
        "共三种部署方式。\n\n"
        "### 调度系统的 MQTT 端口是多少？\n"
        "默认 1883。\n"
    )
    entries = _ing(tmp_path)._split_faq(faq, "USP/faq", "USP/faq/faq.md")
    assert [e.title for e in entries] == [
        "USP 常见问题 / USP部署与启动 / USP部署有哪几种方式？",
        "USP 常见问题 / USP部署与启动 / 调度系统的 MQTT 端口是多少？",
    ]
    assert "版本适用" in entries[0].content
