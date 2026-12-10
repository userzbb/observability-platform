# 文档索引与写作规范

本目录是项目的公开文档，面向使用者、维护者与协作者。个人学习笔记等非项目资料不纳入仓库，统一保存在 `/root/DevOps/docs/observability-platform/`。

## 文档清单

| 文档 | 回答什么问题 | 什么时候更新 |
| --- | --- | --- |
| 根目录 `README.md` | 项目是什么、两种运行方式 | 入口、命令、版本变化 |
| [architecture.md](architecture.md) | 组件、抓取路径、告警生命周期、GitOps 归属 | 架构、规则、依赖变化 |
| [runbook.md](runbook.md) | 从空集群到可验证告警的完整步骤 | 环境、Chart、版本变化 |

## 写作规范

1. **面向第一次接手的人**：命令可直接复制，关键步骤写期望输出。
2. **写版本和日期**：K3s、Flux、Helm、Chart、镜像版本必须写。
3. **不写敏感信息**：钉钉 webhook/token、私钥一律用 `<...>` 占位。
4. **规则以真实指标为准**：新增告警前先用 PromQL 在 `/graph` 验证有数据，禁止凭记忆写指标名。
5. **单一事实源**：Chart 版本只写 `clusters/lab/observability.yaml`；compose 版本只写 `docker-compose.yml`。
6. **README 只做入口**：细节放 `docs/`。
7. **失败路径要写**：Flux 卡住、CRD 未就绪、webhook 502 的处理方式。
8. **代码与文档同一提交**：规则和清单变更必须带上对应文档。
9. **非项目资料不收进仓库**：个人笔记、草稿等放在仓库外，避免与项目文档混在一起。
