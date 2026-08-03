## 先决条件

工作目录下添加`start.sh`:

```sh
pip install -U tg-signer

# 首次配置时使用，后续注释掉
sleep infinity

# 配置完成后取消注释
# tg-signer run mytasks
```

## 使用预构建镜像

发布版本会同步到 GitHub Container Registry：

- `ghcr.io/amchii/tg-signer:<tag>`
- `ghcr.io/amchii/tg-signer:latest`（当推送合法 Docker tag 格式的 Git tag，例如 `v0.0.0`、`0.0.0`、`v0.0.0-beta` 时更新）
- `ghcr.io/amchii/tg-signer:<tag>-webui`
- `ghcr.io/amchii/tg-signer:latest-webui`（当推送合法 Docker tag 格式的 Git tag，例如 `v0.0.0`、`0.0.0`、`v0.0.0-beta` 时更新）

其中基础镜像默认包含 `speedup` 所需的 `tgcrypto`，`-webui` 变体会额外安装 `gui` 额外依赖（当前包含 `nicegui`）并默认监听 `8080` 端口。
当前 GHCR 工作流仅构建 `linux/amd64`，适用于 `x86_64` 的 iStoreOS 主机，不再构建 ARM64 镜像。
如果你需要使用国内镜像源或调整构建参数，仍然可以继续按下文方式在本地构建。

### 手动测试推送

如果你只想测试 Docker 镜像，而不想因为推送 Git tag 触发 PyPI 发布，可以在 GitHub Actions 中手动运行 `Publish Docker Image` workflow：

- `ref`：要构建的分支、提交或 tag
- `image_tag`：本次测试镜像要推送到 GHCR 的 tag，例如 `manual-test`、`pr-123`、`sha-abcdef`

手动触发时只会推送你指定的测试 tag 和对应的 `-webui` tag，不会覆盖 `latest` 与 `latest-webui`。

### 直接运行预构建镜像

CLI 镜像示例：

```sh
docker run -d --name tg-signer \
  --volume $PWD:/opt/tg-signer \
  --env TG_PROXY=socks5://172.17.0.1:7890 \
  ghcr.io/amchii/tg-signer:latest bash start.sh
```

WebUI 镜像示例：

```sh
docker run -d --name tg-signer-webui \
  --volume $PWD:/opt/tg-signer \
  --publish 8080:8080 \
  --env TG_SIGNER_GUI_AUTHCODE=change-me \
  --env TG_SIGNER_NOTIFY_BOT_TOKEN=123456:replace-with-your-token \
  --env TG_SIGNER_NOTIFY_CHAT_ID=123456789 \
  ghcr.io/amchii/tg-signer:latest-webui
```

WebUI 镜像启动后，可在“任务运行”页面直接选择 Telegram 账号，并对签到任务执行
“启动”“停止”或“立即运行一次”。勾选“容器重启后自动启动”后，自动启动设置会保存到
挂载工作目录的 `.signer/webui_tasks.json`。Session 默认从 `/opt/tg-signer`
读取，也可设置 `TG_SIGNER_SESSION_DIR` 或在 WebUI 基础设置中修改。

“今日概览”可配置全局成功关键词、确认等待时间、每日汇总和失败立即告警。TG Bot 通知需要同时设置 `TG_SIGNER_NOTIFY_BOT_TOKEN` 与 `TG_SIGNER_NOTIFY_CHAT_ID`；Chat ID 是接收通知的会话 ID（私聊通常为个人 ID，群组则为群组 Chat ID）。Bot Token 仅从环境变量读取。通知请求会复用 `TG_PROXY`，因此 SOCKS 代理支持已包含在镜像依赖中。

## 使用Dockerfile

* ### 构建镜像：

    ```sh
    docker build -t tg-signer:latest -f CN.Dockerfile .
    ```

* ### 运行

    ```sh
    docker run -d --name tg-signer --volume $PWD:/opt/tg-signer --env TG_PROXY=socks5://172.17.0.1:7890 tg-signer:latest bash start.sh
    ```

* ### 指定时区

    调度命令会按 `TZ -> Python 本地时区 -> Asia/Shanghai` 的顺序解析时区。
    如果希望容器内的签到时间按指定时区计算，运行时传入 `TZ` 即可。
    构建镜像时也可以通过 `TZ` 参数让容器的系统时区保持一致，例如：

    ```sh
    docker build --build-arg TZ=Europe/Paris -t tg-signer:latest -f CN.Dockerfile .
    ```

    运行容器时再次设置环境变量确保 `TZ` 传递进去：

    ```sh
    docker run -d --name tg-signer \
      --volume $PWD:/opt/tg-signer \
      --env TG_PROXY=socks5://172.17.0.1:7890 \
      --env TZ=Europe/Paris \
      tg-signer:latest bash start.sh
    ```

## 或使用Docker Compose

```sh
docker-compose up -d
```

### 可选：调整时区

通过 `TZ` 环境变量可以在启动和构建期间一致地设置时区。运行时会优先读取 `TZ`；如果未设置，则回退到 Python 本地时区，再回退到 `Asia/Shanghai`。示例：

```sh
TZ=Europe/Paris docker compose up -d
```

如果还需要让镜像内的系统时区文件一起更新（例如从 `docker compose build` 构建自定义镜像），也可以在构建时加上同样的 `TZ` 环境变量：

```sh
TZ=Europe/Paris docker compose build
```

## 配置任务

接下来即可执行 `docker exec -it tg-signer bash` 进入容器进行登录和配置任务操作，见 [README.md](/README.md)。
