"""店长 Agent + 专家团队编排（薄思考）。

团队结构（1 店长 + 4 专家）：
- StoreManager（店长 Agent）      分诊：看懂用户要什么，派给对的专家
- SalesAnalyst（经营分析 Agent）  销量 / 成本 / 优惠测算（复用 business.py，纯本地计算）
- CampaignPlanner（活动方案 Agent）策划活动 / 定优惠 / 出方案（复用 evaluate_promotion）
- Copywriter（文案生成 Agent）     把方案写成多平台文案（复用 providers/copywriting）
- PosterDesigner（海报生成 Agent） 产品海报（复用 providers/image）

设计原则（平衡「思考时间」与「编排设计」）：
1. 能写死的编排写进代码，不让模型来回「想」；
2. 模型只在两处出手：店长分诊（1 次）+ 被调用的专家产出（各 1 次）；
3. 缺信息不逐项追问，用默认值 + 可点选兜底；
4. 复用 business.py / providers 的全部能力，前端与 store/api 契约不变。

本模块只负责「编排」，不重复实现任何经营计算或文案/生图逻辑。
"""
from __future__ import annotations

import os
import re
from datetime import date, timedelta
from uuid import uuid4

from . import business
from .contracts import Brief
from ..config import AGENT_USE_MOCK as USE_MOCK

# 商品名 → demo 商品外的常见别名（用户可能用口语/别名称呼模拟商品）。
# 说明：demo 商品（茉莉鲜奶茶等）仅用于「经营分析/成本测算」这类需要历史销量数据的场景；
# 活动策划/海报/文案一律优先走 RAG 或主动问用户主打产品，不再静默套用 demo 商品。
_SKU_ALIASES = {
    '茉莉': 'T001', '茉莉花': 'T001', '茉莉奶绿': 'T001',
    '乌龙': 'T002', '乌龙奶茶': 'T002',
    '红茶': 'T003', '红茶奶茶': 'T003',
}

# ---------------------------------------------------------------------------
# 活动策划：主题 → 主打产品参考选项（用户最终确认版，应季推荐，可点选或自定义）
# ---------------------------------------------------------------------------
_CAMPAIGN_THEME_PRODUCTS = {
    '圣诞': ['南瓜燕麦拿铁', '热红酒风味特调', '肉桂苹果派', '草莓巴斯克'],
}
# 未命中主题时的通用参考选项。
_CAMPAIGN_GENERIC_PRODUCTS = ['招牌奶茶', '鲜果茶系列', '咖啡系列', '甜品/轻食套餐']

# 折扣候选：第二杯打几折（label, pay_bps）。pay_bps=10000 表示不打折。
_CAMPAIGN_OFFERS = [
    ('第二杯半价', 5000),
    ('第二杯七折', 7000),
    ('第二杯八折', 8000),
    ('不打折（原价）', 10000),
]

# 圣诞活动玩法库：每项 (玩法名, 完整玩法规则)。
# 设计取向：跳出单纯「集勋章」——玩法差异化，有互动、有物料、有转化、有校园适配。
# 「结伴」类玩法天然承接折扣计算模块（第二杯半价）。
_CHRISTMAS_PLAYS = [
    ('麋鹿寻踪寻宝', '门店及校园指定点位共藏 5 只迷你麋鹿摆件。找到麋鹿后拍照，搭配购买任意一款圣诞系列产品，出示照片核验：找到 1 只赠圣诞主题贴纸；找到 3 只解锁整套圣诞系列饮品买一送一；集齐 5 只赠草莓巴斯克 / 肉桂苹果派（二选一）。可与结伴活动叠加。'),
    ('圣诞结伴暖饮局', '双人同行选购圣诞系列，第二杯半价，额外附赠一张圣诞合影小卡片，可贴在门店圣诞留言墙。'),
    ('圣诞盲盒礼赠', '购买圣诞单品，随单附赠随机小礼（贴纸 / 糖霜饼干 / 优惠券），少数订单藏大额券惊喜，开盒才有结果。'),
    ('圣诞许愿换赠', '消费后写下心愿贴在门店许愿墙，活动结束抽取若干心愿，中奖用户可免费兑换一份圣诞主打品。'),
    ('圣诞限定拼图挑战', '每买一款圣诞产品拿到一张拼图碎片，集齐整套四块碎片，直接兑换一份甜品（肉桂苹果派 / 草莓巴斯克二选一）。'),
    ('圣诞夜限时派送', '傍晚特定时段下单圣诞款，支持校园定点配送，附赠圣诞装饰小挂饰。'),
    ('圣诞 DIY 装饰包', '少量加价随饮品拿到迷你装饰包（糖珠、小挂牌），DIY 装饰饮品或甜品，拍照发社交平台可领小额券。'),
    ('圣诞打卡集章明信片', '明信片共 4 个空白位置，每打卡一款圣诞产品盖一个圣诞印章，盖满兑换限定周边。'),
    ('圣诞交换小礼', '用户自带一份小零食 / 小挂件到店参与交换，同时下单圣诞饮品即可参与。'),
    ('灯串线索寻宝', '藏带编号的灯串吊牌，靠吊牌上的简短线索寻找下一个点位，追到终点领取福利。'),
    ('雪人暗号任务', '找到雪人立牌拍照，向店员说出专属暗号，拿到小赠品。'),
]

# 默认方案组合：出完整活动方案时的默认搭配（麋鹿寻宝 + 结伴第二杯半价）。
_CAMPAIGN_DEFAULT_PLAYS = ['麋鹿寻踪寻宝', '圣诞结伴暖饮局']


def _default_points(name: str) -> str:
    """产品没有现成卖点时，根据名称自动预填几条（用户可再补充，不再追问）。"""
    return '；'.join(_default_point_options(name)[:4])


# 4 字卖点词库：按产品名关键词命中，供「卖点选择题」展示（也可作默认卖点）。
_POINT_LEXICON = {
    '抹茶': ['抹茶浓郁', '茶香回甘', '宇治抹茶'],
    '绿茶': ['绿茶清鲜', '茶香回甘', '现泡茶底'],
    '柠檬': ['真实果肉', '柠檬清香', '酸甜解腻'],
    '莓': ['真实果肉', '莓果酸甜', '果香浓郁'],
    '橙': ['真实果肉', '橙香清甜', '维C满满'],
    '果': ['真实果肉', '果香浓郁', '酸甜新鲜'],
    '咖啡': ['现磨咖啡', '醇厚回甘', '香气饱满'],
    '美式': ['现磨咖啡', '醇厚提神', '零糖低卡'],
    '浓缩': ['现磨咖啡', '浓香醇厚', '提神醒脑'],
    '拿铁': ['真鲜奶奶源', '丝滑绵密', '奶香醇厚'],
    '奶茶': ['真鲜奶奶源', '丝滑顺口', '奶香醇厚'],
    '鲜奶': ['真鲜奶奶源', '奶香醇厚', '丝滑不腻'],
    '奶绿': ['真鲜奶奶源', '茶香清鲜', '丝滑顺口'],
    '椰': ['生椰清甜', '椰香浓郁', '清爽不腻'],
    '茉莉': ['茉莉花香', '茶香清鲜', '现泡茶底'],
    '乌龙': ['乌龙茶香', '现泡茶底', '回甘醇厚'],
    '红茶': ['红茶醇香', '现泡茶底', '暖胃温和'],
}
# 通用兜底卖点（不依赖具体品类），保证任何产品都有得选。
_POINT_GENERIC = ['真材实料', '低卡低糖', '现制现做', '口感顺滑', '颜值在线', '性价比高', '健康轻负担']


def _default_point_options(name: str) -> list[str]:
    """根据产品名生成一组 4 字卖点选项（最多 6 个），供「卖点选择题」使用。

    命中关键词的品类卖点排在前面，再补通用卖点，去重后截断到 6 个。
    """
    n = name or ''
    picked: list[str] = []
    for kw, pts in _POINT_LEXICON.items():
        if kw in n:
            for p in pts:
                if p not in picked:
                    picked.append(p)
    for p in _POINT_GENERIC:
        if p not in picked:
            picked.append(p)
    return picked[:6]


def _parse_chosen_points(text: str, options: list[str]) -> list[str] | None:
    """从用户这句回答里解析「卖点选择」。

    - 命中「就用默认卖点写」→ 返回特殊标记（调用方用默认卖点）；
    - 命中预设卖点选项（或带「卖点」前缀的选项文字）→ 返回命中的卖点列表；
    - 用户自己输入了非空文字（不含风格词）→ 当作自定义卖点，原样返回；
    - 什么都没识别到 → 返回 None（表示还没选卖点）。
    """
    t = (text or '').strip()
    if not t:
        return None
    # 兜底：用户点「就用默认卖点写」→ 返回空列表表示"用默认"，调用方据此回退 _default_points。
    if '默认' in t or '就用这些' in t or '直接写' in t or '开写' in t:
        return ['__default__']
    # 先剥离「卖点」引导词，再判断是否命中预设选项。
    stripped = re.sub(r'^卖点[·、：:\s]*', '', t)
    hit = []
    for opt in options:
        if opt in t or opt in stripped:
            if opt not in hit:
                hit.append(opt)
    if hit:
        return hit
    # 没命中预设选项：若这句不像风格回答（不含 A/B/自然/活泼等词），就当作自定义卖点。
    if re.search(r'A|B|自然|平实|活泼|俏皮|可爱', t):
        return None
    # 自定义卖点：原样返回（可含多个，用逗号/顿号/分号/空格分隔后去空）。
    parts = re.split(r'[，,、；;\n\s]+', t)
    parts = [p.strip() for p in parts if p.strip()]
    return parts or None


def _ask_style_and_points(product: dict, chosen_style: str | None = None) -> dict:
    """问风格 + 卖点（同一条消息里两样都问），返回给前端的 reply + suggestions。

    chosen_style 已选时不再重复问风格，只问卖点。
    """
    name = product.get('name', '')
    opts = _default_point_options(name)
    suggestions: list[str] = []
    if not chosen_style:
        suggestions += ['A. 自然平实', 'B. 活泼俏皮']
        reply = f"好嘞，写「{name}」的文案。先选个风格，再挑一两个卖点（也可以直接输入你想要的卖点）："
    else:
        style_label = '自然平实' if chosen_style == 'natural' else '活泼俏皮'
        reply = f"风格已选「{style_label}」。再挑一两个卖点（可点选，也可直接输入）："
    suggestions += [f"卖点·{p}" for p in opts]
    suggestions.append('就用默认卖点写')
    return {'reply': reply, 'stage': 'collecting', 'pending_fields': [],
            'options': [], 'suggestions': suggestions}


