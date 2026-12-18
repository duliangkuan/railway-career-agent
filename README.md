# 铁轨智荐 · 基于人工智能的铁路行业就业精准分析与推荐系统

> 石家庄铁道大学 2026 年大学生创新创业训练计划项目（项目编号：`202610107337`）

面向铁路类高校（尤其是车辆工程、机械、土木、电气、交运等专业）本科生与研究生的垂直领域智能就业分析与推荐系统。通过双源合规采集 + 铁路行业术语知识库混合检索 + 大语言模型 Agent 可解释推理，帮助在校生把分散的铁路局及轨道交通央企校招信息转化为可量化、可验证的求职决策。

---

## 系统架构图

```mermaid
flowchart TB
    subgraph Data["一、双源合规数据层（24h 自动增量刷新）"]
        A1["中国铁路人才招聘网<br/>国铁 18 个铁路局公开校招公告与岗位明细表"]
        A2["国聘网公开接口<br/>中国中车 / 中国铁建 / 中国中铁公开校招"]
        A3["隐私合规过滤器<br/>自动拒绝拟录用/面试公示等个人隐私页面"]
        A1 --> A3
        A2 --> A3
    end

    subgraph KB["二、铁路行业知识库与混合检索层"]
        B1["SQLite 持久化存储 + JSON 快照"]
        B2["铁路行业专属术语词典<br/>动车组机械师 / 机务段 / 车辆段 / 车务段 / 工务段"]
        B3["混合检索引擎<br/>jieba 专业词典 + BM25 + TF-IDF 余弦相似度"]
        A3 --> B1
        B1 --> B3
        B2 --> B3
    end

    subgraph Agent["三、智能推荐 Agent 推理层"]
        C1["PDF 简历内存解析<br/>仅内存提取，绝不落盘"]
        C2["多维画像量化评分<br/>专业 / 学历外语 / 路局片区 / 倒班外勤 / 技能"]
        C3["可解释推荐与 RAG 问答<br/>DeepSeek API + 原文证据约束 + 口令/自带 Key 保护"]
        C1 --> C2
        B3 --> C2
        C2 --> C3
    end

    subgraph Web["四、PC + 移动端双适配 Web 应用层（Flask）"]
        D1["智能匹配推荐"]
        D2["铁路岗位库浏览与筛选"]
        D3["铁路就业 RAG 问答"]
        D4["24h 同步监控与隐私合规告知"]
        C3 --> D1
        B3 --> D2
        C3 --> D3
        B1 --> D4
    end
```

---

## 核心特性

1. **双源真实数据 + 24 小时自动刷新**：
   - 自动解析中国铁路人才招聘网公开校招公告内嵌岗位明细表（精确到机务段/车辆段招录人数、学历、外语、本科/研究生专业目录与官方 PDF 附表直链）；
   - 同步接入国聘网公开接口，覆盖中国中车、中国铁建、中国中铁等轨道交通核心制造与基建央企；
   - 本地运行内置 **APScheduler** 每 24 小时自动增量刷新，仓库侧配置 **GitHub Actions** 每日定时同步最新快照。
2. **铁路专属知识库与混合检索**：
   - 内置铁路行业高频术语词典与自定义分词词库，支持术语同义扩展与 BM25 + 语义向量余弦混合检索。
3. **可解释推荐 Agent + PDF 简历内存解析**：
   - 支持 10 秒勾选画像或上传文字版 PDF 简历（本地 `pypdf` 内存解析，不花第三方 OCR 费用、不落盘）；
   - 岗位匹配给出 0–100 量化得分、分项推荐理由、倒班/外勤/学历批次风险提示与官方原文直链。
4. **法学数据合规内嵌**：
   - 严格遵循《个人信息保护法》《数据安全法》，采集器内置敏感词黑名单自动拦截拟录用/面试公示；简历仅在内存临时处理，绝不落盘。

---

## 快速本地启动

```bash
# 1. 克隆仓库
git clone https://github.com/duliangkuan/railway-career-agent.git
cd railway-career-agent

# 2. 安装运行依赖（如需运行本地爬虫，再安装 requirements-crawler.txt）
pip install -r requirements.txt

# 3. 复制环境变量模板并按需填入 DeepSeek API Key 与体验口令
cp .env.example .env

# 4. 启动 Flask 服务（默认端口 5050，内置每 24 小时自动刷新任务）
python run.py
```

访问 `http://127.0.0.1:5050/` 即可使用。

如需手动执行一次双源数据增量同步：

```bash
pip install -r requirements-crawler.txt
python -m crawler.sync_runner --trigger cli --rczp-notices 20 --iguopin-pages 2
```

---

## 致谢与联系（研究Agent的云）

欢迎交流 AI Agent 落地与开源项目合作：

| 个人微信 | 微信公众号 | 交流群 | 赞赏支持 |
| :---: | :---: | :---: | :---: |
| <img src="docs/assets/wechat_personal_qr.png" width="160" /> | <img src="docs/assets/wechat_official_qr.png" width="160" /> | <img src="docs/assets/wechat_group_qr.png" width="160" /> | <img src="docs/assets/wechat_reward_qr.png" width="160" /> |

## License

MIT License
