# stock_downloader —— A 股日线下载包（配合 TRAIN_STACK 训练台）

放到服务器上批量下载 A 股日线，下载结果拷回本地后**可直接导入训练台**，无需转换。

```
stock_downloader/
├── download.py      主脚本（仅依赖 baostock + pandas，无其它私有依赖）
├── requirements.txt
├── run.sh           Linux/macOS 一键（自动建 venv、装依赖、执行）
├── run.bat          Windows 一键
└── out/             运行后自动生成：CSV + download.log + .progress.json
```

---

## 0. 输出格式（与训练台 `quant_train/importer.py` 严格对齐）

| 项 | 值 |
| --- | --- |
| 文件名 | `{代码}.{市场}_1d.csv`，如 `600110.SH_1d.csv`（`hfq` 加后缀 `_1d_hfq`） |
| 表头 | `symbol,date,open,high,low,close,volume,amount,preclose,pct_chg,turnover,tradestatus,is_st,adjust,source,name,pe_ttm,pb_mrq` |
| 编码 | UTF-8 BOM |
| 单位 | `volume`=股，`amount`=元，`turnover`/`pct_chg`=% |
| 复权 | 默认 `qfq` 前复权（训练台默认即 qfq，**同一只股票不要混用复权方式**） |

训练台 `importer.py` 的表头别名（`symbol/code/代码`、`date/timestamp/日期`…）全部兼容，
所以这份 CSV 也可以直接被训练台的「导入 CSV…」使用（一次可多选 1~10 个文件）。

---

## 0.5 只要上证？用 `download_sh.py`（单文件，推荐）

`download_sh.py` 是**独立单文件**脚本，只下载上海证券交易所 A 股：

| 板块 | 代码 | 默认 |
|---|---|---|
| 主板 | 600 / 601 / 603 / 605 | 包含 |
| 科创板 | 688 / 689 | 包含（`--exclude-star` 可排除） |
| B 股 / 指数 / 基金 | 900xxx / 000xxx.SH … | 自动排除 |

输出格式与上文完全一致（`out_sh/600000.SH_1d.csv`，18 列，UTF-8 BOM），可直接导入训练台。
**服务器上只需这一个文件**，不用拷整个目录。

```bash
pip install baostock pandas -i https://mirrors.aliyun.com/pypi/simple/

# 1) 先试 5 只，确认网络与格式
python3 download_sh.py --limit 5 --start 2020-01-01 --end 2025-09-30

# 2) 全量上证（实测 2318 只，含科创板）
python3 download_sh.py --start 2020-01-01 --end 2025-09-30

# 3) 排除 ST / 排除科创板
python3 download_sh.py --exclude-st --exclude-star --start 2020-01-01 --end 2025-09-30

# 4) 以后补数据（只下最后一根 K 线之后的部分）
python3 download_sh.py --incremental --end 2025-10-31

# 5) 只要股票列表（code,name），先人工挑完再下
python3 download_sh.py --list-only

# 6) 只下指定的几只
python3 download_sh.py --symbols 600519.SH,688981.SH

# 7) 后台跑
nohup python3 download_sh.py --start 2020-01-01 --end 2025-09-30 \
      > out_sh/nohup.log 2>&1 &
tail -f out_sh/download.log
```

> 用 `run.sh` 也可以：`./run.sh sh --limit 5 --start 2020-01-01 --end 2025-09-30`
> （第一个参数是 `sh` 时自动改走 `download_sh.py`；Windows 同理 `run.bat sh ...`）

- 输出目录 `out_sh/`（`-o/--outdir` 可改），含 `download.log` 与断点 `.progress_sh.json`
- **下完自动打包**：`out_sh_2020-01-01_2025-09-30.zip`（放在 `out_sh` 同级，只含 CSV），
  直接 `scp` 回本地，解压后用训练台「导入 CSV…」分批导入（每批最多 10 个；或拷到 `data/csv/` 后跑
  `python tools/seed.py` 批量入库）；不想打包加 `--no-zip`