def _resolve_product(state: dict) -> dict:
    """解析用户想要的产品，返回 {name, points, price, brand, category, source}。

    优先级（用户要求：优先走 RAG 产品库，不再先匹配 demo 的 3 个模拟商品）：
    1. 先从用户文本剥离动作词/平台词，得到商品名候选，直接去 RAG 产品库检索真实产品；
       命中就用它的真实名称/卖点/价格/品牌/类别，绝不静默降级成别的商品；
    2. RAG 检索不到 → 才回退到 demo catalog（T001/T002/T003）按别名匹配；
    3. 都找不到 → 返回 None，由调用方给出「告诉我想写哪款」的引导。

    source 标记：'rag'（RAG 知识库真实产品）| 'catalog'（demo 模拟商品）| None。
    """
    b = state.get('brief', {})
    text = state.get('text', '')
    catalog = business.catalog(b)
    # 1. 优先去 RAG 产品库检索真实产品（用户提到的商品名）。
    from .. import rag
    # 从整句话里剥离「帮我写/做个/的海报/文案」等动作与平台词，尽量还原商品名，
    # 提高 RAG 产品检索的命中率（整句检索会稀释得分）。
    _noise = ('帮我', '写一条', '写一条', '写', '做个', '做张', '生成', '给我', '来一段', '来一条',
              '出一条', '出一段', '的', '海报', '配图', '文案', '标题', '内容', '小红书', '抖音',
              '公众号', '一条', '一张', '一篇', '活动', '推广', '宣传',
              '用这张参考图', '参考图', '参考海报', '构图', '风格', '和', '主体换成', '换成', '做一张', '来一张')
    _name_candidate = text
    for w in _noise:
        _name_candidate = _name_candidate.replace(w, '')
    _name_candidate = re.sub(r'[，。！？!?、,.：:；;\s]+', ' ', _name_candidate).strip()
    # 依次尝试：剥离后的候选名 → 整句；阈值对候选名更宽松。
    hits = None
    for candidate, threshold in ((_name_candidate, 0.20), (text, 0.30)):
        if not candidate:
            continue
        _hits = rag.search_products(candidate, top_k=3, use_vector=False)
        if _hits and _hits[0].get('score', 0.0) >= threshold and _hits[0].get('product_name'):
            hits = _hits
            break
    if hits and hits[0].get('product_name'):
        h = hits[0]
        # 防串货：词法检索会因「橙漫生椰拿铁」包含「生椰拿铁」子串而把前者排第一。
        # 若检索结果里有一条产品名与用户候选名「完全相等」（归一化后），优先采用它，而不是盲目取第一名。
        if _name_candidate:
            _want = rag._normalize_product_name(_name_candidate)
            for _hh in hits:
                if _hh.get('product_name') and rag._normalize_product_name(_hh['product_name']) == _want:
                    h = _hh
                    break
        import re as _re
        facts = []
        for label in ('卖点', '规格', '热量', '成分'):
            m = _re.search(rf'{label}[:：]([^；;]*)', h.get('text') or '')
            if m and m[1].strip():
                facts.append(m[1].strip())
        points = '、'.join(facts) if facts else (h.get('category') or '饮品')
        price = ''
        pm = _re.search(r'价格[:：]([^；;]*)', h.get('text') or '')
        if pm:
            price = pm[1].strip()
        return {'name': h['product_name'], 'points': points, 'price': price,
                'brand': h.get('brand', ''), 'category': h.get('category', ''),
                'sku_id': None, 'source': 'rag'}
    # 2. RAG 检索不到，才回退到 demo catalog（T001/T002/T003）。
    if b.get('sku_id') and b['sku_id'] in catalog:
        p = catalog[b['sku_id']]
        return {'name': p['name'], 'points': '、'.join(p.get('selling', [])) or '鲜奶茶饮',
                'price': f"¥{p['price']/100:.2f}" if p.get('price') else '',
                'brand': '', 'category': '', 'sku_id': b['sku_id'], 'source': 'catalog'}
    for alias, sku in _SKU_ALIASES.items():
        if alias in text and sku in catalog:
            p = catalog[sku]
            return {'name': p['name'], 'points': '、'.join(p.get('selling', [])) or '鲜奶茶饮',
                    'price': f"¥{p['price']/100:.2f}" if p.get('price') else '',
                    'brand': '', 'category': '', 'sku_id': sku, 'source': 'catalog'}
    # 3. RAG 和 demo catalog 都找不到：若用户剥离动作词后仍留下了明确的商品名，
    #    就当作自定义产品直接用（用户自己说的产品），不再返回 None 卡住。
    if _name_candidate and len(_name_candidate) >= 2:
        return {'name': _name_candidate, 'points': _default_points(_name_candidate),
                'price': '', 'brand': '', 'category': '', 'sku_id': None, 'source': 'custom'}
    # 4. 什么都没识别到，返回 None，由调用方引导用户说出产品。
    return None

# 团队角色（中文展示名 + 英文标识），供进度提示与日志使用。
TEAM = {
    'manager': {'name': '店长 Agent', 'key': 'StoreManager'},
    'analyst': {'name': '经营分析 Agent', 'key': 'SalesAnalyst'},
    'planner': {'name': '活动方案 Agent', 'key': 'CampaignPlanner'},
    'copywriter': {'name': '文案生成 Agent', 'key': 'Copywriter'},
    'poster': {'name': '海报生成 Agent', 'key': 'PosterDesigner'},
}

# 用户主动要海报时才会触发海报 Agent 的关键词。
_POSTER_WORDS = ('海报', '配个图', '配图', '做个图', '做张图', '生成图片', '生成海报', '出图', '图片')


# ---------------------------------------------------------------------------
# 店长 Agent：分诊（这是整套流程里唯一一次「理解意图」的模型调用点）
# ---------------------------------------------------------------------------

def _extract_brief(state: dict) -> dict:
    """轻量字段提取（规则，不调模型）。

    从用户文本里识别商品/平台/优惠/日期，补进 brief；提取不到用默认值兜底，
    避免像旧版那样逐项追问。这是「能写死就不调模型」原则的落地。
    """
    text = state.get('text', '')
    b = dict(state.get('brief', {}))
    # 商品：按名称或编号匹配 catalog。匹配不到就保持 sku_id 为空，
    # 不再静默兜底成第一个商品——真正的商品解析交给 _resolve_product，
    # 它会在 catalog 找不到时去 RAG 产品库检索真实产品（如「抹茶丝绒拿铁」）。
    catalog = business.catalog(b)
    if not b.get('sku_id'):
        for sku, p in catalog.items():
            if p['name'] in text or sku in text:
                b['sku_id'] = sku
                break
        else:
            for alias, sku in _SKU_ALIASES.items():
                if alias in text and sku in catalog:
                    b['sku_id'] = sku
                    break
    # 平台：小红书/抖音/公众号。
    for label, value in [('小红书', 'xiaohongshu'), ('抖音', 'douyin'), ('公众号', 'wechat_official_account')]:
        if label in text:
            b['platform'] = value
            break
    if not b.get('platform'):
        b['platform'] = 'xiaohongshu'
    # 优惠：第二杯半价/七折/不打折等。
    if '第二杯半价' in text or '第二杯五折' in text or '半价' in text:
        b['offer'] = {'type': 'second_cup_discount', 'pay_bps': 5000}
    elif re.search(r'第二杯(?:改成|改为|调整为)?\s*([一二三四五六七八九]|\d(?:\.\d)?)折', text):
        m = re.search(r'第二杯(?:改成|改为|调整为)?\s*([一二三四五六七八九]|\d(?:\.\d)?)折', text)
        raw = m[1]
        digits = '一二三四五六七八九'
        discount = digits.index(raw) + 1 if raw in digits else float(raw)
        b['offer'] = {'type': 'second_cup_discount', 'pay_bps': int(discount * 1000)}
    elif '不打折' in text or '原价' in text or '取消优惠' in text:
        b['offer'] = {'type': 'none', 'pay_bps': 10000}
    # 日期：YYYY-MM-DD 区间，或「下周」。
    dates = re.findall(r'\d{4}-\d{2}-\d{2}', text)
    if len(dates) >= 2:
        b['start_date'] = dates[0]
        b['end_date'] = dates[1]
    elif '下周' in text and not b.get('start_date'):
        today = date.today()
        start = today + timedelta(days=7 - today.weekday())
        b['start_date'] = start.isoformat()
        b['end_date'] = (start + timedelta(days=7)).isoformat()
    return b


def _classify(text: str, brief: dict) -> str:
    t = text.strip()
    # 用户点选方案（「选择第二杯5折」带 patch.offer）→ 直接出方案，不再重新给候选。
    if brief.get('offer') and re.search(r'选择|选这个|就这个|用这个|确定', t):
        return 'planner_chosen'
    # 追问优先（借鉴 agent-team 分支）：店长记忆里有上一轮结果，且这句话像追问
    # （短问句、有疑问词/问号、没有「帮我做/写/生成」等强任务动词）→ 交给追问记忆回答。
    from ..providers import keeper_memory
    _task_verbs = ('帮我', '做个', '做张', '写', '生成', '出一张', '出一条', '看看', '分析', '测算', '策划', '选择', '选')
    if (keeper_memory.get_context() and len(t) <= 40
            and re.search(r'？|\?|吗|呢|怎么样|为什么|怎么算|如何|多少|觉得|建议', t)
            and not any(v in t for v in _task_verbs)):
        return 'chat'
    # 明确要海报 → poster
    if any(w in t for w in _POSTER_WORDS):
        return 'poster'
    # 明确要写文案 / 出内容 → copywriter
    if re.search(r'写.*(文案|标题|内容)|文案|标题|写一段|写点|来一段|出一段|生成.*文案', t):
        return 'copywriter'
    # 只做经营分析 / 看数据 / 优惠收益测算 → analyst
    if re.search(r'(卖得|销量|卖得|卖了多少|看看.*(数据|销量|经营|利润|毛利|成本|收益)|分析.*(销量|数据|利润|成本)|最近.*(销量|经营)|哪个.*(卖得|销量|利润|划算)|滞销|动销|利润|毛利|成本|收益|测算|划算|赚不赚|赚钱)', t):
        return 'analyst'
    # 活动 / 促销 / 优惠 / 方案 → planner
    if re.search(r'(活动|促销|优惠|折扣|第二杯|半价|打折|方案|策略|策划|ROI|推广|营销)', t):
        return 'planner'
    # 既有商品又要求文案+图的完整需求 → full（活动方案+文案+海报一条龙）
    if re.search(r'(全套|一条龙|方案.*(文案|海报)|文案.*海报|海报.*文案)', t):
        return 'full'
    return 'chat'

    # 注意：上面的规则分支用于离线演示与快速兜底。真实 LLM 模式可在此处
    # 追加一次轻量分诊调用；为控制模型调用次数，规则已覆盖绝大多数演示场景。


