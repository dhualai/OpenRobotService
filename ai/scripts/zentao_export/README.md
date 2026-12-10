# 禅道 → USP 版本历史 KB 导出工具

把禅道「USP大调度平台」（product id = 1）的构建、需求、Bug 导出为知识库文档。

## 1. 从禅道导出 TSV

禅道运行在 125.122.97.107:8082 的 Docker 容器 `zentao` 内（MariaDB，root/123456）。
用 `q_*.sql` 查询，通过容器内 mysql 客户端导出（`--batch` 为 TSV）：

```bash
PW=$(python -c "import json;print(json.load(open(r'C:\Users\PAJ26020\.openrobotservice\deploy_config.json'))['sudo_password'])")
for n in builds releases stories bugs modules; do
  printf '%s\n' "$PW" | ssh 125.122.97.107 \
    "sudo -S -p '' bash -c 'docker exec -i zentao mysql -uroot -p123456 zentao \
     --default-character-set=utf8mb4 --batch < /tmp/q_${n}.sql'" > "zt_${n}.tsv"
done
```

（先把 `q_*.sql` scp 到服务器 `/tmp/`；端口 8802。）

## 2. 生成 Markdown

```bash
python gen_docs.py
```

输出到 `out/版本历史/`：

- 76 个版本文件（如 `2026-11-20 v2.10.3 功能与问题.md`），一个版本一个文件：
  文件名按构建日期排序，正文含「新增与优化功能」「修复的问题」「其他缺陷处理」。
- `USP功能首次支持版本索引.md`：532 个功能，一个功能一个 `##`，
  标题格式「功能名 — vX.Y.Z 起支持」，带口语别名，专供功能/版本问答命中。
- `USP版本速览索引.md`：每个版本一段摘要（新增功能 + 主要修复），给 bug 关键词命中。
- `USP版本号速查.md`：每个版本只有一行「新增 N 项、修复 M 项」，给「vX 更新了什么」命中。
- `../usp_version_history.json`：结构化备份。

## 2.5 生成版本查询 Skill 的数据

```bash
python build_skill_data.py \
  ../usp_version_history.json \
  ../../agents/AiDiagnosisPlatform/skills/data/usp_version_history.json
```

`usp_version_lookup` Skill 运行时读这份 JSON（功能首次支持版本 + Bug 修复版本 +
版本汇总），**不依赖知识库向量检索**。每周随禅道导出刷新后，和 AI 代码一起部署。

pipeline 每轮诊断还会调用 `build_reference_block()` 做 always-on 版本增强：
强匹配功能/Bug 时把紧凑的「版本参考」块追加到检索资料，由主 LLM 结合知识库
自行组织回答；普通配置/故障问法不注入。规划器是否选中 Skill 不影响这条链路。

## 3. 放入知识库并入库

把 `out/版本历史/*.md` 放到 `kb/team/USP/release_notes/版本历史/`，然后在服务器跑：

```bash
cd /data/apps/OpenRobotService
HF_HUB_OFFLINE=1 /data/workspace/ai/bin/python -m ai.ingestion.ingest_all --domain team
```

`ingest_all` 会重建 team 集合并自动切换生产指针；测试环境指针需手工同步：

```bash
printf '%s' <新集合名> > /data/apps/TestOpenRobotService/ai/kb/active_team_collection.txt
```

## 口径说明

- 需求归属版本 = `zt_build.stories` 中当前关联的构建；一个需求可能跨多个构建，
  以最早关联的构建为「首次支持版本」。
- Bug 归属版本 = `zt_bug.resolvedBuild`（解决版本），只把 `resolution=fixed`
  记为「已修复」，其余（设计如此/不修复/无法复现等）单列「其他缺陷处理」。
- 禅道只记录已关联构建的条目；未列出的功能不代表该版本一定不支持。