- Ctrl+C 安全：重跑**完全相同**的命令自动从断点继续（`--reset` 放弃重来）
- 每 30 只自动重新登录一次；单只失败自动重试 3 次，结束打印失败清单，重跑 `--incremental` 补齐
- `--with-valuation` 额外下载 `peTTM/pbMRQ`；`--adjust hfq|none` 切换复权方式
- `--symbols` 模式会额外查一次全量列表来补股票中文名（约 1 分钟），
  不想等可加 `--no-name`

---

## 1. 上传到服务器

> 环境要求：**Python 3.7+**（脚本用了 dataclass / future annotations）。
> 国内服务器装依赖慢时用镜像：`pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/`

```bash
# 本地打包（在工作区根目录）
zip -r stock_downloader.zip stock_downloader
# 或直接用已生成的 stock_downloader.zip

# 上传
scp stock_downloader.zip user@your-server:~/
ssh user@your-server

# 解压（二选一）
unzip stock_downloader.zip
# 服务器没有 unzip（CentOS 常见）时，用 Python 自带模块：
python3 -m zipfile -e stock_downloader.zip .

# 需要的话装一下：yum install -y unzip   /   apt install -y unzip

cd stock_downloader
chmod +x run.sh          # zip 解压可能丢失执行权限；也可以直接 bash run.sh
```

若服务器 pip 走不动（外网慢/超时），手动用镜像装：

```bash
cd stock_downloader
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/
python download.py --help
```

> 没有外网直连？先在公司机器上 `pip download baostock pandas -d wheels/` 把 wheel 一并带过去，
> 服务器上 `pip install --no-index -f wheels baostock pandas`。

---

## 2. 三步下载

### 第 1 步：导出全市场列表（可选，但强烈推荐）

```bash
./run.sh --list-only --end 2025-09-30
# 生成 out/universe.csv，两列：code,name
```

### 第 2 步：编辑列表

用 Excel / vim 打开 `out/universe.csv`，删掉不要的股票即可（也可以用 `--exclude-st` 自动排除 ST）。

### 第 3 步：下载

```bash
# 按列表下载 2018-01-01 ~ 2025-09-30
./run.sh -f out/universe.csv --start 2018-01-01 --end 2025-09-30

# 全市场直接下（前 500 只，排除 ST，带回估值字段）
./run.sh --universe --exclude-st --max-count 500 \
         --start 2018-01-01 --end 2025-09-30 --with-valuation

# 只下几只
./run.sh -s 600110.SH,000001.SZ --start 2018-01-01 --end 2025-09-30
```

**后台跑（长时间任务）：**

```bash
nohup ./run.sh -f out/universe.csv --start 2018-01-01 --end 2025-09-30 \
      > out/nohup.log 2>&1 &

tail -f out/download.log       # 看进度
```

Ctrl+C / 进程被杀都没关系：进度存在 `out/.progress.json`，**重跑完全相同的命令会自动续传**
（`--reset` 放弃进度重来，`--resume` 参数不一致时报错而不是默默重来）。

### 第 4 步（以后）：增量补数据

```bash
./run.sh -f out/universe.csv --incremental --end 2025-10-31
```

增量逻辑：读每只 CSV 的最后日期 → 只下载 `最后日期+1 ~ --end` → 按 `date` 合并覆盖，不产生重复行。
已是最新的直接跳过。

---

## 3. 拷回本地并导入训练台

```bash
# 服务器上打包结果
cd stock_downloader && tar czf out.tar.gz out/*.csv
# 本地拉回
scp user@your-server:~/stock_downloader/out.tar.gz .
```

本地解压后，**两种导入方式任选**：

| 方式 | 操作 |
| --- | --- |
| **A. 拷进数据目录批量入库** | 把 CSV 拷到 `TRAIN_STACK/data/csv/`，然后 `python tools/seed.py` |
| **B. UI 导入** | 打开训练台 → 工具栏「导入 CSV…」→ 多选一批 CSV（一次 1~10 个） |

导入后可在「库内行情」里看到每只股票的 `根数 / 日期区间`。

---

## 4. 参数速查

