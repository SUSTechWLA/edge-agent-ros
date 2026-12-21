"""SDD-182. Explicit site-to-site transfer language. No motion grants."""
import re
import unicodedata

VERSION = "1.0.0"
PROVIDER = "trek.courier"

_NAME = r"[\u3400-\u9fffA-Za-z0-9_-]{1,32}?"
_ORDER = re.compile(
    rf"(?:请)?(?:前往|去|从)({_NAME})(?:取走|取|拿走|拿)({_NAME}),?(?:再)?(?:送到|送至)({_NAME})"
    r"(?:,低电回桩续办)?(?:,最后返回汇报)?[。.]?"
)
_EDIT = re.compile(rf"(?:请)?(?:改送到|改送至)({_NAME})[。.]?")
_UNRESOLVED = re.compile(
    r"禁止|严禁|别|不|未|勿|假如|除非|先|如果|等我|等候|等待|等到|确认|允许|授权|停|取消|"
    r"或|并|然后|再去|检查|扫描|建图|返回|最后|汇报|随后|送到|送至|取|拿|前往|条件|等|开灯|开门|之后|且|若|只要|"
    r"顺便|拍照|撤回|以及|分别|同时|每个|所有|全部|两个|三个|一半|原地|再|待命|"
    r"(?:never|unless|wait|not|stop|if)", re.I
)


def _match(rule, text):
    if isinstance(text, str) and len(text) <= 160:
        result = rule.fullmatch(unicodedata.normalize("NFKC", text.strip()))
        if result and not any(_UNRESOLVED.search(n) for n in result.groups()):
            return result.groups()
    raise ValueError("clarify_transfer")


def parse(text):
    """Parse the entire order. The site must still resolve all names before acting."""
    source, item, destination = _match(_ORDER, text)
    if source == destination:
        raise ValueError("identical_stations")
    return dict(source=source, item=item, destination=destination)


def amendment(text):
    return _match(_EDIT, text)[0]
