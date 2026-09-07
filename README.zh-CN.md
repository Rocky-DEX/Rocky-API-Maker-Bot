# Rocky API Maker Bot

面向 [Rocky 现货 API](https://developers.rocky.exchange/zh-Hans/spot/intro) 的轻依赖客户端，提供 **Python** 和 **TypeScript** 两个版本，附三个可直接运行的示例：快速上手、带外部做市商所需安全机制的双边报价器、结算对账任务。Apache-2.0 许可。

## Rocky 的不同之处

Rocky 的现货成交在 **Canton Network** 上结算。如果你用自己的 Canton party（自营 validator 或受支持钱包）交易，每笔成交都是你的 party 与对手方 party 之间的两腿 DvP，现货余额是钱包的镜像，交易所手续费为零，而**你的 validator 要为每笔成交中你这一侧支付 Canton 流量费（以 CC 计）**。所以示例把成交当作有预算的资源，并对照结算记录而不只是下单受理做对账。请先阅读 [外部做市商指南](https://developers.rocky.exchange/zh-Hans/spot/onboarding/market-maker-guide)。

## 目录结构

```
python/      rocky_spot 包（签名、REST、WebSocket）+ examples/ + tests/
typescript/  src/（同样三个模块，零运行时依赖，Node ≥ 22）+ examples/ + test/
.env.example 两个版本共用的配置
```

两个客户端都覆盖完整的 `/api/v3` 接口面：公开行情、签名订单接口（`order`、含全部撤销的 `openOrders`、`allOrders`、带 `orderId` 的 `myTrades`）、`account`（含 `settlement` 分段信息）以及结算记录（`settlements`、`settlements/summary`）。签名逻辑在单元测试里对照公开的 HMAC 与 Ed25519 测试向量验证。

## 快速开始

```bash
cp .env.example .env   # 填入 ROCKY_API_KEY / ROCKY_API_SECRET（或 Ed25519 seed 文件）
set -a; . ./.env; set +a
```

Python 3.10+：

```bash
cd python
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest                          # 签名向量
python -m rocky_spot.signing    # 同上，一行命令
python examples/quickstart.py   # 公开数据 → 账户 → 挂一笔远离盘口的买单并撤销 → 成交 → 结算汇总
python examples/market_maker.py # 双边报价器（Ctrl-C 撤掉全部报价）
python examples/reconcile.py    # 结算记录报告
```

TypeScript（Node 22+）：

```bash
cd typescript
npm install
npm test                        # 签名向量
npm run quickstart
npm run mm
npm run reconcile
```

## 做市示例做了什么

1. 读取 `exchangeInfo` 过滤器（`tickSize`、`stepSize`、`minQty`、`minNotional`）和 `account.settlement`（`frozen` 时拒绝启动）。
2. 参考价取 `@depth5` 流的中间价（在 `reference()` 里换成你自己的行情源）。
3. 每 `MM_REQUOTE_S` 秒：用 `myTrades` 统计最近一小时成交数，读取 `settlements/summary` 和库存，然后要么**撤掉全部报价**（`DELETE /api/v3/openOrders`，权重 1，不计入订单桶）——因为成交预算用完或有结算 `failed`——要么重新挂出每侧 `MM_LEVELS` 档、按库存偏移的梯子。
4. 遇到 `-2010`（冻结）/ `-2012`（未注册）以及 SIGINT/SIGTERM 时停止，停止前一定先撤单。

它刻意写得简单。保留结构——过滤器、kill switch、成交预算、结算检查——替换定价逻辑即可。

## 密钥

- **HMAC**：由 Rocky 签发 `key` + `secret`。
- **Ed25519**（机构推荐）：自己生成 seed，只登记公钥。两个客户端都能从 seed 打印 base64 公钥，并接受 raw / hex / base64 / PKCS#8 PEM 格式的 seed 文件：

  ```bash
  openssl genpkey -algorithm ed25519 -out spot-ed25519.pem
  ROCKY_KEY_TYPE=ED25519 ROCKY_ED25519_SEED_FILE=./spot-ed25519.pem
  ```

## 限流与轮询

外部做市商使用 `ext-mm` 档位（每分钟 2400 权重、每 10 秒 100 单、每分钟 600 单）。撤单不计入订单桶。`myTrades` 与 `settlements` 权重为 10；两个客户端在每次调用后都暴露 `x-mbx-used-weight-1m` / `x-mbx-order-count-1m`。没有用户数据 WebSocket 流，成交需要轮询。

## 支持

接口参考：<https://developers.rocky.exchange/zh-Hans/spot/intro>。同样代码片段的快速上手页：<https://developers.rocky.exchange/zh-Hans/spot/quickstart>。欢迎提 issue 和 PR。