def _manager_dispatch(state: dict) -> dict:
    """店长 Agent：分诊并返回派单结果 + 给用户的一句团队话术。"""
    # 策略确认（operation=confirm）时，意图已在 invoke 里定为 planner_chosen，
    # 这里不再重新分诊（confirm 的 text 为空，重新分类会误判为 chat）。
    if state.get('operation') == 'confirm':
        intent = 'planner_chosen'
        state['team_intent'] = intent
    else:
        # 每轮必须重新分类：服务端会把上一轮持久化的 state（含旧 team_intent）读出来，
        # 盲信遗留值会让第二轮沿用第一轮的意图（追问/新任务全被旧 intent 劫持）。
        state.pop('team_intent', None)
        # 上一轮问了「风格/卖点」、这轮用户在回选择 → 直接回文案 Agent 用暂存产品生成。
        # pending_copy 存在说明文案 Agent 正在等用户补充风格或卖点，此时无论用户说什么都别再分诊。
        if state.get('pending_copy'):
            intent = 'copywriter'
        elif state.get('pending_campaign'):
            # 活动策划正在多轮收集（主打产品/折扣），这轮用户在回选择 → 继续走活动方案 Agent。
            intent = 'planner'
        elif state.get('pending_analysis'):
            # 经营分析正在多轮收集（ABCD 看哪块），这轮用户在回选择 → 继续走经营分析 Agent。
            intent = 'analyst'
        elif state.get('pending_poster'):
            # 海报正在等模板选择（A/B/C），这轮用户在回选择 → 继续走海报 Agent。
            intent = 'poster'
        else:
            t = (state.get('text') or '').strip()
            intent = _classify(t, state.get('brief', {}))
            last = state.get('last_poster')
            # 海报修改反馈（规则层，快路径）：上一张海报已完成，这句话像在对它提修改意见
            # （「太丑了/杯子不用透明的」），不按「换个卖点」流程走 → 直接进海报改图模式。
            if _looks_like_poster_feedback(t, last):
                state['_poster_revision'] = t
                intent = 'poster'
            elif intent == 'chat' or (last and intent == 'poster'):
                # 规则不确定（落到兜底 chat / 有上一张海报但没识别出反馈）→ 调轻量 flash 模型
                # 判一次意图。失败/超时/离线都退回规则结果，不影响可用性。
                llm = _llm_intent(t, state)
                if llm == 'poster_revise' and last:
                    state['_poster_revision'] = t
                    intent = 'poster'
                elif llm and llm != 'chat':
                    intent = llm
        state['team_intent'] = intent
    # 团队话术：让「团队协作」对用户可见，但不啰嗦。
    role_hint = {
        'analyst': '经营分析 Agent 正在查看经营数据',
        'planner': '活动方案 Agent 正在策划活动',
        'planner_chosen': '活动方案 Agent 正在整理方案，文案与海报生成 Agent 正在产出',
        'copywriter': '文案生成 Agent 正在撰写文案',
        'poster': '海报生成 Agent 正在出图',
        'full': '正在调度经营分析、活动方案、文案与海报四个 Agent 协作',
        'chat': '店长 Agent',
    }[intent]
    return {'team_intent': intent, 'role_hint': role_hint}


# ---------------------------------------------------------------------------
# 专家 Agent 1：经营分析 Agent（纯本地计算，不调模型）
# ---------------------------------------------------------------------------

def _sales_analyst(state: dict) -> dict:
    """经营分析 Agent：销量 / 成本 / 测算，直接复用 business.py 的本地工具。

    优先级：经营看板（analytics.db）有真实商品事实时，用看板数据给出更有洞察的
    分析（售价 / 单杯成本 / 销量排名 / 毛利），否则回退到 demo 合成数据。
    """
    b = state['brief']
    text = state.get('text', '')
    # 看板有数据 → 优先用看板真实商品事实，替代 demo 硬编码。
    board_facts = business.analytics_product_facts()
    if board_facts:
        return _sales_analyst_from_board(state, board_facts)
    summary = business.call_tool('get_sales_summary', b)
    tools = {'get_sales_summary': summary}
    if b.get('sku_id'):
        constraints = business.call_tool('get_business_constraints', b)
        tools['get_business_constraints'] = constraints
    # 组装给前端看的分析话术（前端有专门的「经营数据概览」卡片，靠 sales 字段触发）。
    metrics = summary['result'].get('metrics', [])
    lines = []
    for m in metrics:
        chg = ''
        if m.get('change_ratio') is not None:
            arrow = '下降' if m['change_ratio'] < 0 else '上升'
            chg = f"，本期{arrow} {abs(m['change_ratio'])*100:.0f}%"
        lines.append(f"· {m['name']}：上期 {m.get('previous_qty') or '未知'} 杯 → 本期 {m.get('current_qty') or '未知'} 杯{chg}")
    body = '\n'.join(lines) if lines else '暂未取到销量数据。'
    reply = f"最近经营数据：\n{body}"
    return {'tool_results': {**state.get('tool_results', {}), **tools},
            'reply': reply, 'stage': 'completed', 'pending_fields': [],
            'suggestions': ['帮我测算第二杯半价是否划算', '看看哪款饮品卖得不好', '帮我写一条活动文案']}


# 经营分析（检查优惠收益）ABCD 选项：先问用户想看哪块，再给结果。
_ANALYSIS_OPTIONS = [
    ('A', '哪款利润最薄', 'thin'),
    ('B', '某款做第二杯半价会不会亏', 'half_price'),
    ('C', '挑一款适合做活动', 'campaign_pick'),
    ('D', '全部商品的毛利速览', 'overview'),
]


def _analysis_option_letters() -> str:
    return 'ABCD'


def _parse_analysis_choice(text: str) -> str | None:
    """解析用户在「检查优惠收益」选项轮的回答，返回选项 key 或 None。

    只识别「明确的选择意图」——纯字母 A/B/C/D、或明确的选项短语（「哪款利润最薄」
    「第二杯半价」等）。泛化请求（「检查优惠收益」「看看数据」）不在此列，避免误判。
    """
    t = (text or '').strip()
    if not t:
        return None
    m = re.match(r'^([A-Da-d])[.．、:\s]', t)
    if m:
        return m.group(1).upper()
    # 纯字母（B / b），也当作选择。
    if re.fullmatch(r'[A-Da-d]', t):
        return t.upper()
    # 明确的短语（整句问法），才归到具体选项；不用宽泛单字词，防止「检查优惠」被误判。
    if re.search(r'(哪款|哪个).*(利润最薄|利润薄|最薄|毛利最低)', t):
        return 'A'
    if re.search(r'(第二杯半价|半价|打.{0,2}折).*(会不会亏|亏不亏|亏本|划算|能不能)', t) or re.search(r'(会不会亏|亏不亏).*(半价|折扣)', t):
        return 'B'
    if re.search(r'(挑|选|推荐).*(适合做活动|做活动|上活动|搞活动)', t):
        return 'C'
    if re.search(r'(全部|整体|所有).*(毛利|利润|速览|看一遍|过一遍)', t):
        return 'D'
    return None


def _sales_analyst_from_board(state: dict, facts: list[dict]) -> dict:
    """用经营看板真实商品事实做分析，带「思考过程」地给结论。

    流程（多轮）：
    1. 用户只是泛泛说「检查优惠收益 / 看看经营数据」，没点名看什么 → 先给 ABCD 选项问想看哪块；
    2. 用户选了 A/B/C/D → 给对应结果；
    3. 用户直接点名（如「哪款利润最薄」「XX 第二杯半价」）→ 直接给答案，但先说结论再说为什么。

    facts: 看板商品事实（已过滤掉缺成本/售价的）。
    """
    text = state.get('text', '') or ''
    facts = [f for f in facts if (f['current_price_minor'] is not None and f['unit_cost_minor'] is not None)]
    if not facts:
        return {'reply': '经营看板暂无可用于测算的商品成本数据。', 'stage': 'completed',
                'pending_fields': [], 'suggestions': ['帮我看看经营看板', '写一条活动文案']}

    # 多轮：上一轮问了 ABCD、这轮用户在回选择。
    pending = state.get('pending_analysis')
    if pending is not None:
        choice = _parse_analysis_choice(text)
        if choice is None:
            # 用户没按选项回，重新问一遍。
            return _ask_analysis_choice(state)
        state.pop('pending_analysis', None)
        return _answer_analysis_choice(state, facts, choice)

    # 首次进入：先判断是「泛化请求」还是「明确点名」。
    choice = _parse_analysis_choice(text)
    if choice is not None:
        # 用户上来就带选项关键词（如「哪款利润最薄」）→ 直接答，不再问。
        return _answer_analysis_choice(state, facts, choice)

    # 明确点名了某款商品 → 直接给该商品的聚焦分析（带思考）。
    target = business.find_analytics_product(text) if text else None
    if target:
        return _answer_product_focus(state, facts, target)

    # 泛化请求（检查优惠收益 / 看看数据 / 帮我分析）：先问想看哪块。
    return _ask_analysis_choice(state)


def _ask_analysis_choice(state: dict) -> dict:
    """经营分析多轮第 1 步：问用户想看哪块，给 ABCD 选项。"""
    state['pending_analysis'] = True
    suggestions = [f"{k}. {label}" for k, label, _ in _ANALYSIS_OPTIONS]
    reply = ("好嘞，我来看经营看板。你想先看哪一块？点选一个，"
             "也可以直接问我（比如「抹茶奶酪拿铁第二杯半价会不会亏」）：")
    return {'reply': reply, 'stage': 'collecting', 'pending_fields': [],
            'options': [], 'suggestions': suggestions}


def _answer_analysis_choice(state: dict, facts: list[dict], choice: str) -> dict:
    """按用户选的 A/B/C/D 给对应结果（带思考过程）。"""
    target = business.find_analytics_product(state.get('text', ''))
    if choice == 'A':
        return _answer_thinnest(state, facts)
    if choice == 'B':
        return _answer_half_price(state, facts, target)
    if choice == 'C':
        return _answer_campaign_pick(state, facts)
    if choice == 'D':
        return _answer_overview(state, facts)
    return _answer_overview(state, facts)


def _answer_thinnest(state: dict, facts: list[dict]) -> dict:
    """A：哪款利润最薄 —— 先说结论 + 为什么 + 数据佐证。"""
    ranked = sorted(facts, key=lambda f: (f['current_price_minor'] - f['unit_cost_minor']) / f['current_price_minor'])
    thin = ranked[0]
    price, cost = thin['current_price_minor'], thin['unit_cost_minor']
    margin, rate = price - cost, (price - cost) / price * 100
    lines = [
        f"利润最薄的是「{thin['name']}」。",
        f"为什么：它售价 ¥{price/100:.2f}，但单杯成本高达 ¥{cost/100:.2f}，"
        f"每杯只剩 ¥{margin/100:.2f} 毛利，毛利率只有 {rate:.0f}%——卖得越多压得越累。",
    ]
    # 顺带给一句行动建议。
    if rate < 30:
        lines.append(f"建议：这款不适合做打折活动，更适合搭配高毛利款一起卖，或想办法把成本降下来。")
    else:
        lines.append(f"这款还有优化空间，可以看看成本里哪部分能压。")
    # 对比一句：谁最肥。
    fattest = ranked[-1]
    if fattest['name'] != thin['name']:
        f_rate = (fattest['current_price_minor'] - fattest['unit_cost_minor']) / fattest['current_price_minor'] * 100
        lines.append(f"作为对比，利润最厚的是「{fattest['name']}」，毛利率 {f_rate:.0f}%。")
    tools = {'board_facts': facts, 'board_target': thin}
    return {'tool_results': {**state.get('tool_results', {}), **tools},
            'reply': '\n'.join(lines), 'stage': 'completed', 'pending_fields': [],
            'suggestions': ['帮我测算抹茶奶酪拿铁第二杯半价', '挑一款适合做活动', '看全部毛利速览']}


def _answer_half_price(state: dict, facts: list[dict], target: dict | None) -> dict:
    """B：某款做第二杯半价会不会亏 —— 聚焦某款（有则用它，无则选利润最薄的示范）。"""
    if target is None:
        # 用户没点名，用利润最薄的示范，并提示可换。
        ranked = sorted(facts, key=lambda f: (f['current_price_minor'] - f['unit_cost_minor']) / f['current_price_minor'])
        target = ranked[0]
        note_prefix = f"你没指定是哪款，我先拿利润最薄的「{target['name']}」示范（想换的话直接说品名）：\n"
    else:
        note_prefix = ''
    price, cost = target['current_price_minor'], target['unit_cost_minor']
    margin = price - cost
    two_cup_cost = cost * 2
    half_revenue = price + price * 0.5
    lines = [note_prefix + f"「{target['name']}」售价 ¥{price/100:.2f}，单杯成本 ¥{cost/100:.2f}。"]
    if half_revenue >= two_cup_cost:
        lines.append(f"第二杯半价：两杯收 ¥{half_revenue/100:.2f}，成本 ¥{two_cup_cost/100:.2f}，"
                     f"还能赚 ¥{(half_revenue - two_cup_cost)/100:.2f}，不亏本。")
    else:
        lines.append(f"第二杯半价：两杯收 ¥{half_revenue/100:.2f}，成本 ¥{two_cup_cost/100:.2f}，"
                     f"倒贴 ¥{(two_cup_cost - half_revenue)/100:.2f}——会亏，别这么做。")
        lines.append(f"建议：这款不适合半价，两杯最低要收到 ¥{two_cup_cost/100:.2f} 才刚好保本，"
                     f"（相当于第二杯最低 {((two_cup_cost - price) / price * 10):.1f} 折），或换成高毛利款做活动。")
    tools = {'board_facts': facts, 'board_target': target}
    return {'tool_results': {**state.get('tool_results', {}), **tools},
            'reply': '\n'.join(lines), 'stage': 'completed', 'pending_fields': [],
            'suggestions': ['哪款利润最薄', '挑一款适合做活动', '看全部毛利速览']}


