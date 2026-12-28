---
name: usp-algorithm-forensics
description: 排查 USP 算法 Actor 失联、规划无响应、路径返回后无法生成或接续车辆订单。
---

## 指南｜Ray 服务与 Actor 列表、存活及响应探测

在 Linux 宿主机或 WSL 终端直接复制下面一行，列出 GCS 当前标记为 ALIVE 的实例和 PID，不依赖 Dashboard。示例容器为 usp_app，名称不同时先用 `docker ps --format '{{.Names}}'` 确认再替换。已经进入容器则去掉 `docker exec usp_app ` 前缀。

```bash
docker exec usp_app /opt/conda-envs/usp-algorithm/bin/python -c 'import ray; ray.init(address="auto", logging_level="ERROR"); from ray._private.state import actors; print("NAME/CLASS PID"); print(*(str(a.get("Name") or a.get("ActorClassName") or i)+" "+str(a.get("Pid")) for i,a in actors().items() if a["State"]=="ALIVE"), sep="\n")'
```

仅查询存活列表时用上面一行即可。首列优先显示名称，匿名实例显示类名或 ID。只有表头表示本次查询没有返回 ALIVE 行。该私有状态接口已在 Ray 2.49.1 验证，版本不兼容或连接报错不能判定实例死亡。

如需进一步验证命名实例能否响应，在宿主机 Bash 完整粘贴以下命令（含末行 PY）。逐个探测，每个最多等待 5 秒。

```bash
docker exec -i usp_app /opt/conda-envs/usp-algorithm/bin/python - <<'PY'
import ray
ray.init(address="auto", logging_level="ERROR")
rows = ray.util.list_named_actors(all_namespaces=True)
for r in rows:
    try:
        actor = ray.get_actor(r["name"], namespace=r["namespace"])
        ray.get(actor.__ray_ready__.remote(), timeout=5)
        print(r, "可响应")
    except Exception as e:
        print(r, type(e).__name__, "探测未成功")
PY
```

正常时同一命名空间下的目标实例显示“可响应”。探测不含匿名实例。连接异常先确认目标集群和 Python 环境。探测成功也不能证明业务在推进，按实例核对最近的请求和响应。
- 汇总 GCS 状态、命名实例探测、死亡原因、日志源末条时间和最后一次匹配时间。探测超时只能确认本次未响应。日志末条时间只能确认最后一次写入。追查历史故障时，优先取故障窗口，当前探测只用于描述现状。
- 同名 Actor 可以有历史 DEAD 实例和当前可响应实例。分别陈述，使用工具提供的 namespace、PID 或实例标识核对。缺少实例或死亡时间时，保留不确定性。

## 指南｜规划返回后订单生成或接续失败

在 Linux 宿主机 Bash 粘贴整段，按提示输入订单号或车号。示例容器 usp_app。先按车号定位订单，再用订单号复查。

```bash
read -rp '订单号或车号：' key && [ -n "$key" ] && docker exec -w /home/ubuntu/usp usp_app sh -c '
for f in base/src/log/task.debug.log base/src/log/robot.debug.log /usp_algorithm_logs/DYNAMIC_MAP-USPA-LOGS-/debug_logs.log; do
  echo "== $f =="
  tail -c 2097152 "$f" | grep -aF -- "$1" | tail -n 12 | cut -c1-500
done' sh "$key"
```

正常时同一轮路径更新能对上 Base 接收、订单生成或接续、发送与车辆应答。异常时对比 task_node_id、updateId 和订单序号，路径已返回但未发车先查接续校验。每文件仅查末尾 2 MiB，最多 12 条，每条前 500 字符。无匹配先核时间、轮转文件和跨平台编号。

- 按车号、任务号和故障时间对齐 `base.task`、`base.robot` 和对应地图算法日志。优先检查路径请求是否收到响应，再定位订单生成、接续校验、下发或车辆应答。使用完整异常栈和对应的路径节点记录。
- 如果栈落在 `RobotOrderManager._format_edge` 且出现找不到避障模式，从失败路径提取连续的有向节点对。已有地图 JSON 或配置证据时，核对当前地图版本或哈希、边 ID、通用配置和 `robotTypes` 下对应车型的覆盖值。能同时对上路径和车型配置时，才指出具体边。只拿到日志时，给出待核对的节点和配置字段。
- 如果报首节点不匹配，分别比较节点 ID 和序号。节点相同且序号不同，继续找旧订单已释放的序号、新路径的首节点序号以及订单是新建还是接续的证据。
