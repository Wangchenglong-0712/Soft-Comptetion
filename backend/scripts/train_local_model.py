"""训练并导出本地端侧小模型（字符哈希特征 + 多项逻辑回归，纯 Python 零依赖）。

用法（backend/ 目录）：
    C:\\miniconda3\\envs\\dasai\\python.exe -X utf8 scripts/train_local_model.py

输出：app/ai_assets/local_intent_model.json（随仓库提交，运行期离线加载）。
评估：训练集与独立留出评估集分开统计，模型文件同时记录 train_accuracy 与 eval 指标，
      避免只用训练集准确率掩盖泛化能力。
"""

from __future__ import annotations

import json
import math
import random
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.services.local_ai import INTENTS, extract_feature_indices, softmax  # noqa: E402

_TRAIN_BY_LABEL: dict[str, list[str]] = {
    "create": [
        "帮我蹲福州到成都的机票",
        "明天福州飞成都，预算800，两张，晚班，直飞",
        "下周北京到上海往返，经济舱，1000以内，一张",
        "想盯2月14日MU5108福州到成都的晚班机票，预算800",
        "帮我盯着三亚的机票降价，预算600，2张",
        "帮我蹲一下周末去广州的特价机票，两个人，最好早班",
        "安排一个成都到西安的航班监控，不超过500元",
        "下个月十号上海到深圳的机票，帮我盯直飞，商务舱",
        "帮我关注福州飞北京 12月28日 国航 预算1200 一张",
        "盯一下杭州到厦门的机票，哪天便宜哪天走",
        "想买两张后天福州到昆明的机票，价格1000以下提醒我",
        "请帮我守一下从南京到成都的航班，预算九百，一个人",
        "帮我蹲往返机票，福州成都，去程2月14日回程2月21日",
        "帮我看着点重庆飞上海的票，预算700，三张",
        "下周三武汉到深圳 晚班 直飞 两张 预算900",
        "帮我蹲一张去三亚的便宜机票",
        "盯住广州到成都的航班价格，低于600叫我",
        "帮我设置一个机票提醒，青岛到北京，预算650",
        "明天早上福州飞上海的早班机票，一张，不超过800",
        "帮我蹲西安到丽江的机票，预算1100，两张，直飞",
        "帮我新建一个盯票任务",
        "想让你帮我看着杭州到北京的价格",
        "帮我留意深圳飞重庆的便宜票，三张",
        "给我蹲一张下周五厦门到上海的晚班机票",
        "设置福州飞南京的航班价格提醒，预算七百",
        "帮我盯着长沙到北京的机票，周末出发",
        "蹲一下昆明到广州的往返机票，两张",
        "帮我监控海口到上海的航班，直飞，预算900",
        "有特价提醒我，郑州到成都，预算600",
        "我想买福州到成都的机票，帮我盯着降价",
        "watch fuzhou to chengdu flight under 800",
        "create a flight price alert for Fuzhou to Chengdu",
        "帮我蹲明天福州飞成都的机票，2月14日出发",
        "请帮我盯住上海到北京的商务舱机票",
        "帮我盯一下成都飞三亚的航班，两个人",
    ],
    "query": [
        "我的委托",
        "看看现在在盯什么",
        "查一下我的机票",
        "有哪些单子在蹲",
        "我的订单列表",
        "现在帮我盯着哪些航班",
        "列出所有委托",
        "查看我的蹲守任务",
        "我还有几张单在盯",
        "我在盯哪些航班",
        "查一下我的任务",
        "看看我的订单状态",
        "显示全部委托",
        "现在有哪些任务在运行",
        "我蹲了几条航线",
        "查看盯票列表",
        "帮我看看委托进度",
        "我的监控任务",
        "show my orders",
        "list my flight alerts",
        "看看有没有蹲到",
        "我的票盯得怎么样了",
        "把在盯的单子列出来",
        "查委托",
        "我目前有哪些提醒",
    ],
    "cancel": [
        "取消委托3",
        "不盯了",
        "帮我取消",
        "停止蹲守",
        "把这个单取消掉",
        "取消我的机票委托",
        "不要盯了，取消吧",
        "终止委托 5",
        "取消订单12",
        "停掉2号任务",
        "别帮我盯了",
        "把福州到成都那个取消",
        "取消所有委托",
        "停止监控",
        "不用再提醒我了",
        "取消这个机票提醒",
        "删掉我的盯票任务",
        "取消飞成都的委托",
        "stop watching order 4",
        "cancel my flight alert",
        "那个单子不要了",
        "取消编号 7",
        "把蹲守停了",
        "终止监控任务",
        "不需要盯了",
    ],
    "update": [
        "预算改成700",
        "改到后天出发",
        "把数量改成两张",
        "只要直飞",
        "改成晚班",
        "日期改到2月16日",
        "预算调到 900 元",
        "改回程到2月21日",
        "把航司改成东航",
        "不限舱等",
        "改成经济舱",
        "只要国航的航班",
        "预算再低一点，改成600",
        "出发日期推迟一天",
        "数量改成三张",
        "改成早班",
        "把预算提高到1000",
        "直飞不要了，中转也可以",
        "换成南航的航班",
        "改到2月15日出发",
        "航班号改成MU5108",
        "把有效期延长三天",
        "预算改为850以内",
        "只要直飞的晚班",
        "update budget to 700",
        "change quantity to two",
        "把两张改成一张",
        "日期改成下周一",
        "改成商务舱",
        "取消直飞限制",
    ],
    "other": [
        "你好",
        "今天天气怎么样",
        "讲个笑话",
        "谢谢",
        "你是谁",
        "在吗",
        "帮我写一首诗",
        "今天星期几",
        "早上好",
        "你叫什么名字",
        "介绍一下你自己",
        "1加1等于几",
        "帮我翻译一下hello",
        "推荐一部电影",
        "我有点无聊",
        "晚安",
        "你能做什么",
        "hello",
        "how are you",
        "what can you do",
        "帮我查一下火车票",
        "订个餐厅",
        "明天会下雨吗",
        "讲个故事",
        "再见",
    ],
}