def _answer_campaign_pick(state: dict, facts: list[dict]) -> dict:
    """C：挑一款适合做活动 —— 综合毛利 + 销量给建议。"""
    ranked = sorted(facts, key=lambda f: (f['current_price_minor'] - f['unit_cost_minor']) / f['current_price_minor'],
                    reverse=True)
    best = ranked[0]
    price, cost = best['current_price_minor'], best['unit_cost_minor']
    margin, rate = price - cost, (price - cost) / price * 100
    lines = [
        f"适合做活动的是「{best['name']}」。",
        f"理由：它毛利率 {rate:.0f}%（每杯赚 ¥{margin/100:.2f}），有足够的让利空间，"
        f"打第二杯半价也不会亏，还能靠活动把量带起来。",
    ]
    # 如果销量已经很高，提示活动目的不同。
    cups = best.get('total_cups', 0)
    if cups and cups >= 400:
        lines.append(f"它现在已经卖了 {cups} 杯，属于畅销款；做活动主要是「回馈老客 + 拉新」，不是清库存。")
    lines.append(f"要不要我直接帮你按这款出个活动方案？")
    tools = {'board_facts': facts, 'board_target': best}
    return {'tool_results': {**state.get('tool_results', {}), **tools},
            'reply': '\n'.join(lines), 'stage': 'completed', 'pending_fields': [],
            'suggestions': ['帮我按这款出活动方案', '哪款利润最薄', '看全部毛利速览']}


def _answer_overview(state: dict, facts: list[dict]) -> dict:
    """D：全部商品的毛利速览 —— 按毛利率排序，一句话点出关键。"""
    ranked = sorted(facts, key=lambda f: (f['current_price_minor'] - f['unit_cost_minor']) / f['current_price_minor'],
                    reverse=True)
    thin = ranked[-1]
    lines = ['按「毛利率」从高到低，速览如下：']
    for f in ranked:
        price, cost = f['current_price_minor'], f['unit_cost_minor']
        margin, rate = price - cost, (price - cost) / price * 100
        cups = f.get('total_cups', 0)
        lines.append(f"· {f['name']}：毛利 ¥{margin/100:.2f}（{rate:.0f}%），累计 {cups} 杯")
    t_rate = (thin['current_price_minor'] - thin['unit_cost_minor']) / thin['current_price_minor'] * 100
    lines.append(f"\n一句话提醒：「{thin['name']}」毛利率只有 {t_rate:.0f}%，做活动前要格外注意别亏。")
    tools = {'board_facts': facts}
    return {'tool_results': {**state.get('tool_results', {}), **tools},
            'reply': '\n'.join(lines), 'stage': 'completed', 'pending_fields': [],
            'suggestions': ['哪款利润最薄', '帮我测算某款第二杯半价', '挑一款适合做活动']}


def _answer_product_focus(state: dict, facts: list[dict], target: dict) -> dict:
    """用户直接点名某款商品 → 给该商品的聚焦分析（带思考：成本结构 + 优惠边界）。"""
    price, cost = target['current_price_minor'], target['unit_cost_minor']
    margin, rate = price - cost, (price - cost) / price * 100
    cups = target.get('total_cups', 0)
    two_cup_cost = cost * 2
    half_revenue = price + price * 0.5
    lines = [
        f"「{target['name']}」售价 ¥{price/100:.2f}，单杯成本 ¥{cost/100:.2f}，"
        f"每杯毛利 ¥{margin/100:.2f}（毛利率 {rate:.0f}%）。",
    ]
    if cups:
        lines.append(f"累计已卖 {cups} 杯。")
    if half_revenue >= two_cup_cost:
        lines.append(f"做第二杯半价不亏本（两杯还能赚 ¥{(half_revenue - two_cup_cost)/100:.2f}）。")
    else:
        lines.append(f"第二杯半价会亏（两杯倒贴 ¥{(two_cup_cost - half_revenue)/100:.2f}），"
                     f"建议提高折扣门槛或换主打款。")
    tools = {'board_facts': facts, 'board_target': target}
    return {'tool_results': {**state.get('tool_results', {}), **tools},
            'reply': '\n'.join(lines), 'stage': 'completed', 'pending_fields': [],
            'suggestions': ['哪款利润最薄', '挑一款适合做活动', '看全部毛利速览']}


# ---------------------------------------------------------------------------
# 专家 Agent 2：活动方案 Agent（多轮策划：问主打产品 → 问折扣 → 出完整方案）
# ---------------------------------------------------------------------------

def _detect_theme(text: str) -> str:
    """从用户文本识别活动主题（圣诞/万圣/新年等），识别不到返回空串。"""
    for t in ('圣诞', '万圣', '新年', '元旦', '情人节', '中秋', '国庆', '七夕', '夏日', '冬季', '秋季', '春季'):
        if t in text:
            return t
    return ''


def _campaign_products(theme: str) -> list[str]:
    """返回当前主题的主打产品参考选项（无主题用通用选项）。"""
    return _CAMPAIGN_THEME_PRODUCTS.get(theme) or _CAMPAIGN_GENERIC_PRODUCTS


def _campaign_plays(theme: str) -> list[tuple[str, str]]:
    """返回当前主题的玩法库（目前只有圣诞玩法库，其它主题复用同一套玩法框架）。"""
    return _CHRISTMAS_PLAYS


def _ask_campaign_product(theme: str) -> dict:
    """问主打产品：给出主题化的 ABCD 参考选项，也可自定义输入。"""
    products = _campaign_products(theme)
    letters = 'ABCDEFGH'
    suggestions = [f"{letters[i]}. {p}" for i, p in enumerate(products)]
    theme_hint = f"这次是「{theme}」主题，" if theme else ''
    reply = (f"好嘞，先定主打产品。{theme_hint}你打算主推哪一款？点选一个，"
             f"也可以直接告诉我想主推的饮品或套餐：")
    return {'reply': reply, 'stage': 'collecting', 'pending_fields': [],
            'options': [], 'suggestions': suggestions}


def _parse_campaign_product(text: str, theme: str) -> dict | None:
    """从用户这句回答解析主打产品，返回 {name, source} 或 None（还没识别到）。"""
    t = (text or '').strip()
    if not t:
        return None
    products = _campaign_products(theme)
    # 命中字母选项：A. / B. / 或直接 "A"。
    m = re.match(r'^([A-Ha-h])[.．、:\s]*\s*(.*)$', t)
    if m:
        idx = ord(m.group(1).upper()) - ord('A')
        rest = m.group(2).strip()
        if idx < len(products) and (not rest or rest == products[idx]):
            return {'name': products[idx], 'source': 'suggestion'}
        if rest:
            return {'name': rest, 'source': 'custom'}
        return None
    # 直接匹配选项名。
    for p in products:
        if p in t:
            return {'name': p, 'source': 'suggestion'}
    # 自定义：用户直接说了产品名。
    return {'name': t, 'source': 'custom'}


def _ask_campaign_offer(product: dict) -> dict:
    """问第二杯打几折：给出折扣候选，也可自定义。"""
    name = product.get('name', '')
    letters = 'ABCD'
    suggestions = [f"{letters[i]}. {label}" for i, (label, _) in enumerate(_CAMPAIGN_OFFERS)]
    reply = f"主打「{name}」定了。那第二杯打几折？点选一个，或直接说折扣："
    return {'reply': reply, 'stage': 'collecting', 'pending_fields': [],
            'options': [], 'suggestions': suggestions}


def _parse_campaign_offer(text: str) -> dict | None:
    """从用户这句回答解析折扣，返回 {label, type, pay_bps} 或 None。"""
    t = (text or '').strip()
    if not t:
        return None
    m = re.match(r'^([A-Da-d])[.．、:\s]*\s*(.*)$', t)
    if m:
        idx = ord(m.group(1).upper()) - ord('A')
        if idx < len(_CAMPAIGN_OFFERS):
            label, bps = _CAMPAIGN_OFFERS[idx]
            return {'label': label, 'type': 'second_cup_discount' if bps < 10000 else 'none', 'pay_bps': bps}
    for label, bps in _CAMPAIGN_OFFERS:
        if label in t:
            return {'label': label, 'type': 'second_cup_discount' if bps < 10000 else 'none', 'pay_bps': bps}
    m2 = re.search(r'第二杯\s*([一二三四五六七八九]|\d(?:\.\d)?)\s*折', t)
    if m2:
        raw = m2.group(1)
        digits = '一二三四五六七八九'
        disc = digits.index(raw) + 1 if raw in digits else float(raw)
        return {'label': f"第二杯{raw}折", 'type': 'second_cup_discount', 'pay_bps': int(disc * 1000)}
    if '半价' in t or '五折' in t:
        return {'label': '第二杯半价', 'type': 'second_cup_discount', 'pay_bps': 5000}
    if '不打折' in t or '原价' in t:
        return {'label': '不打折（原价）', 'type': 'none', 'pay_bps': 10000}
    return None


def _format_rule_bullets(rule: str) -> str:
    """把一段玩法规则按句号/分号拆成「· 」分行列表（排版用，一行一条规则）。"""
    parts = re.split(r'(?<=[。；])', rule)
    bullets = []
    for p in parts:
        p = p.strip().rstrip('。；')
        if p:
            bullets.append(f"· {p}")
    return '\n'.join(bullets)


def _build_play_rules(name: str, theme: str, offer: dict) -> str:
    """从玩法库拼出默认玩法的规则（代码兜底，排版：分行 + · 列表）。"""
    plays = dict(_campaign_plays(theme))
    theme_label = f"「{theme}」" if theme else '节日限定'
    lines = [f"活动主题：{theme_label} · 主打 {name}",
             f"折扣：{offer.get('label', '')}"]
    for play_name in _CAMPAIGN_DEFAULT_PLAYS:
        rule = plays.get(play_name)
        if rule:
            lines.append(f"\n【{play_name}】")
            lines.append(_format_rule_bullets(rule))
    return '\n'.join(lines)


