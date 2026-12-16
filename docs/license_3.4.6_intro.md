
1. **`services-3.4.6-202611061407.jar` 直接存在**
   - 位于 `app.jar` 内部路径：`BOOT-INF/lib/services-3.4.6-202611061407.jar`（987,734 字节）。
2. **`rest-3.4.6-202611061407` 就是外层 `app.jar` 本身**
   - `app.jar` 是 Spring Boot 3.5.10 打包的可执行 Fat JAR，`BOOT-INF/lib/` 中没有单独的 `rest-*.jar`，因为 `rest` 模块作为主启动模块被打进了外层 `app.jar` 的 `BOOT-INF/classes/com/alx/service/rest/` 中。
   - `META-INF/MANIFEST.MF` 实测字段：
     - `Implementation-Title: rest`
     - `Implementation-Version: 3.4.6-202611061407`
     - `Start-Class: com.alx.service.rest.Application`

### 附：`app.jar` 内全部同批次自研模块清单（`3.4.6-202611061407` 共 13 个依赖 JAR + 外层 `rest`）

| 路径 | 大小（字节） | 说明 |
| :--- | ---: | :--- |
| `app.jar`（`BOOT-INF/classes/com/alx/service/rest/`） | 505,200,740 | 主模块 `rest-3.4.6-202611061407`（Spring Boot Fat JAR） |
| `BOOT-INF/lib/services-3.4.6-202611061407.jar` | 987,734 | 对应你问的 `services-*` |
| `BOOT-INF/lib/business-3.4.6-202611061407.jar` | 2,541,925 | 核心业务逻辑 |
| `BOOT-INF/lib/datamodel-3.4.6-202611061407.jar` | 1,632,240 | 数据模型 |
| `BOOT-INF/lib/api-3.4.6-202611061407.jar` | 460,825 | API 契约/DTO |
| `BOOT-INF/lib/open-3.4.6-202611061407.jar` | 200,616 | `/open/*` 开放接口模块 |
| `BOOT-INF/lib/api-mapper-3.4.6-202611061407.jar` | 96,680 | API 映射层 |
| `BOOT-INF/lib/execution-3.4.6-202611061407.jar` | 80,475 | 实验执行调度 |
| `BOOT-INF/lib/repository-3.4.6-202611061407.jar` | 79,338 | 持久化仓储层 |
| `BOOT-INF/lib/security-3.4.6-202611061407.jar` | 57,629 | 鉴权与安全 |
| `BOOT-INF/lib/meta-3.4.6-202611061407.jar` | 39,197 | 元数据定义 |
| `BOOT-INF/lib/socket-3.4.6-202611061407.jar` | 25,839 | WebSocket 通信 |
| `BOOT-INF/lib/exception-3.4.6-202611061407.jar` | 8,477 | 异常定义 |
| `BOOT-INF/lib/localization-3.4.6-202611061407.jar` | 3,252 | 多语言资源 |

此外，`BOOT-INF/lib/` 中仍沿用了两个 `3.4.3` 编号的底层包：`nonmaven-alx-lib-3.4.3-6a38ded0.jar`（758,425 字节）和 `nonmaven-alx-model-3.4.3-6a38ded0.jar`（345,424 字节）。

Ran search app.jar config and license entries
Analyzed docker-compose.yml:L1-40
Analyzed docker-compose-developer-edition.yml.j2:L1-63
Analyzed README.md:L1-18
Ran extract official license help docs, config, and OpenAPI endpoints · Exited with code 1
Ran extract official license help docs, config, and OpenAPI endpoints · Exited with code 1
Ran extract official license help docs, config, and OpenAPI endpoints
Ran read built-in license management docs and API schemas
Ran read admin settings and server activation help pages

Server 版启动后直接跳登录页而不弹许可向导，是因为它的许可机制与桌面单机版不同：**Server 版的许可不是按“机器”在启动时激活，而是由管理员登录后绑定外部的 Team License Server（TLS），再按“用户”从浮动许可池中分配或租用。**

以下均已直接核验本地留存包 [app.jar](file:///c:/AI/Anylo/software/extracted/backend-alx/app/app.jar) 内置帮助文档（`team-license.html`、`anylogistix-server-pro.html`、`administrator-settings.html`、`licenses.html`）与 [openapi.json](file:///c:/AI/Anylo/software/extracted/openapi.json)：

### 1. 前置前提：必须独立部署 Team License Server（TLS）
- 官方内置说明明确指出：`anyLogistix Professional Server` **强制依赖 Team License Server 管理用户许可**（不能直接用单机 Activation Key 替代），且当前 [docker-compose.yml](file:///c:/AI/Anylo/software/deploy/docker-compose.yml) 中仅包含 `backend`、`frontend`、`postgres` 三个容器，**不包含 TLS**，也没有通过环境变量传入许可文件的入口。
- 实际使用时，需要先在局域网或本机独立安装并激活官方的 **Team License Server**（导入团队许可证，默认监听端口 `8443`）。

### 2. 在 Server 中引入许可的 3 个步骤
1. **用初始管理员账号登录（管理员登录本身不消耗许可）**
   - 浏览器打开 Server 地址（如 `http://localhost:80`）。
   - 使用内置管理员凭据登录（见 `team-license.html`，官方建议登录后立即改密）：
     - Email / 用户名：`server_admin`
     - 初始密码：`Drop:TheBase`
2. **绑定 Team License Server 地址**
   - 登录后在顶部菜单点击 **Help → Admin settings**。
   - 填入 **Team License Server address**（TLS 所在主机的 IP 或主机名）与 **Port**（默认 `8443`）并保存。
   - 对应后端接口为 `POST /api/v1/license/server`，请求体为 `{"server": "<TLS地址>", "port": 8443}`（注：后续若要修改 TLS 地址，需先回收全部已分配许可）。
3. **将许可分配给用户或由用户/API 租用**
   - **管理员分配**：进入控制面板 **LICENSES** 或 **USERS** 标签页，为具体用户点击 **Assign license**（对应 `POST /api/v1/license/server/{userId}` / `POST /api/v1/license/server/users`）；不用时可点击 **Revoke license** 归还至许可池（`POST /api/v1/license/drop/{userId}`）。
   - **普通用户自助租用**：新建的普通用户登录后，若尚未持有许可，界面会自动弹出 **License activation wizard**，点击 **Get License** 即可直接从管理员已配置好的 TLS 池中租用 1 个浮动许可（用户端无需填写 TLS 地址）。
   - **OpenAPI 批跑调用**：通过 `/open/*` 自动化调用时，需先调用 `POST /api/v1/open/user/license/pick` 占取许可，任务结束后调用 `POST /api/v1/open/user/license/drop` 释放。