# 独立留出评估集：与训练集不重复，用于衡量泛化能力（不参与训练）
_EVAL_BY_LABEL: dict[str, list[str]] = {
    "create": [
        "帮我蹲一下重庆到北京的机票，预算800，一张",
        "明天广州飞杭州，晚班直飞，两张，1000以内",
        "盯着点成都到上海的航班，价格低于700告诉我",
        "下个月去三亚的机票帮我留意，预算600",
        "想让你帮我守着深圳到西安的票，经济舱",
        "帮我设个机票降价提醒，南京到北京，两张",
        "周末厦门到成都往返，去程周六回程周日",
        "帮我看看福州飞武汉的机票，便宜了提醒我",
        "想蹲一张杭州到广州的早班特价票",
        "帮我盯直飞上海的航班，预算不超过900",
        "关注一下郑州飞深圳的机票，三张",
        "帮我建立一个天津到成都的航班监控任务",
    ],
    "query": [
        "我现在在蹲哪些票",
        "查查我的盯票任务",
        "给我看看委托列表",
        "列出我所有的提醒",
        "我有哪些正在盯的航班",
        "看看订单",
        "我的任务都怎么样了",
        "现在有几个任务在运行",
        "显示我的委托",
        "帮我查一下还有哪些在蹲",
        "我设置的提醒在哪里看",
        "查看我的全部订单",
    ],
    "cancel": [
        "取消第8号委托",
        "把上海那个任务停了",
        "不想要了，取消吧",
        "停止这个盯票任务",
        "取消我的所有提醒",
        "不用盯着了",
        "删掉福州到成都的委托",
        "停掉当前任务",
        "取消2号订单",
        "别提醒我了，取消",
        "把往返那个取消掉",
        "终止这个监控",
    ],
    "update": [
        "把预算改成750",
        "数量改成四张",
        "改成只坐直飞",
        "出发日期改到3月1日",
        "把时段改成晚班",
        "航司换成海航",
        "预算提高到1200",
        "改成两张",
        "回程改到2月22日",
        "舱等改成头等舱",
        "把有效期延长到下周",
        "预算降到650",
    ],
    "other": [
        "嗨，在吗",
        "今天几号",
        "帮我算一下100除以4",
        "推荐一本好看的书",
        "你吃饭了吗",
        "明天是星期几",
        "给我讲个冷笑话",
        "你能帮我做什么",
        "早上好呀",
        "谢谢你的帮助",
        "再见啦",
        "hello there",
    ],
}


def _flatten(grouped: dict[str, list[str]]) -> list[tuple[str, str]]:
    return [(text, label) for label in INTENTS for text in grouped.get(label, [])]


DATASET: list[tuple[str, str]] = _flatten(_TRAIN_BY_LABEL)
EVAL_DATASET: list[tuple[str, str]] = _flatten(_EVAL_BY_LABEL)


