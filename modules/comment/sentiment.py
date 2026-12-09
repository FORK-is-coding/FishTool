"""
情感分析模块 - 评论情感倾向分析与聚合总结
负责单条与批量评论的情感识别（正面、负面、中性、风险），
支持词典+句内否定/程度/让步转折加权规则、话题上下文反讽提示，以及可选的 LLM 深度总结。
"""

from collections import Counter
from datetime import datetime
import json
import re
from typing import Any, Dict, List, Optional, Tuple

from core.exceptions import LLMNotConfiguredError, LLMOutputTruncatedError
from core.logger import get_logger
from llm.client import LLMClient, configured_max_tokens, extract_reply, raise_if_truncated

logger = get_logger("comment.sentiment")


SENTIMENT_LABELS = ('positive', 'negative', 'neutral', 'risk')


def resolve_stored_sentiment(
    sentiment: Any,
    sentiment_score: Any,
    content: Any,
    analyzer: Optional['SentimentAnalyzer'] = None,
) -> str:
    """统一读路径情感判定：sentiment_score 非空且标签合法时直接信任（AI 精标持久化结果），
    否则按最新 SentimentAnalyzer 实时计算（避免旧规则冻结历史数据）。
    """
    if sentiment_score is not None and sentiment in SENTIMENT_LABELS:
        return str(sentiment)
    engine = analyzer or SentimentAnalyzer()
    return str(engine.analyze_comment({'content': content or ''}).get('sentiment') or 'neutral')


# 单条规则已判为高置信 risk（0.9）时不再送复核；其余规则疑似不准的样本再按需送审。
# 19 字以上空白中性：129 条真实 B 站基准里 <19 字中性错判为 0；0.55 与争议话题降置信阈值保持一致。
_SUSPECT_IRONY_CONFIDENCE = 0.55


def is_llm_refine_candidate(comment: Dict[str, Any], analysis: Dict[str, Any]) -> bool:
    """判断规则结果是否值得送 AI 复核：长中性、正负词冲突或低置信非中性；已高置信 risk 与模板跳过。"""
    content = str(comment.get('content') or '').strip()
    if any(pat.search(content) for pat in SentimentAnalyzer._BOILERPLATE_PATTERNS):
        return False
    sentiment = analysis.get('sentiment')
    if sentiment == 'risk':
        return False
    if sentiment == 'neutral' and len(content) >= 19:
        return True
    if int(analysis.get('positive_score') or 0) > 0 and int(analysis.get('negative_score') or 0) > 0:
        return True
    return sentiment != 'neutral' and float(analysis.get('confidence') or 1.0) <= _SUSPECT_IRONY_CONFIDENCE


_WHITESPACE_RE = re.compile(r'\s+')


def clip_comment_for_llm(content: str, head: int = 120, tail: int = 150) -> str:
    """压缩空白后保留头尾送审，长评末尾的转折（先扬后抑）不会被截掉。"""
    text = _WHITESPACE_RE.sub(' ', str(content or '')).strip()
    if len(text) <= head + tail:
        return text
    return text[:head] + ' ... ' + text[-tail:]


_REFINE_INSTRUCTION = (
    "任务：结合视频标题，判断每条 B 站评论对视频/作品/官方的真实情感倾向。\n"
    "严格区分以下四类，宁可归为 neutral 也不要把正常讨论过度判负：\n"
    "1. positive：明确夸奖、认可、喜欢、觉得值/好玩/感动。\n"
    "2. negative：明确吐槽、不满、批评、阴阳怪气/反讽嘲讽、表达失望。\n"
    "3. neutral：客观对比分析、单纯提问、科普/解释现状、劝架/反驳造谣、玩不站队纯梗、评价第三方/不相干话题、或正反参半未明显倒向不满。\n"
    "4. risk：指控抄袭/侵权/洗稿、威胁卸载/退坑/维权/投诉/赔偿、担忧被公关删帖、集体抵制等高危舆情信号。\n"
    '只输出一个 JSON 对象：{"labels": [{"id": "c0", "sentiment": "positive|negative|neutral|risk"}]}，'
    "每条评论一项，不要输出解释或 Markdown，不调用任何工具。"
)

_JSON_FENCE_RE = re.compile(r'```(?:json)?\s*(\{[\s\S]*?\})\s*```', re.IGNORECASE)
_JSON_OBJECT_RE = re.compile(r'\{[\s\S]*\}')


