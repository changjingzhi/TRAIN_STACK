# A股日线交易训练台（TRAIN_STACK）

一款离线运行的 **A 股日线交易复盘/训练工具**：随机抽取标的与起点，只给你一小段历史 K 线，
之后的行情一天一天推进，你按自己的交易系统下单、记录、复盘。

> 定位：训练「执行」，不是预测。所有成交都按当日收盘价撮合，带手续费、印花税、涨跌停、
> T+1 与停牌校验，账本可对账。

---

## 功能

| 模块 | 说明 |
|---|---|
| 行情数据 | 界面「下载行情」：输入 1~5 只代码后台下载并自动导入股票池（不阻塞训练）；baostock 下载日线（脚本支持全市场批量 / 断点续传 / 增量 / 估值字段），CSV 导入带 13 项校验 |
| 训练模式 | **随机训练**（随机标的 + 随机起点，起始 K 线 1/2/3 个月、训练长度 1~24 个月可调）、**指定训练**（搜索代码/名称从列表选标的，按月份自动算结束日期或自定义区间） |
| K 线图 | 自绘蜡烛 + MA/BOLL + 成交量 + MACD/KDJ/RSI/VOL，横竖网格线，**最新一根固定居中** |
| 交易 | 收盘价成交、佣金/印花税/过户费、100 股整手、涨跌停与一字板、停牌、T+1、现金账本 + 对账；持仓面板显示持仓天数 / 平均持仓天数 |
| 当前评估 | 底部常驻面板：走势 / 机会 / 性质 / 规则 / **量价判断（与程序对照）** / 止损计划 / 卖出原因 / 关注；**保存评估后才能买入** |
| 记录 | 「交易记录 / 评估记录 / 决策日志」独立窗口（非模态）；决策日志带成交价、盈亏、趋势阶段、均线、规则 |
| 数据管理 | 工具栏「管理数据」：查看每只标的的 K 线数 / 区间 / 复权 / 训练局数，支持多选批量删除（级联清理记录） |
| 大盘状态 | 底部「当前评估」显示当天大盘（沪深300 → 上证指数 → 深证成指 → 创业板指）的涨跌 / 趋势 / 均线 / 量能，随交易日推进自动切换 |
| 推进 | 点击「下一交易日」后等待 N 秒（1–600 可调）自动进入下一天，**全程不弹窗**，防连点/防改系统时间 |
| 导出 | 一局训练的决策 / 成交 / 评估操作记录（TXT）；目录 `{日期}/{时间}/{代码_名称}/` |

## 截图

> 截图放在 Releases 或本地 `_analysis/`，仓库内不提交（避免体积）。

## 快速开始

环境：**Python 3.13**（3.10+ 均可）、**PySide6 6.11**、pyqtgraph、pandas、numpy、baostock

```powershell
# 1) 安装依赖
pip install PySide6 pyqtgraph pandas numpy baostock

# 2) 下载行情（必须显式指定 --end，否则会从系统当天日期逐日回溯）
python python\fetch_daily.py --universe --exclude-st --max-count 40 `
       --start 2020-01-01 --end 2025-09-30

# 3) 导入数据库
python tools\seed.py

# 3b) 可选：下载大盘指数（评估面板显示当天大盘状态）
python python\fetch_index.py --start 2020-01-01 --end 2025-09-30   # 全量
python python\fetch_index.py --incremental --end 2025-09-30       # 增量（合并已有 CSV）

# 3c) 可选：导出一份合并的「大盘状态」CSV（四个指数 + 涨跌幅/量能/趋势/均线）
python tools\export_market_state.py

# 4) 启动
python run.py
```

也可以直接在界面里用「下载行情」下载想训练的 1~5 只股票（后台运行、可继续训练，完成后自动导入股票池），
或用「导入 CSV」导入已有的日线 CSV（一次可多选 1~10 个 `xxx_1d.csv`）。

## 目录结构

```
run.py                 启动入口
quant_train/
  config.py            费率、涨跌停、等待时长、初始资金等默认参数
  db.py                SQLite 建表与连接（含迁移）
  importer.py          CSV 解析 + 13 项校验 + 事务合并
  downloader.py        baostock 日线下载（1~5 只）+ 标准 CSV 按日期合并输出
  exporter.py          决策/成交/评估/报告导出
  gate.py              推进等待状态机（持久化，防绕过）
  service.py           会话编排：下单 / 推进 / 决策 / 评估 / 统计
  domain/              纯逻辑：费用、撮合、账本、指标、MACD 信号、量价研判、成交回放
  ui/                  PySide6 界面：主窗口、K 线、交易条、当前评估、记录/管理弹窗、主题
python/fetch_daily.py  行情下载器（baostock）
tools/                 数据导入、演示、截图、自测脚本
tests/                 领域层与 UI 回归测试
docs/                  使用说明、设计文档
```

## 测试

```powershell
python tests\run_tests.py          # 领域层 120 项
python tests\test_ui_advance.py    # 推进不弹窗 11 项
python tools\check_records.py      # 记录弹窗 16 项
python tools\check_cash.py         # 初始资金 9 项
python tools\check_tradebar.py     # 交易条/门禁/图表 14 项
python tools\check_consistency.py  # 成交/评估一致性 23 项
python tools\check_v2_features.py  # 导出目录/评估门禁/研判/大盘/删数据 13 项
python tools\check_download.py     # 下载行情弹窗 23 项
```

## 交易规则（当前实现）

- 成交价 = **当日收盘价**（另可选次日开盘价 / 限价挂单）
- 佣金万 2.5（最低 5 元）、印花税卖出千 1、过户费十万分之一
- 100 股整手、涨跌停限价、一字板不可成交、停牌不可交易、T+1 冻结
- 所有现金变动写入 `cash_ledger`，界面实时「对账正常/异常」

## 许可证

仅供个人学习与交易训练使用。行情数据版权归各数据源所有。
