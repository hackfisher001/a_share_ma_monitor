# 行情与飞书提醒助手

这个仓库有三套可以独立运行的监控。行情助手跟踪 A 股、美股、纳指和场内基金（ETF），Tibo 助手提醒额度重置相关发言，Terry 助手同步公开归档并逐条推送。三套服务可以共用一个飞书群，均不会自动下单。

- [什么时候收到消息](#推送时间表)
- [行情提醒怎么触发](#行情提醒规则)
- [怎么看纳指和溢价图](#纳指日报怎么看)
- [Tibo 和 Terry 推送什么](#发言监控)
- [安装、验证和更新](#服务器部署)

## 推送时间表

以下均为北京时间，按仓库默认配置列出。定时检查不一定发消息。行情用 Linux 的 `cron` 定时运行，两个发言监控各用一个 `systemd` 定时器。

| 任务 | 运行时间 | 飞书会收到什么 |
| --- | --- | --- |
| 美股日报 | 周二至周六 05:30 | 美股自选、QQQM、国际黄金和比特币的行情、近期涨跌、位置及相关要闻 |
| 纳指日报 | A 股交易日 11:00 | 一张独立卡片，先看最近一次美股收盘和波动率，再看四只境内 ETF 当时的参考溢价 |
| A 股日报 | 周一至周五 16:10 | 个股和 ETF 行情、量能与资金、可用的股东户数、近 5 日小单动向、两只纳指 ETF 的溢价及相关要闻 |
| 常规巡检 · 白天 | 周一至周五 09:35–11:55、13:00–14:55 每 5 分钟，另加 15:05 | 急跌、异常回撤、纳指 ETF 和黄金 ETF 达到条件才提醒 |
| 常规巡检 · 夜间 | 周一至周五 22:00 起至次日 03:30，每 30 分钟 | 复用同一份自选清单，覆盖美股主要交易时段 |
| 纳指重要变化 | 周一至周五 21:15 起至次日 06:45，每小时的 15、45 分 | 按美东交易日和夏令时筛选，仅在交易中或收盘后 25 分钟至 2 小时内判断 |
| 运行检查和备份 | 每天 21:00 | 常规巡检异常或恢复才通知，正常时静默 |
| Tibo | 每小时整点 | 本人新帖或回复命中 `reset` 关键词 |
| Terry | 每两分钟 | 公开归档出现新发言，每条单独一张卡 |

普通日报按星期执行，遇节假日可能展示上一次收盘，请看行情日期。11 点的纳指日报单独检查 A 股交易日。常规巡检会遍历整个自选清单，表中的白天和夜间是启动时间。拿不到实时价时，急跌提醒会标明使用最近收盘价。

**当前不推送**周报、月报、发薪日、分红方案变化、外汇额度和基金申购限额变化。做 T 提醒默认关闭。仓库保留的研究脚本和旧模块不会自动启动。

## 行情提醒规则

在 [watchlist.yaml](watchlist.yaml) 修改自选和阈值。默认清单共 25 个标的。

| 分类 | 当前清单 |
| --- | --- |
| A 股个股 | 招商银行、中国移动、宁沪高速、长江电力、中国神华、紫金矿业 |
| 境内 ETF | 纳指科技 159509、广发纳指 159941、沪深 300、科创芯片、科创 50、科创半导体、人工智能、黄金 |
| 美股及其他 | TSLA、SNDK、AMD、SPCX、GOOGL、AAPL、NVDA、MU、QQQM、国际黄金 `GC=F`、比特币 `BTC-USD` |

11 点的溢价表另含 513390 和 513650，详见[纳指日报](#纳指日报怎么看)。

默认 `notifications.action_only: true`，触及 30 日均线、普通年度回撤不会单独发消息。以下规则仍生效。

| 提醒 | 默认条件 | 重复提醒规则 |
| --- | --- | --- |
| 盘中急跌 | 对比昨收，按该标的近 250 个交易日的日涨跌幅标准差（通常波动幅度）的 2、3、4 倍设档，每档限制在 1.5%–20%。历史不足时用 3%、5%、8% | 同一行情日每档一次。同轮同一标的、同类提醒跨多档只发最深一档 |
| 近期异常回撤 | 近 3 日跌至少 2%，或距近 20 日高点跌至少 5%，且对应指标落在自身近一年最差的 10% | 间隔 7 天。若比上次提醒价再跌至少 3%，可提前提醒 |
| 纳指 ETF 专项 | 159509、159941 各自场内价距一年高点回撤至少 10%，或溢价处于自身历史第 25 分位及以下、第 90 分位及以上 | 每只间隔 3 天。要求报价有效，且有至少 60 个历史样本，最多用近 250 日收盘价与公布净值比较 |
| 黄金 ETF 专项 | 518880 距近 20 日最高收盘价回撤达到 2%、4%、6% | 每档一次，回撤缩至不足 1% 后重新计数 |
| 纳指 100 大涨大跌 | 单日上涨或下跌达到 3%、5% | 按美东交易日、方向和档位去重，同轮合并 |
| 纳指 100 深度回撤 | 距近 252 个交易日高点回撤达到 10%、15%、20%、30% | 各档回升至少 2 个百分点后重新计数，同日同档不重复 |
| 波动率异常 | 纳指 100 波动率 VXN 或标普 500 波动率 VIX 进入自身近 252 个交易日最高的 10% | 两者共用一次提醒，均跌回第 80 分位以下后才重新计数 |

例如，一只股票的日波动幅度是 2%，对应急跌档位为 4%、6%、8%。一次巡检发现它从昨收下跌 6.5%，只发 6% 档。当天再跌到 8.2%，才追加 8% 档。行情可用时，卡片还会对照 A 股的 510300 或美股的 QQQM，帮助区分市场整体和单只标的的变化。

**日报附加信息**由数据决定。记录过成交后，日报可显示持仓数量、平均成本和浮盈。[news_topics.yaml](news_topics.yaml) 控制要闻来源和话题，每份日报从最近 36 小时内选取最多 2 条相关事件，相同链接或相似标题去重。默认保留原文标题、来源和时间，不调用 DeepSeek。新闻、资金和小单动向均不单独推送。

**监控异常**分两类。常规巡检从未成功记录、超过 24 小时未更新，或最近一轮失败比例达到 30%，会在 21:00 通知。周日若上次巡检是周六，时限放宽到 48 小时。盘中两只纳指 ETF 有任一只溢价无法判断，连续 3 次才报异常。每类故障只在异常开始和恢复时各发一次。

## 纳指日报怎么看

1. **先看美股。** 以最近一个美东交易日收盘为准，列出纳指 100 涨跌、近 20 / 40 个交易日的位置、距 250 日年线的距离。图中展示近 60 个交易日走势，配 20、60、200、250 日均线及 VIX、VXN 对照。默认另列标普 500 的收盘点位和涨跌幅。
2. **再看场内溢价。** 11:00 开始取当日有效成交报价，正式运行最多重试约 90 秒。缺报价显示“待更新”，不拿 10:30 的价格补位，也不计算两个时点的变化。常规巡检仍独立检查两只主仓 ETF。
3. **最后看历史曲线。** 每只基金单独画收盘溢价和 20、60、250 日均线。图例比较的是图上最后一个有效收盘溢价与各均线的差值。请看图上标注的日期和净值口径。

| 代码 | 基金 | 11 点日报 | 盘中专项提醒和 A 股日报溢价栏 |
| --- | --- | --- | --- |
| 159941 | 广发纳指 100 ETF | 有 | 有 |
| 513390 | 博时纳指 100 ETF | 有 | 无 |
| 159509 | 景顺长城纳指科技 ETF | 有 | 有 |
| 513650 | 南方标普 500 ETF | 有 | 无 |

- 参考溢价 =（场内成交价 ÷ 盘中参考净值 − 1）× 100%。例如成交价 1.08 元、参考净值 1.00 元，溢价为 8%。
- 11 点的分位用该基金过去 20 / 40 个交易日的**收盘参考溢价**比较，相等计半。20 天里有 16 天低于当前且无相等值，就是第 80 分位，属偏高。第 20 分位及以下偏低，中间为适中。新部署时逐日积累，缺样本会显示进度。
- 曲线优先用完整的收盘参考净值历史。历史不足时，改用按公布净值计算的收盘溢价，可能晚几个交易日。例如图中最新收盘溢价 8%、20 日均值 9%，图例显示“低 1.00 个百分点”。两者相等时显示“持平 0.00”。

改 11 点的名单用 `morning_etfs`。常规行情清单用 `stocks`，其中 `premium: true` 控制 A 股日报溢价栏，`core_sleeves.nasdaq.codes` 控制纳指 ETF 专项提醒。新增专项标的时，也要把它加入 `stocks`。

## 发言监控

### Tibo 额度重置

[tibo-watch](tibo-watch/) 通过 FxTwitter 订阅、codex-resets.com 和 tibo.watch 的公开数据核对 [@thsottiaux](https://x.com/thsottiaux) 的发帖和回复。正文匹配独立的 `reset`、`resets`、`resetting`，忽略大小写，也接受 `re-set` 或 `re set`。链接、用户名和纯转发不计入匹配。

- `Reset done` → 推送。没有具体时间、已经重置或提到其他类型的重置也可能触发。
- `Reset in 2 hours` → 按发帖时间估算北京时间。若发帖后 30 分钟才推送，卡片显示约剩 1 小时 30 分钟。
- `More capacity tomorrow` → 没有关键词，跳过。时间或时区不明确时保留原话，不猜倒计时。

通常只处理启动后、最近 24 小时内的帖子。近 14 天内发布且数据源标明截止时间仍未到的预告，启动时也可补发。相同帖子编号只入队一次，每轮最多发送 4 条，失败留待后续检查重试。公开数据源延迟或漏收回复时，提醒也会延迟或遗漏。

### Terry 发言和交易标签

[terry-watch](terry-watch/) 同步 [OnlyTerry 公开归档](https://oxkrypton.github.io/OnlyTerry/) 的美股、加密资产两个话题。每两分钟检查一次，原站通常每小时更新，实际延迟取决于上游。已有归档后，主站读取失败或超过 75 分钟没更新，会尝试 GitHub 备用数据，备用检查至少间隔 10 分钟。

首次同步只建立历史记录。之后按消息编号去重，新发言按时间顺序逐条发，每轮最多 40 条。失败的消息留在队列中重试。网页支持按日期、关键词、标的和买卖标签查找，飞书卡片可以跳转到原记录。

例如“我买了 QQQ”和“如果再跌就考虑加仓”都会推送，分别标为买入和买入计划。标签根据本人文字判断，图片不参与识别，挂单、意向与实际成交需要结合原文区分。

## 服务器部署

以下以 Ubuntu 24.04、Python 3.12 为例，使用有管理权限的独立服务器。命令在 **root 的 Bash 终端**中执行，每段都从指定目录开始。已有项目先备份配置、状态和定时任务，首次安装命令只用于新目录。只想部署部分服务时，完成准备后选择对应小节即可。

### 1. 准备代码和飞书群

在飞书群设置中添加自定义机器人，复制 Webhook（群机器人的收件地址）。三套程序都要能向该地址发消息。机器人若只允许含“买入”或“MA30”的消息，其他提醒可能被拒绝。当前发送代码不计算飞书签名，可按服务器固定出口 IP 配置白名单。

```bash
apt-get update
apt-get install -y git python3 python3-venv cron util-linux tzdata fonts-wqy-microhei
timedatectl show -p Timezone --value
git clone https://github.com/hackfisher001/a_share_ma_monitor.git /opt/a_share_ma_monitor
cd /opt/a_share_ma_monitor
install -m 600 .env.example .env
editor .env
```

时间表假设服务器时区为 `Asia/Shanghai`。若使用其他时区，先换算定时任务或在专用机器上用 `timedatectl set-timezone Asia/Shanghai` 调整。后者会影响整台机器。

| 在 `.env` 里填写 | 用途 |
| --- | --- |
| `FEISHU_WEBHOOK_URL` | 群机器人地址，单独占一行。Tibo、Terry 安装时会从这里生成加密凭据 |
| `FEISHU_APP_ID`、`FEISHU_APP_SECRET` | 发走势图和图片表格需要。飞书自建应用开启机器人和 `im:resource` 权限，发布后加入该群。仅配 Webhook 仍能收文字，图片可能缺失 |
| `TABLE_IMAGE_FONT` | 可选，中文字体文件路径 |
| `STATE_FILE` | 默认 `data/alert_state.json`，保存去重和巡检状态 |
| `WECOM_WEBHOOK_URL`、`DINGTALK_WEBHOOK_URL` | 仅行情助手支持。按飞书、企业微信、钉钉顺序选首个已配置的渠道，发送失败不会自动切换 |

需要稳定访问行情源、飞书及选用的公开归档。两个发言助手使用系统 Python 标准库和 `systemd-creds` 保存凭据，安装前用 `systemd-creds --version` 确认命令可用。无需提供 X 或 Telegram 登录信息。

### 2. 行情助手

先编辑 [watchlist.yaml](watchlist.yaml) 和 [news_topics.yaml](news_topics.yaml)。下面先在虚拟环境中试跑，不装定时任务，也不向群里发消息。

```bash
cd /opt/a_share_ma_monitor
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
./scripts/run_once.sh --dry-run
./scripts/run_once.sh --report daily --market cn --dry-run
./scripts/run_once.sh --report daily --market us --dry-run
./scripts/run_once.sh --nasdaq-watch --dry-run
./scripts/run_once.sh --nasdaq-morning --dry-run
```

预览仍会联网取数。纳指日报只在北京时间 11:00–11:09运行，其他时间预览会跳过。正式发送成功后当天去重。普通 A 股和美股日报手动重复执行可能重复发群。

确认后执行以下命令。`--notify-test` **会向群里发一条测试消息**。[安装脚本](scripts/install_aliyun.sh) 会再次检查依赖，并替换当前用户定时表中包含 `a_share_ma_monitor` 或本目录 `scripts/run_once.sh` 的行。先保存旧定时表，自定义任务请核对后恢复。

```bash
cd /opt/a_share_ma_monitor
./scripts/run_once.sh --notify-test
crontab -l > "data/crontab-$(date +%Y%m%d-%H%M%S).bak" 2>/dev/null || true
systemctl enable --now cron
bash scripts/install_aliyun.sh
crontab -l | grep run_once
```

可选的成交记录只写本地 `data/trades.csv`。例如已经买入 100 股招商银行，实际成交价 42.35 元，才执行 `./scripts/run_once.sh --record-trade BUY 600036 100 42.35 --market cn`。卖出用 `SELL`，美股用 `--market us`。不要用虚构交易测试正式账本。

### 3. Tibo 助手

先预览启动时可能补发的预告。没有符合条件的帖子时，只显示各来源的结果。安装器要求目录为 `/opt/tibo-watch`，会加密飞书地址、注册定时器并立即检查一次，可能发送尚未过期的预告。

```bash
cd /opt/a_share_ma_monitor
install -d -m 755 /opt/tibo-watch
install -m 644 tibo-watch/{feeds,matcher,notify,watch,install}.py tibo-watch/tibo-watch.{service,timer} /opt/tibo-watch/
cd /opt/tibo-watch
python3 -B watch.py --preview
python3 -B install.py --env-file /opt/a_share_ma_monitor/.env
systemctl is-enabled tibo-watch.timer
journalctl -u tibo-watch.service -n 20 --no-pager
```

安装器遇到已有服务文件或凭据会停止。日常更新请看下方“更新与备份”。

### 4. Terry 助手和网页

先准备一个能从飞书打开的站点。示例将网页放在现有 Nginx 站点的 `/terry/` 下。把下面的 `https://example.com/terry/` 换成真实站点地址。页面和 `data/posts.json` 会随站点一同开放，若只供群内使用，请先在站点设置访问限制。

```bash
cd /opt/a_share_ma_monitor
apt-get install -y nginx
id terry-watch >/dev/null 2>&1 || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin terry-watch
install -d -m 755 /opt/terry-watch /var/www/terry
install -d -m 755 -o terry-watch -g terry-watch /var/www/terry/data
install -d -m 700 /etc/terry-watch
install -m 644 terry-watch/{archive,backup_source,feishu,signals}.py /opt/terry-watch/
install -m 644 terry-watch/web/{index.html,archive.js,style.css} /var/www/terry/
install -m 644 terry-watch/terry-watch.conf /etc/nginx/snippets/
install -m 644 terry-watch/terry-watch.{service,timer} /etc/systemd/system/
printf '%s\n' 'BASE_URL=https://example.com/terry/' > /etc/terry-watch/site.conf
```

在目标站点的 Nginx `server { ... }` 内加入下面这一行。用 `nginx -t` 检查通过后再重新加载。

```nginx
include /etc/nginx/snippets/terry-watch.conf;
```

下段复用仓库里读取飞书地址的函数，当场加密写入 Terry 专用凭据。无需安装或启动 Tibo。若已有凭据，跳过生成步骤。

```bash
cd /opt/a_share_ma_monitor
nginx -t && systemctl reload nginx
python3 -B - <<'PY'
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, "tibo-watch")
from install import read_hook

target = Path("/etc/terry-watch/feishu.cred")
if not target.exists():
    os.umask(0o077)
    hook = read_hook(Path(".env"))
    subprocess.run(
        ["systemd-creds", "encrypt", "--with-key=host", "--name=feishu", "-", str(target)],
        input=hook.encode(), check=True,
    )
PY
systemctl daemon-reload
systemctl start terry-watch.service
journalctl -u terry-watch.service -n 20 --no-pager
test -s /var/www/terry/data/posts.json && systemctl enable --now terry-watch.timer
```

首次成功后，打开 `BASE_URL` 对应的网页查看历史消息。日志中 `baseline` 是首次同步时的最大消息编号，`sent=0` 属于正常情况。若首次抓取失败，先排查网络，再重新运行服务并启用定时器。

## 验证与排障

```bash
cd /opt/a_share_ma_monitor
systemctl list-timers --all 'tibo-watch*' 'terry-watch*'
journalctl -u tibo-watch.service -u terry-watch.service -n 40 --no-pager
tail -n 50 data/cron.log
./scripts/run_once.sh --heartbeat --dry-run
```

| 现象 | 先检查什么 |
| --- | --- |
| 11 点没有纳指日报 | 查看 `data/cron.log` 中的开市判断、时段和已发记录。开市状态不明且四只都无有效报价时会跳过 |
| 有文字却没有图 | 检查应用 ID、密钥、上传权限和中文字体。溢价图还需要足够历史净值 |
| Tibo 没有消息 | 看日志中的 `feeds` 和 `failed`。预览只看启动时有效的预告，不能回放所有历史帖 |
| Terry 有网页但推送落后 | 比较页面上的上游更新时间与检查时间，查看日志里的 `queued`、`sent` 和来源错误 |
| 定时器已启用，服务显示 inactive | 两个服务都是单次执行，运行结束会退出。核对定时器下次启动时间和上次运行日志 |
| 刚部署时巡检提示异常 | 预览不记录成功巡检，等第一次正式常规巡检完成再查。行情巡检不监测两个发言助手 |

开发环境运行测试可用以下命令。部分行情测试会访问公开接口，Terry 的真实归档样本未随仓库发布，对应测试会跳过。

```bash
cd /opt/a_share_ma_monitor
.venv/bin/python -m pip install pytest
.venv/bin/python -m pytest -q
```

## 更新与备份

- **行情助手**直接从仓库目录运行。保存本机配置后再更新代码。依赖变化时重新安装 `requirements.txt`，定时规则变化时重新运行安装脚本。GitHub Actions 只支持手动触发普通行情巡检，不会自动部署或定时推送。
- **Tibo 和 Terry** 从各自的 `/opt` 目录运行。更新仓库后，重新执行相应的程序文件和网页复制命令。若定时器或服务文件有变化，将新版 `.service` 和 `.timer` 复制到 `/etc/systemd/system/`，运行 `systemctl daemon-reload` 再重启对应的 `.timer`。更换群机器人时，还要分别重新生成两个服务的加密凭据，修改 `.env` 只会直接影响行情助手。
- **保留状态**。21:00 会把部分行情状态、交易流水、要闻去重和收盘溢价历史备份到 `data/backups/`，保留约 30 天。迁移前另行备份完整 `data/`、`/var/lib/tibo-watch/watch.db`、`/var/lib/terry-watch/archive.db` 及私有配置。复制数据库前先暂停相应定时器并等待服务退出，复制完成后再启用。加密凭据绑定本机，换机时用原始配置重新生成。
- **公开仓库不要提交** `.env`、机器人地址、应用密钥、交易记录、运行数据库、群消息、日志和备份。只添加打算公开的源码或文档，提交前检查暂存内容。

本项目用于信息整理。行情、参考净值和公开归档可能延迟，交易标签可能误判，请以原始数据和实际成交记录为准。
