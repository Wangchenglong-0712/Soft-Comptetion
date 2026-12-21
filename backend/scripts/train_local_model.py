"""训练并导出本地端侧小模型（字符哈希特征 + 多项逻辑回归，纯 Python 零依赖）。

用法（backend/ 目录）：
    C:\\miniconda3\\envs\\dasai\\python.exe -X utf8 scripts/train_local_model.py

输出：app/ai_assets/local_intent_model.json（随仓库提交，运行期离线加载）。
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

DATASET: list[tuple[str, str]] = [
    # create
    ("帮我蹲福州到成都的机票", "create"),
    ("明天福州飞成都，预算800，两张，晚班，直飞", "create"),
    ("下周北京到上海往返，经济舱，1000以内，一张", "create"),
    ("想盯2月14日MU5108福州到成都的晚班机票，预算800", "create"),
    ("帮我盯着三亚的机票降价，预算600，2张", "create"),
    ("帮我蹲一下周末去广州的特价机票，两个人，最好早班", "create"),
    ("安排一个成都到西安的航班监控，不超过500元", "create"),
    ("下个月十号上海到深圳的机票，帮我盯直飞，商务舱", "create"),
    ("帮我关注福州飞北京 12月28日 国航 预算1200 一张", "create"),
    ("盯一下杭州到厦门的机票，哪天便宜哪天走", "create"),
    ("想买两张后天福州到昆明的机票，价格1000以下提醒我", "create"),
    ("请帮我守一下从南京到成都的航班，预算九百，一个人", "create"),
    ("帮我蹲往返机票，福州成都，去程2月14日回程2月21日", "create"),
    ("帮我看着点重庆飞上海的票，预算700，三张", "create"),
    ("下周三武汉到深圳 晚班 直飞 两张 预算900", "create"),
    ("帮我蹲一张去三亚的便宜机票", "create"),
    ("盯住广州到成都的航班价格，低于600叫我", "create"),
    ("帮我设置一个机票提醒，青岛到北京，预算650", "create"),
    ("明天早上福州飞上海的早班机票，一张，不超过800", "create"),
    ("帮我蹲西安到丽江的机票，预算1100，两张，直飞", "create"),
    # query
    ("我的委托", "query"),
    ("看看现在在盯什么", "query"),
    ("查一下我的机票", "query"),
    ("有哪些单子在蹲", "query"),
    ("我的订单列表", "query"),
    ("现在帮我盯着哪些航班", "query"),
    ("列出所有委托", "query"),
    ("查看我的蹲守任务", "query"),
    ("我还有几张单在盯", "query"),
    # cancel
    ("取消委托3", "cancel"),
    ("不盯了", "cancel"),
    ("帮我取消", "cancel"),
    ("停止蹲守", "cancel"),
    ("把这个单取消掉", "cancel"),
    ("取消我的机票委托", "cancel"),
    ("不要盯了，取消吧", "cancel"),
    ("终止委托 5", "cancel"),
    # update
    ("预算改成700", "update"),
    ("改到后天出发", "update"),
    ("把数量改成两张", "update"),
    ("只要直飞", "update"),
    ("改成晚班", "update"),
    ("日期改到2月16日", "update"),
    ("预算调到 900 元", "update"),
    ("改回程到2月21日", "update"),
    ("把航司改成东航", "update"),
    ("不限舱等", "update"),
    ("改成经济舱", "update"),
    ("只要国航的航班", "update"),
    # other
    ("你好", "other"),
    ("今天天气怎么样", "other"),
    ("讲个笑话", "other"),
    ("谢谢", "other"),
    ("你是谁", "other"),
    ("在吗", "other"),
    ("帮我写一首诗", "other"),
    ("今天星期几", "other"),
]


def train(*, epochs: int = 400, lr: float = 0.15, l2: float = 1e-4, seed: int = 42) -> dict:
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
        step_lr = lr * (0.995 ** epoch)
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

    # 训练集准确率（模型极小，仅作参考）
    correct = 0
    for text, label in DATASET:
        feats = extract_feature_indices(text, space)
        scores = {
            lb: bias[lb] + sum(weights[lb][i] for i in feats) for lb in labels
        }
        pred = max(softmax(scores).items(), key=lambda item: item[1])[0]
        if pred == label:
            correct += 1
    return {
        "name": "wingwatch-local-intent",
        "version": "ww-local-intent-v1",
        "type": "hashed-char-bigram-multinomial-logistic-regression",
        "feature_space": space,
        "labels": labels,
        "weights": {label: [round(v, 6) for v in weights[label]] for label in labels},
        "bias": {label: round(bias[label], 6) for label in labels},
        "samples": len(DATASET),
        "label_counts": dict(Counter(label for _, label in DATASET)),
        "accuracy": round(correct / len(DATASET), 4),
        "trained_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    }


def main() -> None:
    model = train()
    out = ROOT / "app" / "ai_assets" / "local_intent_model.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(model, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"local intent model saved: {out}")
    print(f"samples={model['samples']} accuracy={model['accuracy']} size={out.stat().st_size} bytes")


if __name__ == "__main__":
    main()