def _generate_campaign_plan(name: str, theme: str, offer: dict, play_rules: str) -> tuple[str, bool]:
    """LLM 策划活动方案（有趣 + 结构化排版）；无 key/失败时用玩法规则兜底。返回 (正文, is_mock)。"""
    from ..config import QWEN_BASE_URL, QWEN_API_KEY, COPY_MODEL, has_api_key
    from openai import OpenAI
    theme_label = f"「{theme}」" if theme else '节日限定'
    offer_label = offer.get('label', '')
    if not has_api_key():
        return play_rules, True
    prompt = (
        f"你是资深茶饮/餐饮活动策划师，请为商家策划一场有趣、有记忆点的活动方案。\n\n"
        f"活动主题：{theme_label}\n主打产品：{name}\n折扣：{offer_label}\n\n"
        f"参考玩法素材（可选用、改造、组合，让方案更有趣）：\n{play_rules}\n\n"
        f"要求：\n"
        f"1. 从素材里挑 2~3 个玩法，可改造细节让它更贴合主题和校园场景，更有趣、更想参与；\n"
        f"2. 每个玩法写清规则，用「· 」开头分行，一条规则一行，排版清晰；\n"
        f"3. 结构：活动主题 → 主打+折扣 → 玩法一 → 玩法二 → 可选亮点/执行提示；\n"
        f"4. 只输出策划方案本身（给商家看的设计），不要写面向顾客的种草文案、广告语或店员话术。\n\n"
        f"直接输出方案正文。\n"
    )
    try:
        client = OpenAI(api_key=QWEN_API_KEY, base_url=QWEN_BASE_URL, timeout=120, max_retries=2)
        resp = client.chat.completions.create(
            model=COPY_MODEL,
            messages=[{"role": "system", "content": "你是资深活动策划师。只依据给定资料策划，不虚构价格或优惠。"},
                      {"role": "user", "content": prompt}],
            temperature=0.8,
        )
        text = (resp.choices[0].message.content or '').strip()
        return (text if text else play_rules), False
    except Exception:
        return play_rules, True


def _campaign_poster(state: dict, campaign: dict) -> dict:
    """生成活动宣传海报（延迟触发：用户策划好方案后主动要求才调用）。

    版式参考「品牌新品活动海报」：产品居中真实摄影 + 左右引线卖点标注 +
    上方大标题 + 底部活动信息（优惠大字 + 上新日期）。主题（圣诞等）只做氛围适配。
    """
    from ..providers import image
    from datetime import datetime
    name = (campaign.get('product') or {}).get('name', '')
    theme = campaign.get('theme') or ''
    offer = campaign.get('offer') or {}
    offer_label = offer.get('label', '') or '买一送一'
    points_list = [p for p in _default_points(name).split('；') if p][:4]
    today = datetime.now()
    date_label = f"{today.month}.{today.day} 上新"
    theme_scene = (f"点缀少量{theme}元素（暖色灯串、松枝等，克制不喧宾夺主）" if theme
                   else "产品旁边点缀少量与口味相关的原料（真实摄影小道具）")
    parsed = {
        'subject': f"主体：{name}，真实摄影质感（杯身材质、颜色、光影自然），置于画面正中占高度 40%~50%，产品是画面唯一主角",
        'scene': f"场景：干净柔和的浅暖色背景（米白/奶油色），{theme_scene}，背景可飘少量产品本色的柔和色块光晕",
        'composition': ("构图：产品居中；产品左右两侧各 1~2 处「引线卖点标注」——一条细线从产品的对应部位水平引出，"
                        "末端接一组小字卖点（主词加一行更小的注释词），引线优雅弯折不交叉；"
                        "上方为标题区，底部为活动信息区"),
        'style': ("风格：品牌新品海报的精致排版感——标题为加粗衬线/黑体大字，卖点小字细腻疏朗，"
                  "整体高级、干净、商业海报质感，不是手绘风"),
        'lighting': "光影：柔和棚拍光，产品有自然的杯身反光与地面阴影",
        'color': f"色彩：以{name}本色的同色系暖色为主调（如可可棕/抹茶绿/莓果红），背景浅暖，文字用深棕或同色系深色",
        'text_zone': (f"文案位：上方居中大标题「新品上架」（可配一行小字品牌感副题）；"
                      f"两侧引线卖点：{'、'.join(points_list)}；"
                      f"底部居中：一行小字「{date_label}」+ 一行特大号活动字「{offer_label}」，"
                      f"活动字是全画面最大最醒目的文字"),
    }
    product_context = {'product_name': name, 'brand': '', 'category': '', 'text': '；'.join(points_list)}
    prompt = image.build_prompt(parsed, name, '；'.join(points_list), '', product_context)
    result = image.generate_image(prompt)
    poster = {'id': uuid4().hex, 'kind': 'poster',
              'title': f"{name} {offer_label}{('·' + theme + '主题') if theme else ''}活动海报",
              'image': result, 'prompt': prompt, 'points': '；'.join(points_list),
              'version': len(state.get('artifacts', [])) + 1,
              'mock': result.get('mock', False), 'stale': False,
              'product_context': product_context}
    note = '' if not result.get('error') else f"（出图服务提示：{result['error']}）"
    return {'artifacts': [*state.get('artifacts', []), poster],
            'stage': 'completed', 'pending_fields': [], 'options': [],
            'campaign_plan': None,  # 用完即清，避免之后的海报请求被活动上下文劫持
            'reply': f"活动海报做好了（{date_label} · {offer_label}），往下看。{note}",
            'suggestions': ['换个卖点重新出图', '重新生成海报']}


def _campaign_finalize(state: dict, pending: dict) -> dict:
    """出活动策划方案（只出方案：有趣 + 排版；不写文案、不自动生成海报）。"""
    product = pending['product']
    offer = pending['offer']
    theme = pending.get('theme') or ''
    name = product.get('name', '')

    # 1. 玩法规则（代码兜底，保证规则与折扣一致 + 排版）。
    play_rules = _build_play_rules(name, theme, offer)
    # 2. LLM 策划有趣的方案（无 key/失败时用兜底规则）。
    body, is_mock = _generate_campaign_plan(name, theme, offer, play_rules)
    # 3. 存下策划上下文，供用户后续「生成海报」时复用（海报延迟到用户主动要求）。
    state['campaign_plan'] = {'product': product, 'theme': theme, 'offer': offer}
    # 4. 组装方案 artifact。
    artifact = {'id': uuid4().hex, 'kind': 'content',
                'title': f"{theme or '节日'}活动方案：{name} · {offer.get('label', '')}",
                'body': body, 'summary': '', 'hashtags': [],
                'platform': 'xiaohongshu',
                'strategy_id': None, 'strategy_version': None,
                'version': len(state.get('artifacts', [])) + 1,
                'creative_body': body, 'revision_scope': 'all', 'parent_artifact_id': None,
                'knowledge_version': '', 'source_refs': [],
                'retrieval': {'marketing_refs': [], 'memory_refs': []},
                'mock': is_mock, 'data_kind': 'synthetic', 'stale': False,
                'validation': {'terms_match': True, 'semantic_review': 'not_automatically_verified'},
                'style': '有趣、有记忆点、结构化排版'}
    merged_artifacts = [*state.get('artifacts', []), artifact]
    reply = (f"活动方案策划好啦。\n"
             f"主题：{theme or '节日限定'} · 主打 {name} · {offer.get('label', '')}\n"
             f"需要海报或宣传物料的话，跟我说一声就出。")
    return {'artifacts': merged_artifacts, 'stage': 'completed', 'pending_fields': [],
            'reply': reply, 'options': [],
            'suggestions': ['生成活动海报', '换个玩法搭配', '调整折扣']}


def _campaign_planner(state: dict) -> dict:
    """活动方案 Agent：多轮策划。问主打产品 → 问折扣 → 出完整活动方案。

    不再静默套用 demo 模拟商品：主打产品来自用户点选或自定义（也可先走 RAG）。
    """
    pending = state.get('pending_campaign')
    text = state.get('text', '') or ''
    if not pending:
        # 首次触发：识别主题，问主打产品。
        theme = _detect_theme(text)
        state['pending_campaign'] = {'theme': theme, 'product': None, 'offer': None}
        return _ask_campaign_product(theme)
    # 阶段 1：等主打产品。
    if pending.get('product') is None:
        product = _parse_campaign_product(text, pending.get('theme'))
        if product is None:
            return _ask_campaign_product(pending.get('theme'))
        pending['product'] = product
        return _ask_campaign_offer(product)
    # 阶段 2：等折扣。
    if pending.get('offer') is None:
        offer = _parse_campaign_offer(text)
        if offer is None:
            return _ask_campaign_offer(pending['product'])
        pending['offer'] = offer
        state.pop('pending_campaign', None)
        return _campaign_finalize(state, pending)
    # 兜底：理论上不会到这里。
    state.pop('pending_campaign', None)
    return _campaign_finalize(state, pending)


def _campaign_planner_chosen(state: dict) -> dict:
    """用户已选定优惠方案：活动方案 Agent 出最终方案，并转交文案 Agent 写出来。"""
    b = state['brief']
    # 最终方案测算也只看单位收益，避免 ROI 情景字段再触发追问。
    b['roi_mode'] = 'unit_only'
    b['assess_minimum'] = True
    evaluation = business.call_tool('evaluate_promotion', b)
    if evaluation.get('status') != 'ok' or evaluation['missing_fields']:
        return _campaign_planner(state)
    product_name = business.catalog(b)[b['sku_id']]['name'] if b.get('sku_id') in business.catalog(b) else '饮品'
    offer = b.get('offer') or {}
    offer_label = '原价推广' if offer.get('type') == 'none' else f"第二杯{offer.get('pay_bps', 5000)/1000:g}折"
    avg = evaluation['result'].get('average_contribution_minor')
    tool_results = {**state.get('tool_results', {}), 'evaluate_promotion': evaluation}
    # 方案已定，直接交文案 Agent 产出文案。
    state_for_copy = {**state, 'brief': b, 'tool_results': tool_results}
    copied = _copywriter(state_for_copy)
    # 方案确定后，直接衔接海报生成：文案 + 海报一起出，不用再单独发消息。
    poster_result = {}
    try:
        poster_result = _poster_designer(state_for_copy)
    except Exception:
        poster_result = {}  # 海报失败不阻塞文案交付，用户可稍后单独重试。
    merged_artifacts = [*copied.get('artifacts', []), *poster_result.get('artifacts', [])]
    reply = (f"方案确定：{product_name} · {offer_label}。\n"
             f"平均每杯贡献收益 {('¥' + format(avg/100, '.2f')) if avg is not None else '暂未测算'}。\n"
             f"文案和海报都已经做好了，往下看。")
    return {**copied, **poster_result, 'artifacts': merged_artifacts,
            'brief': b, 'tool_results': tool_results, 'reply': reply,
            'stage': 'completed', 'pending_fields': [], 'options': [], 'suggestions': ['换个海报风格', '语气再简短一点']}


# ---------------------------------------------------------------------------
# 专家 Agent 3：文案生成 Agent（复用 providers/copywriting 或 campaign）
# ---------------------------------------------------------------------------