def _parse_refine_labels(reply: str, ids: List[str]) -> Dict[str, str]:
    """严格解析复核 JSON，支持 Markdown 围栏/前置说明，只收本批短 ID 白名单内的四态标签；冲突重复项弃权。"""
    text = str(reply or '').strip()
    fenced = _JSON_FENCE_RE.search(text)
    if fenced:
        candidate = fenced.group(1)
    else:
        matched = _JSON_OBJECT_RE.search(text)
        candidate = matched.group(0) if matched else text
    data = json.loads(candidate)
    if not isinstance(data, dict) or not isinstance(data.get('labels'), list):
        raise ValueError('AI 复核结果缺少 labels 列表')
    allowed = set(ids)
    labels: Dict[str, str] = {}
    conflicted = set()
    for item in data['labels']:
        if not isinstance(item, dict):
            continue
        item_id = item.get('id')
        sentiment = item.get('sentiment')
        if not isinstance(item_id, str) or item_id not in allowed or not isinstance(sentiment, str):
            continue
        norm = sentiment.strip().lower()
        if norm not in SENTIMENT_LABELS:
            continue
        if item_id in labels and labels[item_id] != norm:
            conflicted.add(item_id)
        else:
            labels[item_id] = norm
    for item_id in conflicted:
        labels.pop(item_id, None)
    return labels


async def llm_label_batch(client: LLMClient, contents: List[str], video_title: str = '') -> List[Optional[str]]:
    """把一批评论送 LLM 复核：载荷只含批内短 ID、头尾截断正文和视频标题，不含 rpid/uid/uname。

    Returns:
        与 contents 同序的四态标签；模型漏答的条目为 None。

    Raises:
        LLMError: 未配置、超出每日额度、输出截断或接口失败。
        ValueError: 回复不是约定的 JSON 对象（json.JSONDecodeError 也属于 ValueError）。
    """
    from .search import INJECTION_GUARD  # 延迟导入：search 依赖本模块，顶层导入会循环

    ids = [f'c{index}' for index in range(len(contents))]
    payload: Dict[str, Any] = {'video_title': video_title} if video_title else {}
    payload['comments'] = [{'id': item_id, 'content': clip_comment_for_llm(text)} for item_id, text in zip(ids, contents)]
    # 思考模型需要足够大的思考空间，遵照全仓其余模块约定取 max(下限, llm.max_tokens)
    max_tokens = max(2000, int(configured_max_tokens() or 2000))
    response = await client.chat_completion(
        [
            {'role': 'system', 'content': INJECTION_GUARD + _REFINE_INSTRUCTION},
            {'role': 'user', 'content': '请按约定复核以下评论。\nDATA_JSON:\n' + json.dumps(payload, ensure_ascii=False)},
        ],
        temperature=0.1,
        max_tokens=max_tokens,
        module='comment_sentiment_refine',
    )
    labels = _parse_refine_labels(extract_reply(response, max_tokens=max_tokens), ids)
    return [labels.get(item_id) for item_id in ids]


