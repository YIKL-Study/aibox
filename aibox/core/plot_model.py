"""实时曲线数据模型（批12 功能①）

提取规则为正则表达式：捕获组即通道（命名组用组名，未命名组依次 ch1/ch2…），
一行多个捕获组一次产出多个通道数据点。每通道环形保留最近 MAX_POINTS 点，
纯逻辑无 Qt 依赖，便于单元测试与复用。
"""
import re
from collections import OrderedDict, deque


class PlotModel:
    """曲线数据模型：正则提取 RX 行数值 → 多通道时间序列（点数有界）"""

    MAX_POINTS = 500  # 每通道保留的最近点数上限

    def __init__(self):
        self._pattern_text = ""
        self._regex = None
        self.channels = OrderedDict()  # 通道名 → deque(maxlen=MAX_POINTS)

    @property
    def pattern_text(self):
        """当前提取规则文本（未设置时为空串）"""
        return self._pattern_text

    def set_pattern(self, pattern):
        """设置提取规则（正则）：编译失败抛 ValueError 且保持原状态不变

        规则变更后通道结构重建：旧通道与旧数据不再复用，避免新旧语义混淆。
        """
        if pattern == self._pattern_text:
            return
        try:
            regex = re.compile(pattern) if pattern else None
        except re.error as e:
            raise ValueError("非法正则规则: %s" % e) from None
        self._pattern_text = pattern
        self._regex = regex
        # 重新按序构建通道名：命名组用组名，未命名组用 chN
        self.channels = OrderedDict()
        if regex is None:
            return
        for i in range(1, regex.groups + 1):
            name = self._group_name(regex, i)
            self.channels[name] = deque(maxlen=self.MAX_POINTS)

    @staticmethod
    def _group_name(regex, index):
        """取正则第 index 个捕获组的通道名：命名组名，否则 chN"""
        for name, idx in regex.groupindex.items():
            if idx == index:
                return name
        return "ch%d" % index

    def feed_line(self, text):
        """喂入一行 RX 文本：命中规则时各捕获组转为 float 追加通道

        返回本行提取出的数值列表；未命中 / 捕获组非数值时返回 []（不抛异常）。
        """
        if self._regex is None:
            return []
        m = self._regex.search(text)
        if m is None:
            return []
        values = []
        for g in m.groups():
            try:
                values.append(float(g))
            except (TypeError, ValueError):
                return []  # 任一组非数值：整行视为非数据行，不产生残缺点
        for name, v in zip(self.channels, values):
            self.channels[name].append(v)
        return values

    def clear(self):
        """清空全部通道数据（规则与通道结构保持不变）"""
        for d in self.channels.values():
            d.clear()
