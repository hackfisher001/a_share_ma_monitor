"""只分析 Terry 本人正文，不把回复引用、他人交易或条件句当作他的已执行交易。"""
import re

_TR = str.maketrans({
    "聞":"闻", "冊":"册", "錢":"钱", "優":"优", "員":"员", "費":"费",
    "別":"别", "談":"谈", "講":"讲", "張":"张", "報":"报", "證":"证", "號":"号",
    "買":"买", "賣":"卖", "倉":"仓", "開":"开", "補":"补", "點":"点", "碼":"码", "單":"单",
    "掛":"挂", "會":"会", "沒":"没", "賺":"赚", "筆":"笔", "減":"减", "頭":"头", "個":"个",
    "繼":"继", "續":"续", "這":"这", "幾":"几", "準":"准", "備":"备", "還":"还", "讓":"让",
    "過":"过", "現":"现", "資":"资", "計":"计", "劃":"划", "經":"经", "剛":"刚", "兩":"两",
    "時":"时", "們":"们", "權":"权", "選":"选", "擇":"择", "額":"额", "帳":"账", "進":"进", "裏":"里", "滿":"满", "話":"话",
    "嗎":"吗", "裡":"里", "體":"体", "轉":"转", "後":"后", "幣":"币", "賬":"账",
    "價":"价", "臺":"台", "種":"种", "認":"认", "關":"关", "長":"长", "對":"对", "漲":"涨",
    "獲":"获", "結":"结", "機":"机", "櫃":"柜", "與":"与", "來":"来", "動":"动", "暫":"暂",
    "該":"该", "議":"议", "實":"实", "慮":"虑", "觀":"观", "換":"换", "願":"愿", "擬":"拟",
    "損":"损", "為":"为", "獎":"奖", "積":"积", "險":"险", "錯":"错", "寫":"写", "戶":"户",
    "說":"说", "間":"间", "總":"总", "強":"强", "幫":"帮", "詐":"诈", "騙":"骗", "電":"电", "訊":"讯", "註":"注", "構":"构", "鯨":"鲸", "魚":"鱼", "鏈":"链", "發":"发", "軍":"军", "掃":"扫", "輪":"轮",
})
_ALIASES = {
    "特斯拉":"TSLA", "TESLA":"TSLA", "輝達":"NVDA", "辉达":"NVDA", "英伟达":"NVDA",
    "英偉達":"NVDA", "NVIDIA":"NVDA", "比特币":"BTC", "BITCOIN":"BTC", "以太坊":"ETH",
    "以太币":"ETH", "ETHEREUM":"ETH", "台积电":"TSM", "TSMC":"TSM",
    "微軟":"MSFT", "微软":"MSFT", "亚马逊":"AMZN", "亞馬遜":"AMZN", "蘋果公司":"AAPL",
    "苹果公司":"AAPL", "SPACEX":"SPCX", "GOOGLE":"GOOG", "谷歌":"GOOG",
}
_SYMBOLS = set("""
TSLA NVDA PLTR QQQ VOO GPIQ SPCX META GOOG GOOGL AMD SOXX TSM MSFT AMZN AAPL NFLX COIN
QQQI MU SNDK ICHR SKHY CEG IB01 SGOV SPY QQQM TQQQ SOXL BRK BRK.B MSTR CRCL AVGO
SOFI UNH UBER SMCI TLT IWM SCHD INTC NVDL GLD HOOD ORCL ASML ARM CRM AMAT APLD RKLB ASTS CRWD BABA QCOM SHOP COHR TTD TSLL MSFU
BTC ETH ADA ASTER BNB SOL XRP LUNA AAVE LTC DOGE KAS LINK USDT USDC BCH IBIT ETHA
""".split())
_TOKEN = re.compile(
    r"(?<![A-Za-z0-9_])\$?[A-Za-z][A-Za-z0-9]{0,7}(?:\.[AB])?(?![A-Za-z0-9_])|"
    + "|".join(k for k in _ALIASES if not k.isascii())
)
_OPTION = re.compile(r"(?<![a-z])(?:calls?|puts?|cc|csp|leaps?|options?)(?![a-z])|期权|选择权|\d\s*[cp](?![a-z])|\d\s+\w+\s+[cp](?![a-z])")
_QUOTE = re.compile(r"(?:\b(?:he|she|they|buffett|strategy|blackrock)\b|他[们]?|她[们]?|别人|群友|有人|大家|你|资金流|巴菲特|机构|散户|公司|主力|外资|管理层|基金|网友|分析师|鲸鱼|巨鲸|朋友|据说|新闻|信号|讯号|机器人)")
_PROMO = re.compile(r"冷钱包|活动开跑|加码延期|开户|邀请码|报名|注册|返现|刷卡|手续费|新用户|诈骗|安全警报|推广|限时优惠|推薦码|福利|赠送|免费领|补貼|信用卡|\breferral\b")
_OPTION_DONE = re.compile(r"卖了|买了|卖出|买入|(?:今天|最近|昨天|继续|刚刚|这几天).{0,8}[买卖]|开了|关掉了|已平仓|平了|\b(?:sold|bought|wrote|closed|opened|rolled)\b")
_ACTION = re.compile(r"买|卖|[建加补减出清平调开满重]仓|加码|减码|抄底|出掉|出清|止[损盈]|停[损利]|获利了结|做[多空]|空他|空单|多单|挂单|下单|补了|有补|加了|[加减]一点|\b(?:buy|bought|sell|sold|added|trimmed|closed|open|short|long|position|dca|rebalance)\b")
_HOLD = re.compile(r"仓位|持仓|持有|持股|现金比例|观望|定投|定期定额|\bdca\b|没卖|没加仓|没减仓|不动|均价|配置|重仓")
_VIEW = re.compile(r"看好|不看好|看空|看多|反弹|牛市|熊市|估值|买点|卖点|回撤|高估|低估|我没忍住|不敢卖|只买现货|我买的|一直都在买|财报|跌破|涨幅|涨跌|看涨|看跌|震荡|多头|空头")
_NEG = re.compile(r"没有|没[再有在买卖想打加减补开下平清做挂]|还没|从没|不[会想要买卖打加减补做清敢能太再准用]|并非|从不|不是|别买|别卖|未[做卖买加减成交]|不曾|不考虑|绝不|无意|\b(?:not|never|no|haven't|didn't|did not|won't|without)\b")
_UNCERTAIN = re.compile(r"可能|假如|如果|假设|万一|要是|除非|的话|要不然|能否|建议|考虑|应该|适合|可以|有机会|希望|要买|要卖|要加仓|要减仓|准备|打算|想要|或许|想[买卖加减空做]|计划|预计|等到|想过|一旦|等[涨跌]|再说|\b(?:if|want|plan|would|should|may|might|could|will|going to)\b")
_PLAN = re.compile(r"打算|准备|计划|预计|想要|我想|考虑|想[买卖加减空做]|我要|(?:今天|明天|今晚|下周)要|预计|明天|待会|等会|晚点|预计要|想去|意向|有意|我.{0,4}会|会.{0,4}(?:卖|买|加仓|减仓|止盈|止损|做空|补仓|清仓)|我要|[上下]一[个次].{0,15}(?:加仓|买入|减仓|卖出)点|目标价|将[买卖]|\b(?:i|we) (?:will|want|plan|intend)|\bplanning to\b")
_ORDER = re.compile(r"挂(?:了|出|着|上)?(?:[一两几个笔小大张价限买卖0-9 ]{0,6})单|下(?:了)?(?:一|个|一笔)?单|限价单|\b(?:placed|limit) (?:a |an )?(?:limit )?(?:buy |sell )?order\b")
_ORDER_FAIL = re.compile(r"(?:没|未|尚未|没有|部分未)成交|撤单|取消订单|\bunfilled\b")
_BUY = re.compile(r"买(?:入|了|到|进|回)|加仓|补仓|加码|建仓|补了|加了|有补|加一点|抄底|\b(?:added|bought|purchased)\b")
_SELL = re.compile(r"卖(?:出|了|掉|光|完)|清仓|减仓|减码|出清|出掉|止盈|止损|停损|停利|获利了结|\b(?:trimmed|sold|exited|liquidated)\b")
_OTHER_TRADE = re.compile(r"开(?:了)?(?:多|空)单|开了.{0,12}[空多]单|做(?:了)?[空多]|平仓|回补空单|平掉|\b(?:shorted|closed|opened)\b|(?:仓位|持仓)关掉了|放进去.{1,12}里面了")
_DONE = re.compile(r"[买卖][入出]了|买了|卖了|加了|补了|做[空多]了|平仓了|已[经]?|昨天|刚[刚才]?|今天|昨晚|前天|上周|最近几天|这几天|前两天|[加补建平减清]仓了|[加减]码了|[卖买出砍平]掉了|了结了|成交了|开了|做了|已成交|[卖买]光了|有补|\b(?:added|bought|sold|trimmed|exited|closed|purchased|shorted|liquidated|opened)\b")


