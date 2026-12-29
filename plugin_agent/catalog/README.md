# 接口目录（USP 产品接口文档 V2.5 + USP 对外接口文档·编排版）

- `curated_interfaces.json`：《USP 产品接口文档》V2.5（47 页）的 25 个接口（23 USP 提供 + 2 客户回调）。
- `curated_interfaces_orchestration.json`：《USP 对外接口文档·编排版》（38 页，2026-12-16）的 22 个接口（20 USP 提供 + 2 客户回调，id 前缀 `flow.`）。
- `build_catalog.py`：用两份 PDF 原文分别校验 curated 数据并合并生成 `usp_interface_catalog.json`。
- `usp_interface_catalog.json`：Agent 使用的最终目录（不要手改；改 curated 后重跑脚本）。

```bash
python plugin_agent/catalog/build_catalog.py \
  --pdf "<USP 产品接口文档.pdf>" \
  --pdf-orchestration "<USP接口文档-编排版.pdf>"
# 也可用环境变量 USP_INTERFACE_DOC_PDF / USP_ORCH_DOC_PDF
```

校验内容：
1. curated JSON 结构校验（必填字段、id 唯一、每个来源内 doc_section 唯一、danger 必须带说明）；
2. 每个接口的 method/path 必须能在对应 PDF 的对应页（及全文）找到；
3. 扫描 PDF 中出现的所有 `/api`、`/storagePlatform`、`/mapPlatform`、`/monitorPlatform`、`/TaskFlow` 路径，必须全部已登记（模板路径如 `{robotId}` 允许匹配具体示例值）；
4. 解析产品接口文档首页修订历史（V1.0 → V2.5）。

注意：产品接口 PDF 表格中部分单元格是叠字渲染（如 `uurrll //aappii//ttaasskkss`），脚本已做去重处理。
