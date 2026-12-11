# Allure CLI 下载 429 修复

[Deploy #259 的日志](https://github.com/dhualai/OpenRobotService/actions/runs/48691823228/job/149670059851#step:2:1)记录了构建报告容器时下载 Allure 2.44.0 的 HTTP 429。发布作业和测试站健康检查另行完成。

Deploy 和 Test Gate 改为在 Runner 上用已有 JDK 运行 Allure 2.44.0。主下载源为 npm，备用为 Maven Central 同版本发行包。每个来源都有固定 SHA-256 和有上限的下载重试，摘要通过后才解包。 [Allure 官方 npm 安装说明](https://allurereport.org/docs/v2/install-for-nodejs/)

生成后的产物仍使用 `allure-history/<运行编号>/index.html`、相对跳转的根入口和 `last-history/`。有既有历史输入时，生成目录保留含本次在内的最近 20 份。Test Gate 在回放旧部署提交时从当前工作流的模板检出获取生成脚本。

## 隔离自测

- 使用已验证摘要的官方 npm 包生成报告。对主源模拟 HTTP 429 后，使用官方 Maven 包再生成一份报告。两份均显示 5 条用例和 3 份附件。
- 已验证趋势输入沿用、Pages 目录归属和失败时的临时文件清理。报告与通知相关测试共 162 条通过。