def _symbols(text):
    result = []
    text = re.sub(r"google\s+(?:sheets?|docs?|drive|map[s]?)", "", text, flags=re.I)
    for token in _TOKEN.findall(text):
        code = token.lstrip("$").upper()
        if code in _ALIASES:
            code = _ALIASES[code]
        elif code not in _SYMBOLS and not (token.startswith("$") and code.isalpha() and len(code) <= 5):
            continue
        if code in {"USD", "DCA", "ETF", "KYC", "US", "AI", "CALL", "PUT", "CC"}:
            continue
        if code not in result:
            result.append(code)
    return result


def _sentence(s, symbols):
    # 数值只当原文的一部分，不把美元价格当成股票代码。
    option = bool(_OPTION.search(s))
    holding, action = _HOLD.search(s), _ACTION.search(s)
    view = ("view", "持仓观点") if holding else ("view", "投资观点")
    market = bool(symbols or holding or option or _VIEW.search(s) or re.search(r"股[票市数]|期货|定投|配息|现金仓|仓|杠杆|币价|证券|大盘|加码|减码|均价|止盈|止损", s))
    default = view if market else ("other", "其他发言")
    if not (action or option or _ORDER.search(s) or _OTHER_TRADE.search(s)):
        return default
    if re.search(r"[?？]|请问|你看|我说过|据报道|新闻报道|举个例子|当年|上个月|个月前|谁|了吗|如何|反问|恭喜|(?:有|该)买的|(?:买|卖)到.+的朋友|(?:欠|想)买了", s):
        return default
    if re.match(r"^(?:新闻|.+?董事|.+?执行长|.+?高管|.+?经理|.+?首席|.*?大股东|.+?集团|跟单|据报)", s):
        return default
    if _ORDER_FAIL.search(s):
        return ("view", "未成交或撤单")
    # “我挂了一单”不能当作“已经买入”。
    order = s.split("其他")[0]
    if _ORDER.search(order) and not _NEG.search(order) and not _UNCERTAIN.search(order) and not _QUOTE.search(order):
        if not re.search(r"机制|操作|教程|交易所|如何|教学|已成交|成交了", s):
            return ("plan", "挂单待确认") if market or "我" in s else default
    if _NEG.search(s) or re.search("没.{0,4}(?:买|卖|加仓|持有)|未曾|不再|不必|沒打算|没打算", s):
        return view if market or re.search("卖掉|卖出|买入|做空", s) else default
    if _QUOTE.search(s.replace("空他","空").replace("其他","其余").replace("这些公司","这些标的")) or re.search(r"转发|举例|听说|网友|他说|她说|引述|转述|\brt @|馬斯克|马斯克|黄仁勋|黃仁勳|大户|其他人|ceo|cfo|musk|这家公司|高管|川普", s):
        return default
    # 英文报道中，避免把第三人的操作归给作者。没有主语的短句按作者惯用语处理。
    en = re.search(r"\b(?:sold|bought|added|trimmed|shorted|purchased|closed|exited|opened)\b", s)
    if en and s[:en.start()].strip():
        prefix = s[:en.start()].strip()
        if not re.fullmatch(r"(?:i|we|just|also|only|have|today|yesterday|again|recently|[ ,.!]+)+", prefix):
            return default
    if _PLAN.search(s) and (action or option or _ORDER.search(s)):
        if re.search("要是你|如果你|希望|应该|建议|本来想.*但是|买点|卖点|可能|有机会", s):
            return default
        label = "期权计划" if option else "操作计划"
        if re.search("减仓|卖出|出掉|止盈|清仓|减码|卖", s) and not option:
            label = "卖出计划"
        elif re.search("加仓|加码|补仓|建仓|买入|买", s) and not option:
            label = "买入计划"
        elif re.search("想空|做空", s) and not option:
            label = "做空意向"
        return "plan", label
    if re.search(r"(?:若|有望|会不会|条件|假定|本来|差点|差一点|本想|本打算)",s):
        return default
    if _UNCERTAIN.search(s) or re.search("买的时候|卖的时候|一直都会|教学|观点|每次|常常|通常|太欠|有价值|最好的|喊清仓|应对|比较好|[呢吧]|本来|之前|以前|上次|当时|回顾|过去|去年", s):
        return default
    if re.search(r"定期定额|定投|(?<![a-z])dca(?![a-z])", s) and not _DONE.search(s):
        return "view", "定投策略"
    if option:
        if re.match("开个", s):
            return "plan", "期权计划"
        if _OPTION_DONE.search(s) or re.search(r"(?:已开|短卖|卖出|持续卖)", s):
            if re.search("仓位关掉了|平仓|买回|closed", s):
                return "trade", "期权平仓"
            if re.search(r"(?:买了|买入|加仓|补仓)", s) and re.search(r"卖|short", s):
                return "trade", "组合操作"
            if re.search(r"卖|short|sold|wrote", s):
                return "trade", "卖出期权"
            return "trade", "期权操作"
        return "view", "期权观点"
    if _OTHER_TRADE.search(s) and _DONE.search(s) and (market or re.search("做空|做多|平仓|多单|空单",s)):
        return "trade", "仓位调整"
    buy, sell = _BUY.search(s), _SELL.search(s)
    if not (buy or sell):
        return default
    if not (market or re.search(r"\d+\s*股|(?:^我)?卖掉了$|^我(?:已|刚|今天|昨天)?(?:卖出|买入|清仓)了?$", s)):
        return default
    # 作者常简写成“买入 QQQ VOO”“加仓 Meta@530”，限简短且有标的的陈述。
    compact = symbols and len(s) < 60 and re.match(r"^(?:我|刚刚|已|刚|再次|又|再|继续|\$?[\d,.]+\s*){0,3}\s*(?:买入|卖出|建仓|清仓|加仓|补仓|减仓|减码|加码|出清|止损|止盈)", s)
    if not (compact or _DONE.search(s)):
        return default
    if re.search(r"跌到|跌破|涨到|超过|关口|等回调|我会|就会|才会|我想|买入机会|准备|买入价|加仓点|便宜|太贵|买点|卖点|值得买|卖得好|加仓的|买入的|不小心|误按", s):
        return default
    if buy and sell:
        return "trade", "组合操作"
    if sell:
        if re.search("清仓|出清|卖光|卖完|liquidated|sold all",s):
            return "sell", "清仓"
        return "sell", "减仓" if re.search("减仓|减码|trimmed|卖(?:了|出了)(?:一)?[些点半]", s) else "卖出"
    if "建仓" in s:
        return "buy", "建仓"
    return "buy", "加仓" if re.search("加仓|补仓|加码|补了|加了|有补|added", s) else "买入"


