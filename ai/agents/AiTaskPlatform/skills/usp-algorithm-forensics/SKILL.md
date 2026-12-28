---
name: usp-algorithm-forensics
description: 排查 USP 算法 Actor 失联、规划无响应、路径返回后无法生成或接续车辆订单。
---

## 指南｜Ray 服务与 Actor 列表、存活及响应探测

在目标 USP 容器的算法 Python 环境执行。通过 GCS 列出各命名空间的命名实例，无需 Dashboard。只查列表时运行到 print(rows) 即可。需要探测时只对目标实例执行循环。

```python
import ray
ray.init(address="auto")
rows = ray.util.list_named_actors(all_namespaces=True)
print(rows)
for r in rows:
    try:
        actor = ray.get_actor(r["name"], namespace=r["namespace"])
        ray.get(actor.__ray_ready__.remote(), timeout=5)
        print(r, "可响应")
    except Exception as e:
        print(r, type(e).__name__, "探测未成功")
```

列表不含匿名实例。连接失败先确认目标集群和 Python 环境。探测成功也不能证明业务在推进，按实例核对最近的请求和响应。
- 汇总 GCS 状态、命名实例探测、死亡原因、日志源末条时间和最后一次匹配时间。探测超时只能确认本次未响应。日志末条时间只能确认最后一次写入。追查历史故障时，优先取故障窗口，当前探测只用于描述现状。
- 同名 Actor 可以有历史 DEAD 实例和当前可响应实例。分别陈述，使用工具提供的 namespace、PID 或实例标识核对。缺少实例或死亡时间时，保留不确定性。

## 指南｜规划返回后订单生成或接续失败

- 按车号、任务号和故障时间对齐 `base.task`、`base.robot` 和对应地图算法日志。优先检查路径请求是否收到响应，再定位订单生成、接续校验、下发或车辆应答。使用完整异常栈和对应的路径节点记录。
- 如果栈落在 `RobotOrderManager._format_edge` 且出现找不到避障模式，从失败路径提取连续的有向节点对。已有地图 JSON 或配置证据时，核对当前地图版本或哈希、边 ID、通用配置和 `robotTypes` 下对应车型的覆盖值。能同时对上路径和车型配置时，才指出具体边。只拿到日志时，给出待核对的节点和配置字段。
- 如果报首节点不匹配，分别比较节点 ID 和序号。节点相同且序号不同，继续找旧订单已释放的序号、新路径的首节点序号以及订单是新建还是接续的证据。