def _copywriter(state: dict) -> dict:
    """文案生成 Agent：把产品/方案写成多平台文案。

    复用旧版 pipeline 的 RAG 增强能力：
    1. rag.resolve_product_context —— 解析唯一产品事实，注入品牌/类别/卖点，避免凭空编造；
    2. rag.search_for_platforms —— 按平台分别检索爆款营销案例作为风格参考（小红书/抖音/公众号各取各的）；
    3. copywriting.generate_copy —— 三平台并行生成，带上 references + product_context。
    """
    b = state['brief']
    from ..providers import copywriting
    from .. import rag
    user_text = state.get('text', '') or ''
    # 原任务里的硬约束（字数/句数/只介绍口感等）必须传给文案模型；
    # 仅传商品/卖点会让模型按平台长文模板自由发挥。
    user_messages = [
        item.get('content', '') for item in (state.get('messages') or [])
        if item.get('role') == 'user' and (item.get('content') or '').strip()
    ]
    task_prompt = user_messages[0] if user_messages else user_text
    if user_text and user_text not in task_prompt:
        task_prompt = (task_prompt + "\n" + user_text).strip()
    task_prompt = task_prompt[:2500]
    platform_label = {'xiaohongshu': '小红书', 'douyin': '抖音'}.get(b.get('platform'))
    no_promotion = bool(re.search(
        r'不.*(?:促销|折扣|优惠)|只介绍商品和口感|不提.*(?:折扣|销量)|不要出现促销',
        task_prompt,
    ))

    # —— 风格判定（本轮这句里是否有显式风格词/字段）——
    style = state.get('copy_style') or b.get('copy_style') or None
    if style not in ('natural', 'lively'):
        style = None
    if re.search(r'B|[活泼俏皮可爱]', user_text):
        style = 'lively'
    elif re.search(r'A|自然|平实', user_text):
        style = 'natural'

    # —— 上轮问过风格/卖点，这轮用户来回答：用暂存产品累积生成 ——
    pending = state.get('pending_copy')
    if pending:
        product = pending.get('product') or _resolve_product(state)
    else:
        product = _resolve_product(state)
    if product is None:
        return {'reply': '先告诉我想写哪款饮品的文案，我再帮你写。', 'stage': 'collecting',
                'pending_fields': ['sku_id'], 'options': [], 'suggestions': []}

    # 首次要文案且没提风格：把产品暂存，先问风格 + 卖点（同一条消息里两样都问）。
    if pending is None and style is None:
        state['pending_copy'] = {'product': product, 'style': None, 'points': None}
        return _ask_style_and_points(product)

    # 已有暂存：累积用户这一轮的选择。
    pending = pending or {'product': product, 'style': None, 'points': None}
    pending['product'] = product
    # 1) 识别风格：还没定风格时，从这句里识别 A/B 或风格词。
    if pending.get('style') is None and style is not None:
        pending['style'] = style
    # 2) 识别卖点：用户点选了某个卖点按钮（文字以「卖点」或直接是 4 字词），或自己输入了卖点。
    chosen_points = _parse_chosen_points(user_text, _default_point_options(product['name']))
    if chosen_points:
        pending['points'] = chosen_points

    # 风格或卖点还没齐 → 继续问（不生成）。
    if pending.get('style') is None or pending.get('points') is None:
        state['pending_copy'] = pending
        return _ask_style_and_points(product, pending.get('style'))

    # 齐了：清除暂存，用累积的结果生成。
    state.pop('pending_copy', None)
    style = pending['style']
    name = product['name']
    points = pending['points']
    # 用户点「就用默认卖点写」→ 回退到按产品名自动生成的默认卖点。
    if points == ['__default__']:
        points = _default_points(name)
    elif isinstance(points, list):
        points = '；'.join(points)
    price = product['price']
    # RAG 产品上下文：解析唯一产品，注入已确认的品牌/类别/卖点（防止幻觉）。
    # 若商品本身来自 RAG（source=='rag'），直接用它带回的真实信息作为上下文，不再二次检索。
    product_context = None
    if product['source'] == 'rag':
        product_context = {'product_name': name, 'brand': product['brand'],
                           'category': product['category'], 'text': points}
    else:
        product_context = rag.resolve_product_context(name)
    # RAG 爆款案例：按平台分别检索，作为写作风格/结构参考。
    references = {}
    try:
        query = f"产品：{name}；卖点：{points}；价格：{price}；任务：新品营销文案"
        references = rag.search_for_platforms(query, copywriting.PLATFORMS.keys(), top_k=3)
    except Exception:
        references = {}
    copies = copywriting.generate_copy(
        name, points, price, references,
        product_context=product_context,
        style=style,
        platform=platform_label,
        task_prompt=task_prompt,
        no_promotion=no_promotion,
    )
    is_mock = getattr(copywriting, 'USE_MOCK', True) or not copywriting.has_api_key()
    # 收集 RAG 命中的 source_refs（文档 id），写进 artifact 供前端「查看依据」展示。
    source_refs = []
    for refs in references.values():
        for r in refs:
            if r.get('document_id') and r['document_id'] not in source_refs:
                source_refs.append(r['document_id'])
    retrieval = {
        'marketing_refs': [r.get('document_id') for refs in references.values() for r in refs],
        'memory_refs': [],
    }
    # 组装成前端能渲染的 artifact。copies 每个平台返回 1 条精炼文案（str）。
    lines = []
    for platform, text in copies.items():
        lines.append(f"【{platform}】\n{text}")
    body = '\n\n'.join(lines)
    artifact = {'id': uuid4().hex, 'kind': 'content', 'title': f"{name} 营销文案",
                'body': body, 'summary': '', 'hashtags': [],
                'platform': b.get('platform') or 'xiaohongshu',
                'strategy_id': None, 'strategy_version': None,
                'version': len(state.get('artifacts', [])) + 1,
                'creative_body': body, 'revision_scope': 'all', 'parent_artifact_id': None,
                'knowledge_version': '', 'source_refs': source_refs, 'retrieval': retrieval,
                'mock': is_mock,
                'data_kind': 'synthetic', 'stale': False,
                'validation': {'terms_match': True, 'semantic_review': 'not_automatically_verified'},
                'style': b.get('style', '自然、简洁，不夸大功效')}
    return {'artifacts': [*state.get('artifacts', []), artifact],
            'stage': 'completed', 'pending_fields': [],
            'reply': '',
            'suggestions': ['标题活泼一点', '语气简短一点', '顺便帮我做个海报']}


# ---------------------------------------------------------------------------
# 专家 Agent 4：海报生成 Agent（复用 providers/image）
# ---------------------------------------------------------------------------

def _ask_poster_choices(product_name: str | None = None) -> dict:
    """第一次生图前的「一次问清」：模板（单选）+ 卖点（多选）在同一条消息里给出。

    前端把「模板A. …」渲染成单选、「卖点·X」渲染成多选（点亮/取消），
    用户选完点「确定」一起发回来。
    """
    from .style_templates import TEMPLATE_CHOICES
    name = product_name or ''
    suggestions = ['模板%s. %s' % (k, label) for k, _tid, label in TEMPLATE_CHOICES]
    suggestions += ['卖点·' + p for p in _default_point_options(name)]
    suggestions.append('就用这些卖点')
    if name:
        reply = (f"好嘞，给「{name}」做海报。先选一个风格模板，再挑想突出的卖点（卖点可多选），"
                 f"选好点「确定」我就出图：")
    else:
        reply = ("好嘞，做海报。先选一个风格模板，再挑想突出的卖点（卖点可多选），"
                 "选好点「确定」；产品名也可以直接一起告诉我：")
    return {'reply': reply, 'stage': 'collecting', 'pending_fields': ['style_template', 'points'],
            'options': [], 'suggestions': suggestions}


def _ask_poster_points(product_name: str) -> dict:
    """模板已定、只差卖点：给一组「卖点·X」多选选项（前端点亮/取消，点确定一起发）。"""
    opts = _default_point_options(product_name)
    suggestions = ['卖点·' + p for p in opts]
    suggestions.append('就用这些卖点')
    reply = f"模板选好了。给「{product_name}」挑想突出的卖点吧（可多选，点一个亮一个，选好点「确定」；也可直接输入）："
    return {'reply': reply, 'stage': 'collecting', 'pending_fields': ['points'],
            'options': [], 'suggestions': suggestions}


def _parse_template_choice(text: str) -> str | None:
    """从用户回复里解析模板选择。

    支持：'模板A'/'A.'/'B' 前缀、纯字母，或直接提到品牌名（喜茶/星巴克/霸王茶姬等）。
    """
    from .style_templates import TEMPLATE_CHOICES
    t = (text or '').strip()
    if not t:
        return None
    m = re.search(r'模板\s*([ABCabc])', t) or re.match(r'^([ABCabc])[.．、:\s]', t)
    if m:
        letter = m.group(1).upper()
        for k, tid, _label in TEMPLATE_CHOICES:
            if k == letter:
                return tid
        return None
    if re.fullmatch(r'[ABCabc]', t):
        letter = t.upper()
        for k, tid, _label in TEMPLATE_CHOICES:
            if k == letter:
                return tid
    mapping = {'喜茶': 'heytea', '稚趣': 'heytea', '手绘': 'heytea',
               '星巴克': 'starbucks', '咖啡仪式感': 'starbucks', '墨绿轻奢': 'starbucks', '轻奢': 'starbucks',
               '霸王茶姬': 'chagee', '茶姬': 'chagee', '山林茶韵': 'chagee', '东方写意': 'chagee', '写意': 'chagee', '新中式': 'chagee'}
    for kw, tid in mapping.items():
        if kw in t:
            return tid
    return None


def _strip_template_text(text: str, template_id: str) -> str:
    """把「模板B. 星巴克 · 墨绿轻奢，产品是生椰拿铁」清洗成「生椰拿铁」。

    剔除字母前缀（含「模板」引导词）、模板名关键词、「产品是/产品：」引导词，只留商品名。
    """
    t = (text or '').strip()
    # 去掉开头 [模板]A./B./C. 前缀（含其后的选项文案直到逗号/句号）。
    t = re.sub(r'^\s*(模板)?\s*[ABCabc]\s*[.．、:：]?\s*', '', t)
    # 去掉模板名关键词。
    words = ['喜茶 · 稚趣手绘', '喜茶·稚趣手绘', '喜茶', '稚趣手绘', '稚趣',
             '星巴克 · 墨绿轻奢', '星巴克·墨绿轻奢', '星巴克', '咖啡仪式感', '墨绿轻奢', '墨绿',
             '霸王茶姬 · 山林茶韵', '霸王茶姬·山林茶韵', '霸王茶姬', '茶姬', '山林茶韵', '山林',
             '东方写意', '新中式', '写意', '仪式感', '轻奢', '模板', '风格']
    for w in words:
        t = t.replace(w, '')
    # 去掉「产品是/产品：」引导词与「卖点·」引导词。
    t = re.sub(r'产品(是|：|:)?', '', t)
    t = re.sub(r'卖点[·、：:\s]*', '', t)
    # 去掉首尾的标点与空白。
    t = t.strip(' ，,。.、')
    return t


def _poster_revise_from_feedback(state: dict, revision: str, image=None, rag=None) -> dict:
    """对上一张海报的修改反馈：沿用模板 + 卖点 + 产品，把修改意见拼进提示词重新出图。

    用户不按「换个卖点」流程走、直接说「太丑了/杯子不用透明的」时走这里。
    """
    from .style_templates import apply_template
    from ..providers import image as image_mod
    from .. import rag as rag_mod
    image = image or image_mod
    rag = rag or rag_mod
    last = state.get('last_poster') or {}
    name = last.get('name') or (state.get('text') or '').strip()
    template_id = state.get('style_template') or 'heytea'
    points = last.get('points') or _default_points(name)
    product = _resolve_product({**state, 'text': name}) or {}
    price = (product.get('price') or '')
    parsed = apply_template(template_id, name)
    # 修改意见注入：整体风格不变，只落实用户这条修改。
    # 注意 build_prompt 会用产品信息重建 subject，所以修改要求拼进 scene（原样透传）。
    parsed['scene'] = (parsed.get('scene', '') +
                       f"。用户对上一版海报的修改要求：{revision}。"
                       f"请在保持整体构图、风格、配色和文字版式不变的前提下，精确落实这条修改")
    product_context = {'product_name': name, 'brand': product.get('brand', ''),
                       'category': product.get('category', ''), 'text': points}
    prompt = image.build_prompt(parsed, name, points, price, product_context)
    result = image.generate_image(prompt)
    poster = {'id': uuid4().hex, 'kind': 'poster',
              'title': f"{name} 产品海报（按反馈修改）",
              'image': result, 'prompt': prompt, 'points': points,
              'version': len(state.get('artifacts', [])) + 1,
              'mock': result.get('mock', False), 'stale': False,
              'product_context': product_context}
    note = '' if not result.get('error') else f"（出图服务提示：{result['error']}）"
    return {'artifacts': [*state.get('artifacts', []), poster],
            'stage': 'completed', 'pending_fields': [], 'options': [],
            'pending_poster': None,
            'last_poster': {'name': name, 'points': points},
            'reply': f"改好了（{name}），这条修改已经落实，往下看。{note}",
            'suggestions': ['换个卖点重新出图', '重新生成海报']}


