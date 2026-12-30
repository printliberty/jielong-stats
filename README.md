# 接龙采购统计台

> 面向微信群接龙场景的 AI 订单识别与统计平台  
> 个人独立项目，与任何单位无关

管理端在浏览器中完成接龙核对、支局与商品管理、统计汇总和 Excel 导出；支局负责人通过专属链接或二维码提交接龙，无需登录。演示数据均为虚构样例。

简历项目描述见 [RESUME.md](RESUME.md)。

## 功能概览

- **AI 订单识别**：接入 DeepSeek JSON 输出，直接提取成员、商品、数量和单位，不使用规则解析兜底
- **AI 结果校验**：结构化校验、接口重试、异常标记和低置信商品保护
- **商品名差异保护**：结合汉字相似度、拼音、词序和常见简称判断商品名，避免强行匹配
- **人工核对闭环**：支持标记已核对、从汇总移除，以及在待核对订单行中修改本条原文并只重新匹配该条
- **多支局 / 多群 / 多期活动**：一个支局可提交多条接龙，同一活动支持多个群和多个支局
- **订单汇总**：支局 × 商品矩阵、商品合计、参考金额和商品金额行
- **补充订单**：管理员可以为支局添加补充订单，并自动恢复未交齐状态
- **Excel 导出**：支局汇总、商品合计、分群汇总、订单明细和接龙台账
- **支局二维码**：链接 token 固定、二维码确定性生成，支持支局改名和排序
- **管理端保护**：可选管理员口令、会话密钥和未计入/已核对状态
- **移动端适配**：管理端和支局填报页均适配手机

## 技术栈

| 层次 | 技术 |
|---|---|
| 后端 | Python 3.12、Flask、Gunicorn |
| 数据库 | SQLite |
| AI | DeepSeek API、JSON Output |
| 前端 | Jinja2、原生 JavaScript、CSS |
| 工程环境 | uv、Docker Compose、Caddy、GitHub |
| 测试 | Python unittest，45 项自动化测试 |
| 部署 | Linux 云服务器、Caddy 自动 HTTPS |

## 系统架构

```text
手机 / 微信
    │ HTTPS
    ▼
 Caddy（反向代理、自动证书）
    │
    ▼
 Gunicorn + Flask
    ├── SQLite（支局、商品、接龙、结算状态）
    └── DeepSeek API（接龙结构化识别）
```

## 技术亮点

1. **LLM 输出的可控化处理**  
   对 DeepSeek 返回的 JSON 做结构校验、字段归一化、异常标记和重试处理；AI 不可用时保留原文并明确提示，不静默回退到不可靠的猜测逻辑。

2. **商品名相似度保护**  
   使用字符相似度、拼音音节、词序不敏感和常见简称规则判断接龙商品与商品设置中的名称是否足够接近；差异过大的商品不参与统计并标记人工核对。

3. **面向真实业务的订单语义**  
   支持普通接龙第 1 条示例订单排除、管理员补充订单、重复内容检测、支局交齐状态重置，以及多期活动切换。

4. **人工修正闭环**  
   对 AI 识别结果提供逐条核对能力；待核对订单行可以修改原文，只重新匹配当前订单行，不影响同一接龙的其他订单，并保留版本记录。

5. **统计与导出**  
   实现支局 × 商品交叉汇总、商品合计、金额计算、明细下钻和多种 Excel 工作表导出。

6. **工程化与可部署性**  
   本地使用 uv 管理 Python 环境；服务端使用 Docker Compose、Gunicorn 和 Caddy 部署，支持 HTTPS 和环境变量配置；数据库和密钥文件不进入 Git。

## 快速开始

本地开发：

```powershell
cd jielong-stats
uv sync
$env:DEEPSEEK_API_KEY = "sk-你的Key"
uv run python app.py
```

浏览器打开 `http://127.0.0.1:8000`。

容器部署：

```bash
cp .env.example .env
# 编辑 .env，设置域名、管理口令、会话密钥和 DeepSeek Key
docker compose up -d --build
```

## 环境变量

| 变量 | 说明 |
|---|---|
| `DEEPSEEK_API_KEY` | DeepSeek API Key |
| `DEEPSEEK_MODEL` | 模型名称，默认 `deepseek-flash` |
| `JIELONG_ADMIN_PASSWORD` | 管理端登录口令；生产环境必须设置 |
| `JIELONG_SECRET_KEY` | Flask 会话签名密钥 |
| `JIELONG_PUBLIC_BASE_URL` | 支局链接使用的公开访问地址 |
| `JIELONG_DB` | 数据库路径，默认 `data/app.db` |
| `PORT` | 本地服务端口，默认 `8000` |

## 测试

```powershell
uv sync
uv run python -m unittest discover -s tests
```

当前覆盖 AI 结果校验、首条示例排除、补充订单、商品名差异保护、单条原文修改与重新匹配、二维码稳定性、支局排序、接龙去重、管理口令和 Excel 导出等场景。

## 数据与隐私

- `data/app.db`、`.env` 和备份文件不提交到 Git
- 正式数据只保存在部署环境，演示数据为虚构样例
- DeepSeek API Key 只通过环境变量注入
- 生产部署可设置管理员口令和会话密钥
- 服务器上 Caddy 对外提供 HTTPS，应用端口仅绑定在内部网络

## 界面截图

### 管理端工作台

![管理端工作台](docs/screenshot-admin.png)

### AI 识别结果与人工核对

![订单核对](docs/screenshot-chain-modal.png)

### 支局统计汇总

![统计汇总](docs/screenshot-summary.png)

### 手机端接龙提交

![手机端接龙提交](docs/screenshot-submit-mobile.png)
