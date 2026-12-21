# 接口目录（USP 产品接口文档 V2.5）

- `curated_interfaces.json`：人工对照 PDF 整理的结构化元数据（接口、字段、示例、注意事项、危险标记）。
- `build_catalog.py`：用 PDF 原文校验 curated 数据并生成 `usp_interface_catalog.json`。
- `usp_interface_catalog.json`：Agent 使用的最终目录（不要手改；改 curated 后重跑脚本）。

```bash
python plugin_agent/catalog/build_catalog.py \
  --pdf "<USP 产品接口文档.pdf>"        # 或设置环境变量 USP_INTERFACE_DOC_PDF
```

校验内容：
1. curated JSON 结构校验（必填字段、id/section 唯一、danger 必须带说明）；
2. 每个接口的 method/path 必须能在 PDF 对应页（及全文）找到；
3. 扫描 PDF 中出现的所有 `/api`、`/storagePlatform`、`/mapPlatform` 路径，必须全部已登记；
4. 解析首页修订历史（V1.0 → V2.5）。

注意：PDF 表格中部分单元格是叠字渲染（如 `uurrll //aappii//ttaasskkss`），脚本已做去重处理。