def _predict(text: str, weights: dict[str, list[float]], bias: dict[str, float], labels: list[str], space: int) -> str:
    feats = extract_feature_indices(text, space)
    scores = {
        label: bias[label] + sum(weights[label][i] for i in feats)
        for label in labels
    }
    return max(softmax(scores).items(), key=lambda item: item[1])[0]


def _evaluate(dataset: list[tuple[str, str]], weights, bias, labels, space) -> dict:
    if not dataset:
        return {"samples": 0, "accuracy": 0.0, "macro_f1": 0.0, "per_label": {}}
    confusion: dict[str, Counter] = {label: Counter() for label in labels}
    correct = 0
    for text, label in dataset:
        pred = _predict(text, weights, bias, labels, space)
        confusion[label][pred] += 1
        if pred == label:
            correct += 1
    per_label: dict[str, dict[str, float | int]] = {}
    f1_values: list[float] = []
    for label in labels:
        tp = confusion[label][label]
        fp = sum(confusion[other][label] for other in labels if other != label)
        fn = sum(confusion[label][other] for other in labels if other != label)
        precision = tp / (tp + fp) if (tp + fp) else 0.0
        recall = tp / (tp + fn) if (tp + fn) else 0.0
        f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
        f1_values.append(f1)
        per_label[label] = {
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "f1": round(f1, 4),
            "support": tp + fn,
        }
    return {
        "samples": len(dataset),
        "accuracy": round(correct / len(dataset), 4),
        "macro_f1": round(sum(f1_values) / len(f1_values), 4),
        "per_label": per_label,
        "confusion": {label: dict(confusion[label]) for label in labels},
    }


def train(*, epochs: int = 600, lr: float = 0.2, l2: float = 1e-4, seed: int = 42) -> dict:
    random.seed(seed)
    labels = list(INTENTS)
    space = 512
    weights = {label: [0.0] * space for label in labels}
    bias = {label: 0.0 for label in labels}

    samples = []
    for text, label in DATASET:
        feats = extract_feature_indices(text, space)
        samples.append((feats, labels.index(label)))

    for epoch in range(epochs):
        random.shuffle(samples)
        step_lr = lr * (0.997 ** epoch)
        for feats, target in samples:
            scores = {
                label: bias[label] + sum(weights[label][i] for i in feats)
                for label in labels
            }
            probs = softmax(scores)
            for j, label in enumerate(labels):
                grad = probs[label] - (1.0 if j == target else 0.0)
                bias[label] -= step_lr * grad
                w = weights[label]
                for i in feats:
                    w[i] -= step_lr * (grad + l2 * w[i])

    rounded_weights = {label: [round(v, 6) for v in weights[label]] for label in labels}
    rounded_bias = {label: round(bias[label], 6) for label in labels}
    train_metrics = _evaluate(DATASET, rounded_weights, rounded_bias, labels, space)
    eval_metrics = _evaluate(EVAL_DATASET, rounded_weights, rounded_bias, labels, space)
    return {
        "name": "wingwatch-local-intent",
        "version": "ww-local-intent-v1",
        "type": "hashed-char-bigram-multinomial-logistic-regression",
        "feature_space": space,
        "labels": labels,
        "weights": rounded_weights,
        "bias": rounded_bias,
        "samples": len(DATASET),
        "label_counts": dict(Counter(label for _, label in DATASET)),
        "accuracy": train_metrics["accuracy"],
        "eval": {
            "samples": eval_metrics["samples"],
            "accuracy": eval_metrics["accuracy"],
            "macro_f1": eval_metrics["macro_f1"],
            "per_label": eval_metrics["per_label"],
        },
        "eval_dataset_note": "独立留出评估集，不参与训练；训练集准确率仅作拟合参考",
        "trained_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    }


def main() -> None:
    model = train()
    out = ROOT / "app" / "ai_assets" / "local_intent_model.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(model, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    # 同步导出前端 ES 模块，保证端侧推理在 PWA 离线也可用且与后端权重一致
    from scripts.sync_local_model import export_frontend_model

    frontend_out = export_frontend_model(model)
    print(f"local intent model saved: {out}")
    print(f"frontend local intent model exported: {frontend_out}")
    print(
        f"samples={model['samples']} train_accuracy={model['accuracy']} "
        f"eval_samples={model['eval']['samples']} eval_accuracy={model['eval']['accuracy']} "
        f"eval_macro_f1={model['eval']['macro_f1']} size={out.stat().st_size} bytes"
    )


if __name__ == "__main__":
    main()
