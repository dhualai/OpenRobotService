# -*- coding: utf-8 -*-
"""vehicle_only 打标收窄（1218）单测。

company/vehicle_models/<车型>/ 下混有通用调度/车端文档（H1 不带车型代号）——
它们不该打 vehicle_only（否则常规提问被 must_not vehicle_only 过滤，库里有也搜不到）；
只有 H1 带车型代号（如 XQE）的车型专题文档保留 vehicle_only。
"""

from ai.ingestion.parsers.kb_markdown import KBDomainIngester, KBEntry


def _entry(source_file: str, title: str) -> KBEntry:
    return KBEntry(
        title=title, content="正文", sub_domain="vehicle_models/XQE", source_file=source_file, order=1
    )


def test_generic_doc_in_vehicle_models_not_vehicle_only(tmp_path):
    ing = KBDomainIngester(domain="company", kb_root=tmp_path)
    ch = ing.to_chunk(
        _entry(
            "vehicle_models/XQE/24_调度错误码大全.md",
            "调度系统机器人异常与问题诊断错误大全 / 适配层报错（机器人适配异常）——查地图",
        )
    )
    assert "vehicle_only" not in ch.payload


def test_model_specific_doc_keeps_vehicle_only(tmp_path):
    ing = KBDomainIngester(domain="company", kb_root=tmp_path)
    ch = ing.to_chunk(_entry("vehicle_models/XQE/30_实施.md", "XQE 下线调试与部署文档·实施 / 标识简介"))
    assert ch.payload.get("vehicle_only") is True


def test_vehicle_doc_without_vehicle_models_prefix_unaffected(tmp_path):
    ing = KBDomainIngester(domain="company", kb_root=tmp_path)
    ch = ing.to_chunk(
        _entry(
            "vehicle/xmover/vehicle_implementation/xqe_implementation.md",
            "仓储车型实施与下线调试手册（XQE/XQC/XSC/XS1） / 实施 / 标识简介",
        )
    )
    assert "vehicle_only" not in ch.payload
