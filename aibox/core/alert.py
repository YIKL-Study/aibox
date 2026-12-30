"""告警规则引擎：关键词命中检测、计数与配色（T4-1 + 批5 扩展）。

规则两种形式（可混用）：
- 字符串 "Error" → 命中默认红色显示
- 字典 {"pattern": "Info", "color": "#2980B9"} → 命中用指定颜色

命中规则顺序 = 显示优先级：返回第一条命中的颜色。
"""

# 字符串规则的默认命中颜色（AC-015）
DEFAULT_ALERT_COLOR = "#C0392B"


class AlertEngine:
    """告警规则引擎（可从 ConfigStore 的 alert_rules 字段加载）"""

    def __init__(self, rules=None):
        # 统一内部表示为 (pattern, color) 二元组；字符串规则填默认红色
        self._rules = []
        for r in rules or []:
            self.add_rule(r)
        self.count = 0  # 累计命中次数（AC-015 计数提醒）

    @property
    def rules(self):
        """当前生效的规则列表（字符串或 dict，副本）"""
        out = []
        for pattern, color in self._rules:
            if color == DEFAULT_ALERT_COLOR:
                out.append(pattern)  # 默认色规则对外仍是字符串（兼容旧序列化）
            else:
                out.append({"pattern": pattern, "color": color})
        return out

    def add_rule(self, rule):
        """添加规则（字符串或 dict，忽略空白与重复）"""
        if isinstance(rule, dict):
            pattern = (rule.get("pattern") or "").strip()
            color = rule.get("color") or DEFAULT_ALERT_COLOR
        else:
            pattern = (rule or "").strip()
            color = DEFAULT_ALERT_COLOR
        if not pattern:
            return
        if any(p == pattern for p, _ in self._rules):
            return  # 去重
        self._rules.append((pattern, color))

    def remove_rule(self, rule):
        """删除规则（按 pattern 匹配）；不存在时静默忽略"""
        pattern = rule.get("pattern") if isinstance(rule, dict) else rule
        self._rules = [(p, c) for p, c in self._rules if p != pattern]

    def match(self, line):
        """检查行是否命中告警：返回命中的关键词列表（空=未命中），并累计计数"""
        return self.match_color(line)[0]

    def match_color(self, line):
        """命中检测并返回显示色：(hit_patterns, color)；未命中时 color=None

        多规则同时命中时返回第一条命中的颜色（规则顺序即优先级）。
        """
        hits, color = self.peek_color(line)
        if hits:
            self.count += 1
        return hits, color

    def peek_color(self, line):
        """只检测命中与显示色，不累计计数（渲染期高频调用用，不污染告警计数）"""
        text = (line or "").lower()
        hits = [(p, c) for p, c in self._rules if p.lower() in text]
        if not hits:
            return [], None
        return [p for p, _ in hits], hits[0][1]

    def reset_count(self):
        """清零累计命中次数（新一轮测试前重置，界面上的清零入口）"""
        self.count = 0
