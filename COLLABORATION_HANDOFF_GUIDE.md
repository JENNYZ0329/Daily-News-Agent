# Daily News Agent 交付与协作手册

本文用于说明两件事：

1. 如何让他人直接使用现有系统（不改代码）
2. 如何让他人获得代码访问权限并参与修改

## 1. 让他人直接使用系统（不改代码）

### 1.1 目标

让对方可以正常收到 WhatsApp 简报，且不接触源码和密钥细节。

### 1.2 我需要做的操作

1. 在联系人管理页添加对方号码与发送时间  
地址：`https://<cloud-run-url>/contacts`
2. 确认对方号码格式为 `whatsapp:+国家码手机号`
3. 如果当前是 Twilio Sandbox 模式，提醒对方先完成 `join sandbox`
4. 先手动触发一次任务验证链路（抓取、生成、发送）  
命令示例：

```bash
gcloud scheduler jobs run daily-news-agent --location us-central1
```

5. 在日志里确认发送成功（Twilio API 返回成功，且联系人状态已更新）

### 1.3 对方需要做的操作

1. 提供 WhatsApp 号码（含国家码）
2. 若为 Sandbox 模式，按 Twilio 指令先发送 join 口令
3. 等待到点接收消息

## 2. 让他人访问代码并参与修改

推荐使用 Git 仓库协作（GitHub/GitLab/Bitbucket 任一）。

### 2.1 我需要做的操作（仓库拥有者）

1. 创建远程仓库并推送当前代码
2. 清理敏感信息后再共享仓库
3. 给协作者分配最小必要权限（建议先 `Read`，需要改代码再升到 `Write`）
4. 提供环境变量模板文件（仅键名，不含真实值）
5. 提供部署权限策略（是否允许对方直接部署到生产）

#### 2.1.1 首次推送示例

```bash
git init
git add .
git commit -m "initial handoff"
git branch -M main
git remote add origin <repo-url>
git push -u origin main
```

#### 2.1.2 环境变量模板建议（`.env.example`）

```env
OPENAI_API_KEY=
TWILIO_ACCOUNT_SID=
TWILIO_AUTH_TOKEN=
WHATSAPP_FROM=
RUN_TOKEN=
GLOBAL_SEND_TIME=09:00
GLOBAL_TIMEZONE=Australia/Melbourne
OUTPUT_LANGUAGE=zh
CHINESE_ONLY=1
```

### 2.2 对方需要做的操作（协作者）

1. 克隆仓库
2. 建立本地虚拟环境并安装依赖
3. 复制 `.env.example` 为 `.env` 并填入分配到的密钥
4. 本地启动并自测
5. 通过分支 + PR 提交改动，等待合并

示例命令：

```bash
git clone <repo-url>
cd Daily-News-Agent
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python app.py
```

## 3. 生产权限分层（建议）

为避免误操作，建议分为三类权限：

1. 代码权限：仓库 `Read/Write`
2. 云权限：GCP `Viewer/Developer/Deployer`
3. 第三方权限：Twilio / OpenAI 控制台访问

建议默认只给：

- 仓库 `Write`
- GCP `Viewer`
- 不给 Twilio/OpenAI 控制台

待协作者熟悉后，再单独开部署权限。

## 4. 如果对方要改 Cloud 上的代码，推荐流程

1. 对方在分支开发并提交 PR
2. 我审核 PR（重点看：消息发送逻辑、联系人调度、密钥处理）
3. PR 合并后，由固定账号部署到 Cloud Run
4. 观察一轮 Scheduler 执行日志后再确认完成

部署命令：

```bash
gcloud run deploy daily-news-agent \
  --source . \
  --region us-central1
```

## 5. 密钥与安全边界

必须遵守：

1. `.env` 不入库
2. 真实密钥只在 Secret Manager 或受控环境变量中保存
3. 协作者离开项目后，立即轮换 Twilio/OpenAI/RUN_TOKEN
4. 生产环境仅允许必要账号部署

## 6. 最小交接清单

正式交接前，至少准备以下内容：

1. 仓库地址
2. `README.md`
3. 本文档（协作与权限说明）
4. `.env.example`
5. Cloud Run 服务名与区域
6. Scheduler 任务名
7. 回滚说明（上一个稳定 revision 编号）

## 7. 一句话版本

让他人“只使用系统”，只需要配置联系人与发送窗口；让他人“改系统”，必须先走仓库协作、权限分层和受控部署流程。
