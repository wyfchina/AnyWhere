# 技术参考产物目录（`software/`）

本目录存放前期对 anyLogistix Professional Server（`3.4.6-202611061407`）进行部署验证与结构分析后留存的**只读技术参考产物**，仅供接口字段核对与集成架构参考。

## 目录内容说明

| 路径 | 内容 | 追踪策略 |
| :--- | :--- | :--- |
| `software/anylogistix-pro-server-setup/` | 官方 Linux Ansible 安装包解包文件（含 `install_server_alx.yml` 与 `docker-compose-developer-edition.yml.j2`） | 仅参考部署拓扑 |
| `software/deploy/` | 本地验证期间渲染的 `docker-compose.yml` 等价部署配置 | `pgdata/` 已忽略 |
| `software/extracted/openapi.json` | 从本地运行的 Server `3.4.6` 实测导出的 OpenAPI 3.1.0 全量规范（412 个路径、47 个标签） | 保留供接口开发核对 |
| `software/extracted/backend-alx/`、`frontend-alx/`、`app_jar_configs/` | 提取的容器应用层与配置参考（含 `application.yml`、`default.conf`、`aux_data.sqlite` 等） | 大体积产物已在 `.gitignore` 忽略 |
| `software/images/`、`*.tar`、`*.tar.gz` | 本地导出的 OCI 镜像布局与原始归档包 | 已在 `.gitignore` 忽略 |

## 使用红线

1. **只读参考**：严禁修改 `software/extracted/openapi.json` 等参考产物。