# 海报修改反馈的识别词：上一张海报存在时，句子里出现这些词（且没提别的任务域）→ 视为改图意见。
_FEEDBACK_CUES = ('丑', '好看', '难看', '不喜欢', '喜欢', '改一下', '改一改', '修改', '换个', '换一下',
                  '透明', '杯子', '瓶身', '配色', '颜色', '背景', '字体', '花哨', '简约', '质感',
                  '材质', '留白', '小人儿', '太满', '太挤', '太空', '亮一点', '暗一点')
# 提到这些词说明用户在说别的任务域（文案/活动/数据），不是在改海报。
_FEEDBACK_EXCLUDE = ('文案', '策划', '活动', '分析', '利润', '销量', '数据', '收益', '成本', '卖点')


def _looks_like_poster_feedback(text: str, last_poster: dict | None) -> bool:
    """规则判断：这句话是不是对上一张海报的修改反馈（离线也能用，快但保守）。"""
    t = (text or '').strip()
    if not last_poster or not t or len(t) > 60:
        return False
    if any(w in t for w in _FEEDBACK_EXCLUDE):
        return False
    # 「重新生成海报」「再生成一张」是原样重出，不是修改反馈。
    if re.search(r'(重新|再|直接|帮我)?生成|来一张', t) and not any(c in t for c in ('丑', '好看', '改', '换', '透明')):
        return False
    return any(c in t for c in _FEEDBACK_CUES)


# 意图兜底分类用的轻量模型（flash 级，快且便宜）。可用 INTENT_MODEL 环境变量覆盖。
_INTENT_MODEL = os.getenv('INTENT_MODEL') or 'qwen-flash'
_INTENT_LABELS = {'poster_revise', 'poster', 'copywriter', 'analyst', 'planner', 'chat'}


def _llm_intent(text: str, state: dict) -> str | None:
    """轻量模型（flash）意图兜底：规则不确定时判一次，超时/失败返回 None 退回规则结果。

    只在真实模型模式下调用（离线演示不调）。模型只输出一个标签，prompt 极短，单次 ~1s。
    """
    if USE_MOCK:
        return None
    t = (text or '').strip()
    if not t:
        return None
    try:
        from openai import OpenAI
        from ..config import QWEN_BASE_URL, WORD_API_KEY
        client = OpenAI(api_key=WORD_API_KEY, base_url=QWEN_BASE_URL, timeout=12, max_retries=1)
        ctx = []
        last = state.get('last_poster') or {}
        if last:
            ctx.append(f"上一张海报已完成（产品：{last.get('name')}）")
        if state.get('campaign_plan'):
            ctx.append('刚策划完一个活动方案')
        context_line = '；'.join(ctx) if ctx else '无（新会话，尚无已完成产出）'
        prompt = (
            "判断用户这句话在营销助手对话里的意图，只输出一个英文标签，不要任何解释。\n"
            f"对话上下文：{context_line}\n"
            f"用户这句话：「{t}」\n\n"
            "标签定义：\n"
            "- poster_revise：对刚生成的那张海报提修改意见（太丑/换杯子/改颜色/背景/字体/不要太透明等），想在那张海报基础上改\n"
            "- poster：想生成一张新的产品海报\n"
            "- copywriter：想写文案/种草笔记/口播稿\n"
            "- analyst：问销量、利润、成本、收益、哪款划算\n"
            "- planner：想策划活动、定优惠折扣\n"
            "- chat：闲聊、追问细节、问候、其它\n"
            "只输出标签本身。"
        )
        resp = client.chat.completions.create(
            model=_INTENT_MODEL,
            messages=[{'role': 'user', 'content': prompt}],
            temperature=0, max_tokens=8)
        label = (resp.choices[0].message.content or '').strip().lower().strip('`.「」"\' ')
        return label if label in _INTENT_LABELS else None
    except Exception:
        return None


def _poster_designer(state: dict) -> dict:
    """海报生成 Agent：产品海报，复用旧版 pipeline 的生图 + RAG 能力。

    1. rag.resolve_product_context —— 解析唯一产品，注入品牌/类别，避免生图时串产品；
    2. vision.parse_poster —— 有参考海报时反向解析出结构化提示词（复用旧版反向解析）；
    3. image.build_prompt —— 用产品上下文 + 解析结果拼最终提示词（只替换主体，其余复用）；
    4. image.generate_image —— 出图（通义万相）。
    """
    b = state['brief']
    from ..providers import image, vision
    from .. import rag
    # 模板选择轮：用户没带参考图、也没指定模板时，先给 A/B/C 三个品牌模板选项，
    # 选了再出图（未指定产品名时同时追问产品）。pending_poster 机制仿照 pending_copy。
    from .style_templates import TEMPLATE_CHOICES
    # 海报修改反馈轮：用户没按流程走、直接对上一张海报提修改意见（「太丑了/杯子不透明」），
    # 沿用上一张的模板+卖点，把修改意见拼进提示词直接重出，不再问模板/卖点。
    revision = state.pop('_poster_revision', None)
    if revision and state.get('last_poster'):
        return _poster_revise_from_feedback(state, revision, image, rag)
    template_id = state.get('style_template') or b.get('style_template')
    poster_url = state.pop('poster_url_once', None) or b.get('poster_url')
    pending = state.get('pending_poster')
    if pending and pending.get('awaiting') == 'points':
        # 卖点选择轮（首图与「换个卖点」共用）：模板已定，这轮选卖点（卖点·X 多选，或自定义输入）。
        name = pending.get('product_name') or (state.get('last_poster') or {}).get('name')
        template_id = state.get('style_template') or pending.get('template_id')
        opts = _default_point_options(name)
        raw = state.get('text', '') or ''
        chosen = _parse_chosen_points(_strip_template_text(raw, template_id) if template_id else raw, opts)
        if chosen is None:
            # 没识别到卖点：先问 flash 这句是不是对上一张海报的修改意见（用户可能答非所问）。
            revise = _poster_revise_from_feedback(state, raw) if (
                state.get('last_poster') and _llm_intent(raw, state) == 'poster_revise') else None
            if revise:
                return revise
            # 不是改图意见 → 温和重问一次。
            return _ask_poster_points(name or '')
        state.pop('pending_poster', None)
        # 把用户选的卖点写进 state，供下方拼提示词时替换默认卖点。
        if chosen != ['__default__']:
            state['_poster_points'] = '；'.join(chosen)
        # 产品名沿用暂存值，避免再被重新解析。
        state['text'] = name
    elif pending and pending.get('awaiting') == 'choices':
        # 「一次问清」轮：这句里应同时带模板选择 + 卖点选择（前端「确定」把勾选拼成一条发回）。
        text0 = state.get('text', '') or ''
        tmpl = _parse_template_choice(text0) or pending.get('template_id')
        stripped = _strip_template_text(text0, tmpl) if tmpl else text0
        opts = _default_point_options(pending.get('product_name') or '')
        # 只有这句明确在说卖点（含「卖点/就用这些/默认」）才解析，避免产品名被误当卖点。
        chosen = None
        if re.search(r'卖点|就用这些|默认|直接写|开写', text0):
            chosen = _parse_chosen_points(re.sub(r'卖点[·、：:\s]*', ' ', text0), opts)
        if not tmpl:
            # 还没选模板：记住这轮挑好的卖点（若有），补问产品名（若剥离出了）后再问一次。
            if chosen:
                pending['points'] = chosen
            if not pending.get('product_name') and stripped and len(stripped) >= 2 and not chosen:
                pre = _resolve_product({**state, 'text': stripped})
                if pre:
                    pending['product_name'] = pre['name']
            # 既没选模板也没选卖点：问 flash 这句是不是对上一张海报的修改意见（答非所问兜底）。
            if not chosen and state.get('last_poster') and _llm_intent(text0, state) == 'poster_revise':
                return _poster_revise_from_feedback(state, text0)
            state['pending_poster'] = pending
            return _ask_poster_choices(pending.get('product_name'))
        state['style_template'] = tmpl
        template_id = tmpl
        pending['template_id'] = tmpl
        chosen = chosen or pending.get('points')
        if not chosen:
            # 模板已定、卖点还没选 → 只问卖点（多选），下一轮选完直接出图。
            pending['awaiting'] = 'points'
            pending['product_name'] = pending.get('product_name') or stripped or None
            state['pending_poster'] = pending
            state['text'] = pending['product_name'] or ''
            return _ask_poster_points(pending['product_name'] or '这款饮品')
        state.pop('pending_poster', None)
        if chosen != ['__default__']:
            state['_poster_points'] = '；'.join(chosen)
        state['text'] = pending.get('product_name') or stripped
    elif pending and pending.get('awaiting') == 'product':
        # 上一轮已选好模板、只等产品名：这一轮用户说的就是产品名（或复用暂存的产品名）。
        # 拿到产品名后仍要先问卖点（多选），问清了才出图。
        template_id = state.get('style_template') or pending.get('template_id')
        if pending.get('product_name'):
            state['text'] = pending['product_name']
        name_now = (state.get('text', '') or '').strip()
        state['pending_poster'] = {'awaiting': 'points', 'template_id': template_id,
                                   'product_name': name_now or pending.get('product_name')}
        return _ask_poster_points(name_now or '这款饮品')
    elif not template_id and not poster_url:
        # 还没选过模板。刚策划完活动、现在要海报 → 直接按「新品活动海报」参考版式出图，不问模板。
        if state.get('campaign_plan'):
            return _campaign_poster(state, state['campaign_plan'])
        direct = _parse_template_choice(state.get('text', ''))
        if direct:
            template_id = direct
            state['style_template'] = direct
            # 点名模板的整句也要清洗（如「喜茶风格海报，生椰拿铁」→「生椰拿铁」）。
            state['text'] = _strip_template_text(state.get('text', ''), direct)
            pre_product = _resolve_product(state)
            if pre_product is None:
                state['pending_poster'] = {'awaiting': 'product', 'template_id': direct}
                return {'reply': '好嘞，用这个模板做海报。想给哪款产品做？请直接告诉我产品名。',
                        'stage': 'collecting', 'pending_fields': ['sku_id'], 'options': [], 'suggestions': []}
            # 模板已点名：第一次出图前仍要把卖点问清（多选）。
            state['pending_poster'] = {'awaiting': 'points', 'template_id': direct,
                                       'product_name': pre_product['name']}
            return _ask_poster_points(pre_product['name'])
        # 问模板前先解析产品名：若第一句就带了（如「抹茶丝绒拿铁海报」），问模板+卖点时带上。
        pre_product = _resolve_product(state)
        state['pending_poster'] = {'awaiting': 'choices',
                                   'product_name': (pre_product or {}).get('name')}
        return _ask_poster_choices((pre_product or {}).get('name'))
    # 卖点重生成触发：上一张海报已完成（last_poster 存在），用户这轮点了「换个卖点」类建议，
    # 但还没选具体卖点 → 根据产品名给卖点 ABCD 选项，而不是直接出图。
    _last = state.get('last_poster') or {}
    if (_last.get('name') and state.get('style_template')
            and re.search(r'卖点|换一组|换一组卖点|重新.*卖点', state.get('text', ''))):
        state['pending_poster'] = {'awaiting': 'points', 'template_id': state['style_template'],
                                   'product_name': _last['name']}
        return _ask_poster_points(_last['name'])
    product = _resolve_product(state)
    if product is None:
        # 用户刚策划完活动、说「生成海报」但没重复产品名 → 复用策划上下文里的产品+主题。
        if state.get('campaign_plan'):
            return _campaign_poster(state, state['campaign_plan'])
        # 已选模板但还没给产品名 → 记下「等产品」状态，下一轮继续走海报（不再被重新分诊）。
        state['pending_poster'] = {'awaiting': 'product', 'template_id': template_id}
        # 不再静默用 demo 目录第一款：请用户明确说出产品名。
        return {'reply': '好嘞，用这个模板做海报。想给哪款产品做？请直接告诉我产品名。',
                'stage': 'collecting', 'pending_fields': ['sku_id'], 'options': [], 'suggestions': []}
    name = product['name']
    # 用户上一轮选了新卖点重生成 → 用所选卖点；否则用产品自带卖点或默认卖点。
    points = state.pop('_poster_points', None) or product.get('points') or _default_points(name)
    price = product['price']
    # RAG 产品上下文：解析唯一产品，注入品牌/类别，避免生图串产品、防幻觉。
    if product['source'] == 'rag':
        product_context = {'product_name': name, 'brand': product['brand'],
                           'category': product['category'], 'text': points}
    else:
        product_context = rag.resolve_product_context(name)
    # 反向解析：优先套用用户选的风格模板；其次参考图反向解析；最后 mock 兜底。
    # （template_id / poster_url 已在函数开头就绪，poster_url_once 已消费。）
    from .style_templates import apply_template
    if template_id:
        parsed = apply_template(template_id, name)
    elif poster_url:
        parsed = vision.parse_poster(None, poster_url)
    else:
        parsed = vision._mock_parse()
    # 若参考图反向解析失败（返回 mock 结构），至少保留一个可用的结构，不中断生图。
    if not parsed or not isinstance(parsed, dict):
        parsed = vision._mock_parse()
    # 拼最终提示词：只替换主体，其余（场景/构图/风格/光影/色彩）复用解析结果。
    prompt = image.build_prompt(parsed, name, points, price, product_context)
    result = image.generate_image(prompt)
    # 把生图结果放进 artifacts，前端可用 artifact 卡片或后续海报组件展示。
    poster = {'id': uuid4().hex, 'kind': 'poster', 'title': f"{name} 产品海报",
              'image': result, 'prompt': prompt, 'points': points, 'version': len(state.get('artifacts', [])) + 1,
              'mock': result.get('mock', False), 'stale': False,
              'product_context': product_context}
    if result.get('error'):
        return {'artifacts': [*state.get('artifacts', []), poster], 'stage': 'completed',
                'pending_fields': [], 'pending_poster': None,
                'reply': f"海报生成了，但出图服务返回了提示：{result['error']}。海报占位已保留，可配置生图密钥后重试。",
                'suggestions': ['重新生成海报', '帮我写这款的文案']}
    # 记住本次海报的产品名与已用卖点，供「换个卖点再生成」复用（避免下一轮重新解析产品）。
    # 海报已完成：清掉 pending_poster（显式放进返回值，确保合并后不残留「等模板/等产品」状态）。
    return {'artifacts': [*state.get('artifacts', []), poster], 'stage': 'completed',
            'pending_fields': [], 'pending_poster': None,
            'last_poster': {'name': name, 'points': points},
            'reply': '',
            'suggestions': ['换个卖点重新出图', '顺便帮我写文案']}


