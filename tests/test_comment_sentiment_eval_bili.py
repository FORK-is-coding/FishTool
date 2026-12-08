"""真实 B 站二游评论情感分析基准测试（129 条脱敏真样本）。

覆盖：
- 子串/专名误伤（原神/绝区零/差分宇宙/置顶/点赞/莫名其妙/神人 等）
- 否定与双重否定/反问肯定
- 二游黑话与反讽吐槽（赤石/区/气笑了/谢谢喵/越活越回去 等）
- 风险误报过滤 vs 真实抄袭/公关/抵制风险
- 先扬后抑/混合对比长评
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from modules.comment.sentiment import SentimentAnalyzer

_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "comment_sentiment_eval_bili.json"


def _load_samples() -> list[dict]:
    data = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    return list(data["samples"])


def test_bili_eval_fixture_meets_size_and_diversity_contract() -> None:
    samples = _load_samples()
    assert len(samples) >= 100
    labels = Counter(s["gold_sentiment"] for s in samples)
    assert {"positive", "negative", "neutral", "risk"} <= set(labels)
    types = Counter(s["challenge_type"] for s in samples)
    assert types["substring_trap"] >= 20
    assert types["sarcasm_meme"] >= 20
    assert types["negation"] >= 5
    assert types["risk_false_positive"] >= 3
    assert types["real_risk"] >= 5


def test_sentiment_analyzer_achieves_high_accuracy_on_real_bili_benchmark() -> None:
    samples = _load_samples()
    analyzer = SentimentAnalyzer()
    correct = 0
    by_type_total: Counter[str] = Counter()
    by_type_ok: Counter[str] = Counter()

    for item in samples:
        pred = analyzer.analyze_comment({"content": item["content"]})["sentiment"]
        ctype = item["challenge_type"]
        by_type_total[ctype] += 1
        if pred == item["gold_sentiment"]:
            correct += 1
            by_type_ok[ctype] += 1

    overall_acc = correct / len(samples)
    assert overall_acc >= 0.78, f"总体准确率 {overall_acc:.1%} 低于 78%"
    assert by_type_ok["risk_false_positive"] == by_type_total["risk_false_positive"]
    assert by_type_ok["real_risk"] >= 4
    assert by_type_ok["sarcasm_meme"] / by_type_total["sarcasm_meme"] >= 0.70
    assert by_type_ok["substring_trap"] / by_type_total["substring_trap"] >= 0.80


def test_sentiment_analyzer_handles_key_negation_and_substring_cases() -> None:
    analyzer = SentimentAnalyzer()
    # 专名子串不误伤
    assert analyzer.analyze_comment({"content": "绝区零你没有心，不仅让我吃保底，保底还歪了"})["sentiment"] == "negative"
    assert analyzer.analyze_comment({"content": "宝宝截个图看看是不是差分宇宙没有解锁"})["sentiment"] == "neutral"
    assert analyzer.analyze_comment({"content": "原神更抽象，周本限制都应该取消"})["sentiment"] == "negative"
    # 句内奇偶否定、双重否定与转折让步
    assert analyzer.analyze_comment({"content": "崩三第二部角色建模水平也不比现在的游戏差"})["sentiment"] == "positive"
    assert analyzer.analyze_comment({"content": "并非不好，只是节奏慢了一点"})["sentiment"] == "positive"
    assert analyzer.analyze_comment({"content": "不喜欢这个结局"})["sentiment"] == "negative"
    assert analyzer.analyze_comment({"content": "这个怪对萌新太不友好了"})["sentiment"] == "negative"
    assert analyzer.analyze_comment({"content": "虽然画面精美，但优化太差经常卡顿掉帧"})["sentiment"] == "negative"
    # 归因/转述与非风险提问不误报
    assert analyzer.analyze_comment({"content": "刚来，这人爆料准吗？"})["sentiment"] == "neutral"
    assert analyzer.analyze_comment({"content": "剧情跳过不知怎的就变成有争议的东西了"})["sentiment"] == "neutral"
    assert analyzer.analyze_comment({"content": "还有人喷皮肤抽卡，其实以前就有类似机制"})["sentiment"] == "neutral"
    # 话题语境反讽嫌疑降置信度（ToSarcasm 思路）
    irony_res = analyzer.analyze_comment({"content": "这波运营真的很优秀呢", "topic": "某游开服翻车道歉节奏汇总"})
    assert irony_res["confidence"] <= 0.55
    # 真实抄袭/公关风险准确捕获
    assert analyzer.analyze_comment({"content": "这期建议缓存，我怕被公关删了"})["sentiment"] == "risk"
