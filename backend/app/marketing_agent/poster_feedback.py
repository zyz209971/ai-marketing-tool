"""Translate poster feedback into visual instructions and explicit selling points."""
import re


_POINT_PREFIX = re.compile(r'(?<![^，,；;。\s])卖点[·：:]\s*([^，,；;。！？!?\n]+?)\s*'
                           r'(?=\s*卖点[·：:]|[，,；;。！？!?\n]|$)')
_POSTER_COMMENT = re.compile(r'(?:这|前|上|现在|刚生成).{0,8}(?:海报|图片|张图).{0,8}'
                             r'(?:丑|难看|不好看|不满意|不喜欢|别扭|奇怪|廉价|塑料感|不怎么样)')
_DEFAULT_POINTS = {'就用这些卖点', '就用默认卖点写', '用默认卖点', '默认卖点', '默认'}


def is_poster_comment(text: str) -> bool:
    return bool(_POSTER_COMMENT.search(text))


def clean_poster_points(text: str) -> list[str]:
    """Discard clear poster evaluations from explicit or previously stored copy."""
    return [point for point in map(str.strip, re.split(r'[、；;\n]', text))
            if point and not is_poster_comment(point)]


def parse_poster_points(text: str, options: list[str]) -> list[str] | None:
    """Accept explicit copy or exact suggested choices, never the whole chat reply."""
    explicit = _POINT_PREFIX.findall(text)
    if explicit:
        points = [point for group in explicit for point in clean_poster_points(group)]
        return list(dict.fromkeys(points)) or None

    parts = [part for part in re.split(r'[，,、；;。\s]+', text.strip()) if part]
    if parts and all(part in options for part in parts):
        return list(dict.fromkeys(parts))
    if any(part in _DEFAULT_POINTS for part in parts):
        return ['__default__']
    return None


_BACKGROUND_COLOR = re.compile(
    r'(?:背景|底色)\s*(?:请)?\s*(?:换成|改成|改为|换为|变成|调成|设为|用)\s*'
    r'(?:纯)?(米白|暖白|墨绿|浅绿|深绿|浅蓝|深蓝|淡粉|浅灰|深灰|红|橙|黄|绿|蓝|紫|黑|白|灰)(?:色)?'
)
_VISUAL_RULES = {
    'cup_material': (
        (r'(?:杯身|杯子|瓶身).{0,10}(?:不透明|不(?:要|用|必).{0,5}透明|太透明)', '使用不透明的杯身材质'),
        (r'(?:杯身|杯子|瓶身).{0,10}(?:改|换|用).{0,4}透明', '使用透明的杯身材质'),
    ),
    'text_size': (
        (r'(?:标题|字体|字号|文字).{0,12}(?:大一点|调大|放大|加大|太小)', '适当放大海报主标题的字号'),
        (r'(?:标题|字体|字号|文字).{0,12}(?:小一点|调小|缩小|减小|太大)', '适当缩小海报主标题的字号'),
    ),
    'composition': (
        (r'(?:留白多一点|多留白|太挤|太满)', '扩大留白并增加画面元素之间的间距'),
        (r'(?:简洁一点|简单一点|简约一点|干净一点|太花哨)', '简化画面并减少装饰元素'),
    ),
    'lighting': (
        (r'(?:亮一点|提亮|太暗)', '适当提高画面亮度'),
        (r'(?:暗一点|降低亮度|太亮)', '适当降低画面亮度'),
    ),
}


def visual_poster_edits(text: str) -> dict[str, str]:
    """Return only supported visual changes expressed in application-owned text."""
    edits = {}
    background = _BACKGROUND_COLOR.search(text)
    if background:
        edits['background'] = f'将背景颜色调整为{background[1]}色'
    for field, rules in _VISUAL_RULES.items():
        for pattern, instruction in rules:
            if re.search(pattern, text):
                edits[field] = instruction
                break
    return edits