def analyse(text: str) -> dict:
    """返回分类、简体中文标签、正文提及的标的及相关原句。仅分析第一人称发言。"""
    text = (text or "").strip()
    result = {"kind": "other", "label": "其他发言", "symbols": [], "evidence": text[:180]}
    plain = re.sub(r"https?://\S+", " ", text, flags=re.I).translate(_TR)
    if not plain.strip() or _PROMO.search(plain):
        return result
    result["symbols"] = _symbols(plain)
    priority = {"other": 0, "view": 1, "plan": 2, "buy": 3, "sell": 3, "trade": 3}
    # 保留问句末尾，避免“昨天买了 NVDA？”被误读成陈述句。
    for raw in re.split(r'(?<=[。！？!?；;])|(?<![Aa]dded)(?<![Aa]dded")\n+|(?<!\d)\.\s+', text):
        raw = raw.strip()
        if not raw or raw.startswith((">", "「", "“", '"', "http")):
            continue
        s = re.sub(r"https?://\S+", " ", raw).translate(_TR).lower().strip(" 。！!，,")
        if not s:
            continue
        # 只在先确认了交易时，允许忽略句尾补充说明中的未来假设。
        if re.search(r"(?:买了|卖了|补了|加仓了)", s):
            s = re.split(r"[（(]如果", s, 1)[0]
        kind, label = _sentence(s, _symbols(s))
        if priority[kind] > priority[result["kind"]]:
            result.update(kind=kind, label=label, evidence=raw[:180])
        elif priority[kind] == priority[result["kind"]] == 3 and kind != result["kind"]:
            result.update(kind="trade", label="组合操作", evidence=text[:180])
    return result
