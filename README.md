# Daily News Agent README (协作者版)

这个 README 面向新协作者，目标是让代码可以在本地跑通，并能安全地接入各自账号与云环境。

## 1. 项目功能

- 抓取 `rss_sources.yaml` 的新闻
- 过滤最近 24 小时且带时间戳的内容
- 分类、排序、生成简报
- 根据联系人设置的时区/发送时间推送到 WhatsApp
- 支持 `/contacts` 页面维护联系人与分类

## 2. 代码结构

- `app.py`: Flask API 与路由入口
- `main.py`: 抓取、分类、生成、发送主流程
- `contacts_store.py`: 联系人存储与调度逻辑
- `brief.py`: 简报渲染
- `rss_sources.yaml`: RSS 源配置
- `tests/`: 基础测试

## 3. 本地运行（5 分钟）

1. 克隆代码并进入目录

```bash
git clone <repo-url>
cd Daily-News-Agent
```

2. 创建并激活虚拟环境

```bash
python -m venv .venv
source .venv/bin/activate
```

3. 安装依赖

```bash
pip install -r requirements.txt
```

4. 配置环境变量

```bash
cp .env.example .env
```

然后在 `.env` 填入自己的账号信息（OpenAI、Twilio 等）。

5. 启动服务

```bash
python app.py
```

默认监听 `http://localhost:8080`。

6. 本地自测（发布前至少做一次）

- 打开 `http://localhost:8080/`，应返回健康检查 JSON
- 打开 `http://localhost:8080/contacts`，应看到联系人管理页面
- 需要消息链路测试时，调用 `POST /run` 或 `POST /generate`

## 4. 必填环境变量

- `OPENAI_API_KEY`
- `TWILIO_ACCOUNT_SID`
- `TWILIO_AUTH_TOKEN`
- `WHATSAPP_FROM`

常用：

- `WHATSAPP_TO`
- `RUN_TOKEN`
- `GLOBAL_SEND_TIME`
- `GLOBAL_TIMEZONE`
- `OUTPUT_LANGUAGE`
- `CHINESE_ONLY`

## 5. 常用接口

- `GET /`: 健康检查
- `POST /run`: 生成并发送
- `POST /generate`: 只生成不发送
- `GET /contacts`: 联系人管理页
- `GET /api/contacts`: 联系人列表
- `GET /api/preview/send-plan`: 发送预览

如启用 `RUN_TOKEN`，调用 `/run` 或 `/generate` 需带请求头：

`X-Job-Token: <RUN_TOKEN>`

## 6. Cloud Run 部署

```bash
gcloud run deploy daily-news-agent \
  --source . \
  --region us-central1
```

若结合 Cloud Scheduler，请将任务指向：`POST /run`。

## 7. Twilio 配置（详细）

### 7.1 必备配置

- `TWILIO_ACCOUNT_SID`
- `TWILIO_AUTH_TOKEN`
- `WHATSAPP_FROM`
- `WHATSAPP_TO`（可选，建议在 `/contacts` 页面维护）

### 7.2 Sandbox 模式

1. 在 Twilio 控制台启用 WhatsApp Sandbox  
2. 收件人必须先向 Sandbox 号码发送 join 指令  
3. 未 join 的号码无法接收消息  
4. freeform 会话窗口通常为 24 小时，窗口外直接发 freeform 可能失败

### 7.3 模板消息说明

- 如果走模板消息，需要配置 `WHATSAPP_TEMPLATE_SID`
- `business initiated` 是否可用，取决于模板审核状态和账号能力
- Trial/Sandbox 场景通常仍以测试限制为准，不等同于正式商用通道

### 7.4 常见 Twilio 失败点

- `WHATSAPP_FROM` 不正确
- 收件人未 join Sandbox
- 会话窗口已过期且未使用可用模板
- `TWILIO_AUTH_TOKEN` 无效或权限不足

## 8. 账号替换规则（重要）

交接时必须替换以下敏感信息：

1. OpenAI API Key
2. Twilio Account SID / Auth Token
3. `RUN_TOKEN`
4. `WHATSAPP_TO`（测试联系人）

建议做法：

- 每位协作者使用自己的 `.env`
- 不共享真实 `.env`
- 只共享 `.env.example`

## 9. 发布前检查清单

1. `.env` 不提交，仓库只保留 `.env.example`
2. 已轮换 OpenAI/Twilio/RUN_TOKEN（若曾暴露）
3. 删除本地数据文件：`storage /news_agent.db`、`latest_*`、日志
4. 已执行敏感扫描（`sk-`、`TWILIO_AUTH_TOKEN=`、真实手机号）
5. 本地已通过自测：`/` 与 `/contacts`

## 10. 协作规范

- 功能修改走分支 + PR
- 合并前至少本地跑通一次
- 生产部署由固定账号执行
- 发现密钥泄露后立即轮换