class SentimentAnalyzer:
    """评论情感分析器

    分析单条评论和批量评论的情感倾向，支持规则分析与可选的 LLM 增强。

    Attributes:
        llm_client: 可选的 LLM 客户端实例
        use_llm_summary: 是否使用 LLM 做评论总结
    """

    # 正面关键词（保留原始核心词并补充跨领域高纯度通用评价词；单字高歧义词通过复合掩码消歧）
    POSITIVE_KEYWORDS = [
        '好', '棒', '赞', '优秀', '厉害', '牛', '强', '优质', '精彩', '喜欢',
        '爱了', '支持', '加油', '期待', '感动', '温馨', '舒服', '完美', '经典',
        '神作', '称神', '神级', '神曲', '顶', '绝了', '太绝', '真绝', '绝妙', '绝美',
        '妙', '美', '帅', '可爱', '有趣', '好看', '好听',
        '良心', '满意', '很顶', '封神', '好用', '保值', '牛逼', '值得',
        '不错', '质变', '充满信心', '成功', '玩爽', '做的好', '做得好', '惊喜',
        '流畅', '给力', '推荐', '友好', '出色', '顺滑', '诚意', '用心', '省心',
        '稳定', '精准', '进步', '享受', '轻松', '满足', '超好', '好评',
        '好玩', '耐玩', '真香', '惊艳', '清晰', '通透', '值了',
    ]

    # 负面关键词（保留原始核心词 + HowNet/CCSD 验证通用负面词 + 游戏社区常见吐槽/攻击词）
    NEGATIVE_KEYWORDS = [
        '差', '烂', '垃圾', '无聊', '难看', '难听', '恶心', '讨厌', '失望', '弃',
        '抹黑', '黑心', '黑幕', '喷', '骂', '吐槽', '批评', '反对', '抵制', '举报', '翻车', '凉了',
        '抄袭', '洗稿', '营销', '炒作', '恰饭', '割韭菜', '不行', '拉跨', '寄了',
        '吃相难看', '逼氪', '氪金逼', '荒诞', '太拉', '赤石', '一坨',
        '白给', '乏力', '折磨', '糟糕', '致郁', '绝望', '嘲讽', '劝退', '炸裂',
        '已退坑', '想退坑', '退坑了', '打算退坑',
        '无语', '离谱', '没辙', '重开', '力竭', '身心俱疲', '差评', '坑爹',
        '太差', '不好', '不行了', '吃保底', '不爽', '恶心人',
        '不想玩', '不够用', '刮痧', '原形毕露', '难受', '削弱', '砍了',
        '软柿子', '太抽象', '真抽象', '更抽象', '廉价',
        # 跨领域通用评价/缺陷词（来自 HowNet/CCSD 评测验证）
        '不如', '浪费', '拖沓', '没法', '没用', '后悔', '不对劲', '气死', '烦死', '烦死了',
        '不合', '不合理', '不当', '白费', '故障', '废话', '敷衍', '催眠', '失灵',
        '难用', '太卡', '太慢', '太贵', '太薄', '掉毛', '变形', '发黄', '刺痛', '冒烟',
        '卡顿', '掉帧', '闪退', '难打', '打不过', '受苦', '草率', '背刺',
        '画大饼', '红温', '坐牢', '没意思', '圈钱', '骗氪', '难绷',
        '脑瘫', '智障', '傻逼', '滚蛋', '闭嘴', '带节奏', '造谣',
    ]

    # 风险关键词：命中即标记风险（优先级最高）；需结合非提问/非官方提示上下文判定
    RISK_KEYWORDS = [
        '翻车', '抄袭', '洗稿', '侵权', '盗用', '举报', '下架', '道歉',
        '争议', '舆论', '爆料', '实锤', '打假', '公关', '照搬', '删视频',
        '炎上',
    ]

    # 单字/短词在通用中性复合词、常见口语及游戏专名里的高频误伤屏蔽（匹配前做局部遮罩，不改原文返回）
    _NEUTRAL_COMPOUND_MASKS = (
        # 通用汉语高频误伤词（包含“好/差/神/绝/强/顶/喷/黑/美/弃/妙/棒/牛”等单字的常规词组）
        '差距', '差分', '差别', '差不多', '差不', '差的远', '误差', '时差', '偏差', '差强人意',
        '好像', '好比', '这就好比', '好几', '好多', '好吗', '好吧', '还好', '只好', '更好', '最好',
        '好家伙', '不好意思', '不好说', '就好', '喜好', '偏好', '刚好', '正好', '幸好',
        '置顶', '顶多', '顶部', '顶层', '点赞',
        '莫名其妙', '妙招', '喷气', '喷火', '喷射',
        '强度', '强求', '强行', '加强', '强调', '强迫', '强烈', '硬核', '强用', '勉强', '增强',
        '绝对', '绝非', '绝境', '绝不', '绝不会', '绝对不会', '绝大部分',
        '牛马', '吹牛', '牛仔', '神人', '神金', '鬼神', '精神', '神游', '神器', '神话', '神经',
        '完美世界', '美丽', '美术', '美工', '欧美', '审美', '绝美', '完美避开', '美好',
        '荧光棒', '垃圾桶', '黑屏', '黑话', '黑产', '黑子', '黑料', '尬黑', '小黑子',
        '拉黑', '黑框', '黑白', '黑刀', '黑潮',
        '弃坑', '放弃', '弃子', '弃疗',
        # 转述他人评价或元讨论短语，避免把“有人吐槽/朋友推荐”直接算成发帖者倾向
        '有人喷', '被人喷', '有人吐槽', '有人骂', '说他不好', '说她不好', '说它不好',
        '朋友推荐', '别人推荐', '博主推荐', 'up推荐', 'UP推荐',
        # 常见二游与角色专名（防止单字简称“绝/赞/黑”误命中）
        '原神', '绝区零', '大黑塔', '赞妮',
        # 商品宣传 / 系统公告固定用语
        '立即购买', '比例手办', '精美人物', '积极举报', '如有遭遇',
    )

    # 非情绪主体的整句系统公告/带货卡片模板，直接归 neutral
    _BOILERPLATE_PATTERNS = (
        re.compile(r'和谐的社区环境需要大家一起.*积极举报'),
        re.compile(r'立即购买[｜|]'),
        re.compile(r'本视频随时可以下架删除'),
    )

    # 句内分句切分（保留分隔符以判断末尾感叹/疑问语气）
    _CLAUSE_SPLIT_RE = re.compile(r'([，,。！？!?\n；;…]+)')

    # 句内否定词扫描（借鉴 HowNet deny.pkl 奇偶否定逻辑；排除“不错/不过/不仅/不知/不至于”等连词）
    _NEGATOR_TOKEN_RE = re.compile(
        r'(?:算不上|谈不上|指望不上|指望不|并不是|并非|绝不|毫不|毫无|懒得|没有|未必|不再|不能|不会|不可|不是|不要|别|莫|勿|没|不(?![错愧过仅但知然至于]))'
    )

    # 句内程度副词修饰（借鉴 HowNet extreme/very/more vs ish 分级加权）
    _INTENSIFIER_RE = re.compile(r'(?:非常|极其|极端|特别|太|真|超|实在|简直|相当|绝对|越来越|越发|彻底|完全|最)')
    _HEDGER_RE = re.compile(r'(?:有点|稍微|略微|略|还算|还好|勉强)')

    # 让步/转折/假设话语角色标记（借鉴 CCSD S4 冲突上下文语用规律）
    _CONCESSION_PREFIX_RE = re.compile(r'^\s*(?:虽然|尽管|固然|虽说|抛开[^，。]{1,8}不谈)')
    _CONTRAST_PREFIX_RE = re.compile(r'^\s*(?:但是|但|不过|然而|问题是|可惜|唯一不满意|结果|偏偏)')
    _HYPOTHETICAL_PREFIX_RE = re.compile(r'^\s*(?:如果|假如|要是|万一|假设|放在隔壁)')
    _CONFLICT_ISSUE_CUE_RE = re.compile(
        r'(?:坏|失灵|太薄|太卡|掉毛|变形|发黄|刺痛|冒烟|不平|敷衍|难用|受苦|缺点|不足|毛病|没法|不够|不值|太差|太慢|拖后腿|吃灰|画大饼)'
    )

    # 反问/双重否定表肯定（如“这还不成功吗？”“不比…差”“没有那么劝退”“真不孬”）
    _RHETORICAL_POS_RE = re.compile(r'(?:这还|难道还|岂不是)(?:不|没)(?:算)?(?:好|棒|强|行|成功|牛|优秀|良心|不错)[吗嘛?？]?')
    _DOUBLE_NEG_POS_RE = re.compile(
        r'(?:不比|不亚于|并不比|没有那么|没那么)[^，。！？\n]{0,12}(?:差|弱|烂|糟|劝退)'
        r'|(?:并非|并不|真不|也不|不算)[^，。！？\n]{0,2}(?:不好|差|弱|烂|糟|坏)'
        r'|真?不孬'
    )

    # 通用反讽/吐槽句式（跨领域可复用，兼顾 B 站与一般中文口语讽刺）
    _SARCASM_NEG_PATTERNS = (
        re.compile(r'气笑了'),
        re.compile(r'这也能洗'),
        re.compile(r'越活越回去了'),
        re.compile(r'呵呵了|啊对对对|我真的会谢'),
        re.compile(r'好棒棒|棒棒哒|太值了呢|你品你细品|太有创意了|真有你的'),
        re.compile(r'说了个寂寞|也就那样|不会再点|不会再买|坚决不买'),
        re.compile(r'真是(?:太|够)?(?:搞笑|幽默|抽象|离谱|逆天)'),
        re.compile(r'太抽象了|真抽象|简直是?赤石|跟吃屎一样'),
        re.compile(r'这真的是人类吗|不是人的也不少|神人也多'),
        re.compile(r'(?:再走|迟早).{0,6}关服|等着关服|就可以关服了'),
        re.compile(r'最搞笑的一点是'),
        re.compile(r'实在乏力|强行煽情|烂梗太多'),
    )

    # 风险词误报语境：纯求证、非指控性质的元讨论不标为 risk
    _RISK_QUESTION_RE = re.compile(r'(?:爆料|争议|抄袭).{0,8}(?:准吗|真的吗|吗[？?]?$)')
    _NON_RISK_CONTEXT_RE = re.compile(r'(?:变成有争议|没什么争议|争议不大|毫无争议|和谐的社区环境.*举报|随时可以下架删除)')

    # 话题敏感词（参考 ToSarcasm：负向话题下的表面夸奖+反问/语气词更可能是反讽）
    _CONTROVERSY_TOPIC_RE = re.compile(r'(?:翻车|争议|道歉|节奏|吐槽|雷点|失败|抄袭|维权|避雷|暴雷)')
    _IRONIC_SURFACE_TAIL_RE = re.compile(r'(?:[？?]|呢|啊|吧|哈)\s*$')

    def __init__(self, llm_client: Optional[LLMClient] = None, use_llm_summary: bool = False):
        """初始化情感分析器

        Args:
            llm_client: LLM客户端（可选）
            use_llm_summary: 是否使用LLM做聚合总结
        """
        self.llm_client = llm_client
        self.use_llm_summary = use_llm_summary and llm_client is not None

    def _prepare_masked_text(self, content: str) -> str:
        """遮罩专名与已知中性复合词中的高歧义子串，避免单字误命中。"""
        masked = content
        for term in sorted(self._NEUTRAL_COMPOUND_MASKS, key=len, reverse=True):
            if term in masked:
                masked = masked.replace(term, '\u3000' * len(term))
        return masked

    @staticmethod
    def _match_keywords(text: str, keywords: List[str], occupied: Optional[List[bool]] = None) -> List[Tuple[str, int]]:
        """按词长降序去重扫描关键词，返回 [(kw, first_pos)]，支持跨词典共享占用避免重复计分。"""
        hits: List[Tuple[str, int]] = []
        occ = occupied if occupied is not None else [False] * len(text)
        for kw in sorted(keywords, key=len, reverse=True):
            pos = text.find(kw)
            while pos != -1:
                end = pos + len(kw)
                if not any(occ[pos:end]):
                    hits.append((kw, pos))
                    for idx in range(pos, end):
                        occ[idx] = True
                    break
                pos = text.find(kw, pos + 1)
        return hits

    @classmethod
    def _split_clauses(cls, text: str) -> List[Tuple[str, str]]:
        """将文本按标点切分为 [(分句文本, 句末标点)]，保留语气线索。"""
        parts = cls._CLAUSE_SPLIT_RE.split(text)
        clauses: List[Tuple[str, str]] = []
        i = 0
        while i < len(parts):
            body = parts[i]
            punct = parts[i + 1] if i + 1 < len(parts) else ''
            if body.strip():
                clauses.append((body, punct))
            i += 2
        return clauses

    @classmethod
    def _count_negators(cls, span: str) -> int:
        """统计分句内前置窗口里的否定词个数，用于奇偶否定反转。"""
        return len(cls._NEGATOR_TOKEN_RE.findall(span))

    def analyze_comment(self, comment: Dict[str, Any]) -> Dict[str, Any]:
        """分析单条评论的情感倾向

        基于词典 + 句内奇偶否定/程度副词/让步转折规则判断，
        并可选参考 comment['topic'] / comment['video_title'] 给出反讽嫌疑提示：
        - 匹配真实风险关键词 → risk（高优先级）
        - 正面加权得分 > 负面加权得分 → positive
        - 负面加权得分 > 正面加权得分 → negative
        - 其余 → neutral
        """
        content = comment.get('content', '') or ''
        topic = (comment.get('topic') or comment.get('video_title') or '').strip()
        if any(pat.search(content) for pat in self._BOILERPLATE_PATTERNS):
            return {
                'rpid': comment.get('rpid'),
                'content': content,
                'sentiment': 'neutral',
                'confidence': 0.5,
                'positive_score': 0,
                'negative_score': 0,
                'risk_score': 0,
                'matched_keywords': {'positive': [], 'negative': [], 'risk': []},
            }

        masked = self._prepare_masked_text(content)
        combined = sorted(set(self.POSITIVE_KEYWORDS) | set(self.NEGATIVE_KEYWORDS), key=len, reverse=True)
        pos_set = set(self.POSITIVE_KEYWORDS)
        neg_set = set(self.NEGATIVE_KEYWORDS)

        matched_pos: List[str] = []
        matched_neg: List[str] = []
        pos_weight = 0.0
        neg_weight = 0.0
        concession_pos = 0.0
        has_contrast_issue = False

        for clause_text, punct in self._split_clauses(masked):
            clause_role_weight = 1.0
            is_concession = bool(self._CONCESSION_PREFIX_RE.search(clause_text))
            is_contrast = bool(self._CONTRAST_PREFIX_RE.search(clause_text))
            is_hypothetical = bool(self._HYPOTHETICAL_PREFIX_RE.search(clause_text))
            if is_concession:
                clause_role_weight = 0.5
            elif is_contrast:
                clause_role_weight = 1.5
            elif is_hypothetical:
                clause_role_weight = 0.6

            occupied = [False] * len(clause_text)
            clause_hits: List[Tuple[int, int, str, str]] = []
            for kw in combined:
                start = clause_text.find(kw)
                while start != -1:
                    end = start + len(kw)
                    if not any(occupied[start:end]):
                        for idx in range(start, end):
                            occupied[idx] = True
                        polarity = 'neg' if kw in neg_set else 'pos' if kw in pos_set else ''
                        if polarity:
                            clause_hits.append((start, end, kw, polarity))
                        break
                    start = clause_text.find(kw, start + 1)

            clause_hits.sort(key=lambda item: item[0])
            prev_end = 0
            clause_pos = 0.0
            clause_neg = 0.0

            for start, end, kw, polarity in clause_hits:
                pre_span = clause_text[prev_end:start]
                prev_end = end
                neg_cnt = self._count_negators(pre_span)
                deg_mult = 1.0
                if self._INTENSIFIER_RE.search(pre_span):
                    deg_mult = 1.4
                elif self._HEDGER_RE.search(pre_span):
                    deg_mult = 0.6

                step = clause_role_weight * deg_mult
                if polarity == 'pos':
                    if neg_cnt % 2 == 1:
                        clause_neg += step
                        matched_neg.append(f'不{kw}')
                    else:
                        clause_pos += step
                        matched_pos.append(kw)
                else:
                    if neg_cnt % 2 == 1:
                        if neg_cnt >= 2:
                            clause_neg += step
                            matched_neg.append(kw)
                    else:
                        clause_neg += step
                        matched_neg.append(kw)

            # 感叹号对本分句已出现的主导极性小幅增强（参考 cnsenti）
            if '！' in punct or '!' in punct:
                if clause_pos > clause_neg:
                    clause_pos += 0.3
                elif clause_neg > clause_pos:
                    clause_neg += 0.3

            if is_concession:
                concession_pos += clause_pos
            if is_contrast and clause_pos == 0 and (clause_neg > 0 or self._CONFLICT_ISSUE_CUE_RE.search(clause_text)):
                has_contrast_issue = True

            pos_weight += clause_pos
            neg_weight += clause_neg

        # CCSD S4 冲突上下文：仅当正面分主要来自“虽然…”让步分句，且转折后半句明确指向故障/不满且无正面词时判负
        if concession_pos > 0 and concession_pos >= pos_weight * 0.5 and has_contrast_issue and pos_weight >= neg_weight:
            neg_weight = pos_weight + 1.0
            matched_neg.append('让步转折负面')

        # 双重否定 / 否定比较表肯定（如“不比现在的游戏差”“没那么劝退”“真不孬”）
        if self._DOUBLE_NEG_POS_RE.search(content) or self._RHETORICAL_POS_RE.search(content):
            pos_weight += 2.0
            matched_pos.append('否定比较/反问肯定')

        # 轻量反讽 / 阴阳怪气句式命中 -> 直接补强负面并压制表层假正评
        sarcasm_hits = [pat.pattern for pat in self._SARCASM_NEG_PATTERNS if pat.search(content)]
        if sarcasm_hits:
            neg_weight = max(neg_weight + 2.0, pos_weight + 2.0)
            matched_neg.append('反讽/吐槽句式')

        # 风险词扫描与非指控语境过滤
        risk_hits_raw = self._match_keywords(content, self.RISK_KEYWORDS)
        if risk_hits_raw and (self._NON_RISK_CONTEXT_RE.search(content) or self._RISK_QUESTION_RE.search(content)):
            risk_hits_raw = []

        risk_count = len(risk_hits_raw)
        matched_risk = [kw for kw, _ in risk_hits_raw]
        positive_score = int(round(pos_weight))
        negative_score = int(round(neg_weight))

        if risk_count > 0:
            sentiment = 'risk'
            confidence = 0.9
        elif pos_weight > neg_weight + 1e-6:
            sentiment = 'positive'
            confidence = min(0.5 + positive_score * 0.1, 0.95)
            # 参考 ToSarcasm：负向/争议话题下的短句表面夸奖+问号/语气尾缀，降低置信度提示复核
            if topic and self._CONTROVERSY_TOPIC_RE.search(topic) and self._IRONIC_SURFACE_TAIL_RE.search(content):
                confidence = min(confidence, _SUSPECT_IRONY_CONFIDENCE)
        elif neg_weight > pos_weight + 1e-6:
            sentiment = 'negative'
            confidence = min(0.5 + negative_score * 0.1, 0.95)
        else:
            sentiment = 'neutral'
            confidence = 0.5

        return {
            'rpid': comment.get('rpid'),
            'content': content,
            'sentiment': sentiment,
            'confidence': confidence,
            'positive_score': positive_score,
            'negative_score': negative_score,
            'risk_score': risk_count,
            'matched_keywords': {
                'positive': matched_pos,
                'negative': matched_neg,
                'risk': matched_risk,
            }
        }

    def analyze_batch(self, comments: List[Dict[str, Any]]) -> Dict[str, Any]:
        """批量分析评论情感

        逐条调用 analyze_comment，统计情感分布和占比。

        Args:
            comments: 评论列表

        Returns:
            批量分析结果，包含统计数据和每条评论的分析结果
        """
        logger.info(f"开始分析 {len(comments)} 条评论的情感")

        analyzed = []
        counts = {
            'positive': 0,
            'negative': 0,
            'neutral': 0,
            'risk': 0
        }

        for comment in comments:
            analysis = self.analyze_comment(comment)
            analyzed.append(analysis)
            counts[analysis['sentiment']] += 1

        total = len(comments)
        positive_ratio = counts['positive'] / total if total > 0 else 0
        negative_ratio = counts['negative'] / total if total > 0 else 0
        neutral_ratio = counts['neutral'] / total if total > 0 else 0
        risk_ratio = counts['risk'] / total if total > 0 else 0

        result = {
            'total_count': total,
            'sentiment_distribution': counts,
            'positive_ratio': positive_ratio,
            'negative_ratio': negative_ratio,
            'neutral_ratio': neutral_ratio,
            'risk_ratio': risk_ratio,
            'analyzed_comments': analyzed,
            'analyzed_at': datetime.now().isoformat(),
        }

        logger.info(
            f"情感分析完成: 正面={counts['positive']} ({positive_ratio:.1%}), "
            f"负面={counts['negative']} ({negative_ratio:.1%}), "
            f"中性={counts['neutral']} ({neutral_ratio:.1%}), "
            f"风险={counts['risk']}"
        )

        return result

    async def analyze_with_llm_summary(self, comments: List[Dict[str, Any]], batch_size: int = 100) -> Dict[str, Any]:
        """使用 LLM 做增强分析（批量总结）

        先用词典规则做全量分析，再将评论分批发送给 LLM 生成结构化总结
        （核心观点、正面亮点、负面问题、异常信号）。

        Args:
            comments: 评论列表
            batch_size: 每批发送给 LLM 的评论数量

        Returns:
            包含基础分析和 LLM 总结的结果字典
        """
        if not self.llm_client:
            raise LLMNotConfiguredError("LLM未配置")

        logger.info(f"开始 LLM 增强情感分析，共 {len(comments)} 条评论，批次大小 {batch_size}")

        base_result = self.analyze_batch(comments)

        llm_summaries = []
        for i in range(0, len(comments), batch_size):
            batch = comments[i:i + batch_size]
            summary = await self._llm_summarize_batch(batch, base_result)
            llm_summaries.append(summary)

        merged_summary = self._merge_llm_summaries(llm_summaries)

        base_result['llm_summary'] = merged_summary
        base_result['used_llm'] = True

        logger.info("LLM增强分析完成")
        return base_result

    async def _llm_summarize_batch(self, batch: List[Dict[str, Any]], base_result: Dict[str, Any]) -> Dict[str, Any]:
        """LLM总结单个批次"""
        prompt = self._build_summary_prompt(batch, base_result)

        try:
            response = await self.llm_client.chat_completion(
                messages=[
                    {"role": "system", "content": "你是一位专业的评论分析师，擅长结合视频话题语境识别反讽与玩家真实诉求。"},
                    {"role": "user", "content": prompt}
                ],
                temperature=0.3,
            )
            raise_if_truncated(response, max_tokens=configured_max_tokens())

            if 'choices' in response and len(response['choices']) > 0:
                content = response['choices'][0]['message']['content']
            else:
                content = ''

            summary = self._parse_llm_summary(content)
            return summary

        except LLMOutputTruncatedError as e:
            logger.warning(f"LLM总结被截断，跳过该批: {e}")
            return {'error': e.user_message}
        except Exception as e:
            logger.error(f"LLM总结失败: {e}", exc_info=True)
            return {'error': str(e)}

    def _build_summary_prompt(self, batch: List[Dict[str, Any]], base_result: Dict[str, Any]) -> str:
        """构造LLM总结提示词（参考 ToSarcasm：携带话题语境并提示识别正话反说）"""
        topics = sorted({
            str(c.get('topic') or c.get('video_title')).strip()
            for c in batch
            if (c.get('topic') or c.get('video_title'))
        })
        topic_block = f"视频/话题语境：{topics[0]}\n" if topics else ""
        comments_text = '\n'.join([
            f"{i+1}. {c['content'][:100]}"
            for i, c in enumerate(batch[:50])
        ])

        prompt = f"""请结合视频话题语境分析以下用户评论（注意识别反讽/玩梗与表面夸奖实则吐槽的表达），给出结构化总结：

{topic_block}评论数据：
{comments_text}

基础统计：
- 正面: {base_result.get('positive_ratio', 0):.1%}
- 负面: {base_result.get('negative_ratio', 0):.1%}
- 中性: {base_result.get('neutral_ratio', 0):.1%}

请以JSON格式返回：
{{
  "key_points": ["核心观点1", "核心观点2"],
  "positive_highlights": ["正面亮点"],
  "negative_concerns": ["负面问题"],
  "unusual_signals": ["异常信号（如有）"]
}}

只返回JSON，不要其他说明。"""

        return prompt

    def _parse_llm_summary(self, content: str) -> Dict[str, Any]:
        """解析LLM返回的总结"""
        import json
        try:
            json_match = re.search(r'\{[\s\S]*\}', content)
            if json_match:
                return json.loads(json_match.group())
            return {'raw': content}
        except Exception as exc:
            logger.debug("LLM 情感 JSON 解析失败，保留原始文本: %s", exc, exc_info=True)
            return {'raw': content}

    def _merge_llm_summaries(self, summaries: List[Dict[str, Any]]) -> Dict[str, Any]:
        """合并多个批次的LLM总结"""
        merged = {
            'key_points': [],
            'positive_highlights': [],
            'negative_concerns': [],
            'unusual_signals': []
        }

        for summary in summaries:
            if 'error' in summary:
                continue

            for key in merged:
                items = summary.get(key, [])
                if isinstance(items, list):
                    for item in items:
                        if item and item not in merged[key]:
                            merged[key].append(item)

        return merged

    def extract_keywords(self, comments: List[Dict[str, Any]], top_n: int = 20) -> List[tuple]:
        """提取评论高频关键词

        简单分词统计，提取评论中出现频率最高的 2-4 字词组。
        过滤停用词，仅保留纯中文词汇。

        Args:
            comments: 评论列表
            top_n: 返回前N个关键词

        Returns:
            [(关键词, 频次)] 列表
        """
        all_words = []
        for comment in comments:
            content = comment.get('content', '')
            for length in [2, 3, 4]:
                for i in range(len(content) - length + 1):
                    word = content[i:i + length]
                    if not re.match(r'^[\u4e00-\u9fa5]+$', word):
                        continue
                    all_words.append(word)

        word_counts = Counter(all_words)
        stop_words = {'的', '了', '是', '在', '有', '和', '就', '不', '这', '那', '我', '你', '他'}
        filtered_counts = {
            word: count for word, count in word_counts.items()
            if word not in stop_words
        }
        return Counter(filtered_counts).most_common(top_n)