| 参数 | 说明 | 默认 |
| --- | --- | --- |
| `-s/--symbols` | 逗号分隔代码 | — |
| `-f/--file` | 代码文件（每行 `代码` 或 `代码,名称`） | — |
| `--universe` | 下载全市场 | 关闭 |
| `--boards` | `main,gem,star,bse` | 全部 |
| `--exclude-st` | 排除 ST/*ST | 关闭 |
| `--max-count` | 最多 N 只 | 不限 |
| `--list-only` | 只导出 `out/universe.csv` | 关闭 |
| `--start` / `--end` | 日期区间 | `2018-01-01` / 今天 |
| `--adjust` | `qfq` / `hfq` / `none` | `qfq` |
| `-o/--outdir` | 输出目录 | `./out` |
| `--incremental` | 增量补数据 | 关闭 |
| `--with-valuation` | 附带 `pe_ttm`/`pb_mrq` | 关闭 |
| `--verify` | 只校验已有 CSV | 关闭 |
| `--sleep` | 每只间隔秒 | `0.3` |
| `--resume` / `--reset` | 断点续传策略 | — |
| `-q/--quiet` | 不打控制台（只写日志） | 关闭 |

---

## 5. 必读注意事项

1. **`--end` 必须是 baostock 已有的真实交易日**。
   若系统日期远晚于数据源（例如数据只到 2025-09，而机器时间是 2026 年），
   `--universe` 会回溯 15 天仍取不到列表并报错 —— 这时显式传 `--end 2025-09-30` 即可。
   判断方法：随便挑只股票试 `./run.sh -s 600110.SH --end 2026-11-30`，能出数据就说明该日期可用。
2. **同一只股票不要混用复权方式**：训练台导入时若发现 `adjust` 冲突会直接拒绝。
   换方式前，先把 `data/csv/` 里旧的对应 CSV 删掉、库里旧数据清理掉。
3. **耗时/体积估算**：单只 8 年日线约 1900 行，抓取 1~2 秒；
   全市场 5000 只约 2~4 小时、输出约 1 GB CSV、导入后库约 300~500 MB。建议分批。
4. **baostock 免费但有限流**：脚本已内置每 30 只重新登录、逐只 0.3s 间隔、失败重试 3 次；
   不要并发起多个下载脚本同时跑同一账号。
5. **断点进度文件包含参数指纹**：`--start/--end/adjust/incremental` 或股票列表首尾不同都会被判定为"换任务"，
   续传请用与上次**完全相同**的命令。
6. **退市/停牌股票**：baostock 只返回有行情的区间，长期停牌股数据会中断，`--verify` 会给出"缺失交易日"提示，属正常。
7. **日志**：全部追加写入 `out/download.log`；后台跑时看这个文件即可。

---

## 6. 常见问题

**Q: 报 `ModuleNotFoundError: baostock`**
`pip install -r requirements.txt`，或 `./run.sh` 会自动装。

**Q: 报 `'DataFrame' object has no attribute 'append'`**
baostock 内部调用了 pandas 2 已移除的方法。本脚本已在 import 前自动打补丁；
若你还是看到这个错，说明用的是旧版包，请更新 `download.py`，或在文件开头加：

```python
import pandas as pd
if not hasattr(pd.DataFrame, "append"):
    pd.DataFrame.append = lambda self, other, ignore_index=False, **kw: \
        pd.concat([self, other], ignore_index=ignore_index)
```

**Q: 全都"返回数据为空"**
先确认 `--end` 是真实交易日；再确认服务器能连外网（baostock 走 TCP 10030 端口，非 80/443 的代理环境可能被墙）。

**Q: 想看某只下载得对不对**
```bash
./run.sh --verify -s 600110.SH
head -3 out/600110.SH_1d.csv
```

**Q: 下载到一半换机器**
把整个 `out/` 目录（含 `.progress.json`）拷过去，在新机器上跑相同命令即可续传。

**Q: 想改字段/加分钟线**
日线字段在 `download.py` 的 `BASE_FIELDS` / `VALUATION_FIELDS`；
5 分钟线可参考 `_analysis/harvester/下载逻辑提取.md` 第 8 节的最小实现（训练台目前只用日线）。