# ---------------------------------------------------------------------------
# 店长总调度：把分诊结果派给对应专家
# ---------------------------------------------------------------------------

def dispatch(state: dict) -> dict:
    """店长 Agent 的调度入口。返回更新后的 state（契约与旧 runtime 一致）。"""
    # 带参考图的消息 → 一律视为海报任务（用户贴图就是想生海报，不再追问/建档）。
    # 关键：参考图只对「携带它的那条消息」生效。store 会把 state 持久化，
    # 如果不清掉，下一轮"帮我写文案"也会被旧图劫持成海报任务。
    if state.get('poster_url'):
        state['poster_url_once'] = state.pop('poster_url')
        intent = 'poster'
    else:
        intent = state.get('team_intent') or _classify(state.get('text', ''), state.get('brief', {}))
    state['team_intent'] = intent

    if intent == 'analyst':
        return _sales_analyst(state)
    if intent == 'planner_chosen':
        # 用户已选优惠方案：直接出方案 + 文案，不再给候选。
        return _campaign_planner_chosen(state)
    if intent == 'planner':
        return _campaign_planner(state)
    if intent == 'copywriter':
        return _copywriter(state)
    if intent == 'poster':
        return _poster_designer(state)
    if intent == 'full':
        # 一条龙并行化（借鉴 agent-team 分支的调度模式）：
        # 经营分析 与 海报生成 互不依赖 → 线程池并行；方案 → 文案 有依赖 → 串行。
        # 店长的「思考链路」显性化：拆解过程写进回复，看得见但不多花模型调用。
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_analysis = pool.submit(_sales_analyst, state)
            fut_poster = pool.submit(_poster_designer, state)
            analysis_result = fut_analysis.result()
            poster_result = fut_poster.result()
        state.update(analysis_result)
        state.update(_campaign_planner(state))
        state.update(_copywriter(state))
        state.update(poster_result)
        state['reply'] = '方案、文案和海报都做好了，往下看。'
        return state
    # chat：先试「追问」——用户没命中任务关键词时，基于上一轮结果用 LLM 回答（店长不失忆）。
    from ..providers import keeper_memory
    follow = keeper_memory.answer_followup(state.get('text', ''))
    if follow.get('reply'):
        return {'stage': 'collecting', 'pending_fields': [],
                'reply': follow['reply'], 'is_followup': True,
                'suggestions': ['帮我做个第二杯半价的活动', '帮我写一条小红书文案']}
    # 没有上下文（首轮闲聊）：给一个轻量的团队引导。
    return {'stage': 'collecting', 'pending_fields': [],
            'reply': '可以看销量、做活动方案、写文案、配海报，直接说就行。',
            'suggestions': ['看看最近哪些饮品卖得不好', '帮我做个第二杯半价的活动', '帮我写一条小红书文案', '帮我做个产品海报']}


def _save_team_context(message: str, merged: dict):
    """把本轮团队处理结果压缩成摘要，存进店长记忆（供追问时使用）。

    摘要包含：回复、优惠候选及测算数字、销量对比结论、产出物标题。
    """
    from ..providers import keeper_memory
    intent = merged.get('team_intent', 'chat')
    agent_names = {'analyst': '经营分析', 'planner': '活动方案', 'planner_chosen': '活动方案+文案',
                   'copywriter': '文案生成', 'poster': '海报生成', 'full': '全团队协作',
                   'chat': '店长'}.get(intent, intent)
    parts = [f'调度了：{agent_names} Agent']
    reply = merged.get('reply', '')
    if reply:
        parts.append(f'店长回复：{reply[:400]}')
    # 优惠候选及测算数字（追问「划算吗/怎么算的」时要引用）。
    options = merged.get('options') or []
    if options:
        opt_lines = []
        for o in options[:3]:
            avg = (o.get('evaluation', {}).get('result', {}) or {}).get('average_contribution_minor')
            opt_lines.append(f"「{o.get('name')}」平均每杯贡献 {('¥' + format(avg/100, '.2f')) if avg is not None else '暂未测算'}")
        parts.append('给出的优惠候选：' + '；'.join(opt_lines))
    # 销量对比结论（追问「为什么卖得不好」时要引用）。
    sales = (merged.get('tool_results', {}) or {}).get('get_sales_summary', {})
    metrics = (sales.get('result', {}) or {}).get('metrics', [])
    if metrics:
        sales_lines = [f"{m['name']}：{m.get('previous_qty') or '?'}→{m.get('current_qty') or '?'}杯"
                       for m in metrics[:5]]
        parts.append('销量对比：' + '；'.join(sales_lines))
    # 产出物（追问「刚才写的文案呢」时要引用）。
    artifacts = merged.get('artifacts') or []
    if artifacts:
        parts.append('产出了：' + '、'.join(a.get('title', '') for a in artifacts[-3:]))
    keeper_memory.save_context(message, [intent], None, None)
    # 把自定义摘要塞进记忆上下文（keeper_memory 支持 summary 字段）。
    ctx = keeper_memory.get_context()
    if ctx is not None:
        ctx['summary'] = '\n'.join(parts)[:keeper_memory.MAX_CONTEXT_CHARS]


def invoke(state: dict) -> dict:
    """team 编排的统一入口：店长分诊 → 派单 → 返回结果 state。"""
    state = dict(state)
    # 策略确认（operation=confirm）：直接出「文案 + 海报」，不重新分诊。
    # confirm 时 text 为空，_classify 会误判为 chat；这里显式指定意图。
    if state.get('operation') == 'confirm':
        state['team_intent'] = 'planner_chosen'
    # 先做轻量字段提取（规则，不调模型），补齐商品/平台/优惠，避免逐项追问。
    if state.get('text'):
        extracted = _extract_brief(state)
        # 用户通过 patch 显式传入的字段优先，不被规则覆盖。
        extracted.update(state.get('input_patch') or {})
        state['brief'] = Brief.model_validate(extracted).model_dump(mode='json')
    dispatch_info = _manager_dispatch(state)
    state.update(dispatch_info)
    result = dispatch(state)
    # 保证前端依赖的字段存在。
    state.setdefault('artifacts', [])
    state.setdefault('options', [])
    state.setdefault('suggestions', [])
    state.setdefault('pending_fields', [])
    state.setdefault('tool_results', {})
    state.setdefault('strategy', None)
    state.setdefault('strategies', [])
    state.setdefault('unit_result', None)
    state.setdefault('input_request', None)
    merged = {**state, **result}
    # 保存本轮上下文到店长记忆：下一轮用户追问（无任务关键词）时，
    # 店长能基于本轮的具体结果回答，不再答非所问（借鉴 agent-team 分支的 keeper_memory）。
    try:
        _save_team_context(state.get('text', ''), merged)
    except Exception:
        pass  # 记忆失败不影响主链路
    # 标记本轮已完整产出，跳过 runtime.park（旧 graph 的同步逻辑），
    # 由 store.finish 直接落库。避免 team 编排再被旧 graph 接管。
    merged['wait_prepared'] = True
    merged['team_trace'] = [{'agent': TEAM['manager']['key'], 'status': 'dispatched'},
                            {'agent': TEAM.get({'analyst': 'analyst', 'planner': 'planner', 'planner_chosen': 'planner',
                                                'copywriter': 'copywriter', 'poster': 'poster',
                                                'full': 'manager', 'chat': 'manager'}[merged['team_intent']], {}).get('key', '')},
                            {'status': 'done'}]
    return merged
