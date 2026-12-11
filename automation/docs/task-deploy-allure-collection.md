# Deploy #253 的 Allure 报告收集修复

[Deploy #253](https://github.com/dhualai/OpenRobotService/actions/runs/48479491307) 的测试站发布和健康检查通过。Allure 汇总将多组结果批量复制到同一目录，遇到重名的 `categories.json`、`environment.properties` 和 `executor.json` 后退出。

测试环境的 Deploy 报告按产物分目录下载，复用 Test Gate 的 Allure 汇总函数。报告保留各组结果及其附件，以部署计划解析出的分支和提交生成统一元数据。部署作业与企微报告请求仍使用各自原有的依赖。

## 隔离自测

- 使用五组 pytest Allure 结果，每组都包含三份同名元数据。旧收集命令返回 1，报出文件名冲突。
- 执行修复后的工作流收集命令，以 Allure CLI 2.43.0 生成 HTML。报告完整记录 5 条样例结果，其中 3 条通过、1 条预设失败、1 条预设跳过。3 份附件可从对应的报告记录读取，版本与运行编号也已核对。
- 报告与通知回归共 144 条通过。本次验证在本地执行。
