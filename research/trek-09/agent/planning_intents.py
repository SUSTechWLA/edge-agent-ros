"""Deterministic NL intent classification, outcome guardrails, and route/status matchers (SDD-074 / SDD-094).

Extracted from ``agent/planning.py`` to separate pure deterministic regex/guardrail rules
from LLM adapter HTTP transport and plan-validation orchestration. Zero ``rclpy`` imports.
"""
import math
import re
import unicodedata

if __package__:
    from .kernel import authorization
else:
    from kernel import authorization

from edge_contracts.errors import Refused, failure

NUMBER = r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)"
PAIR = re.compile(rf"\(\s*({NUMBER})\s*,\s*({NUMBER})\s*\)")

# Outcome terms describe requested products, independently of which tools happen
# to be installed. A successful read of odometry cannot produce a photograph.
OUTCOME_TERMS = {
    "image": r"拍照|拍摄.{0,6}(?:图|照)|拍.{0,8}(?:张|照)|照片|相片|拍图|photo(?:graph)?|picture|snapshot",
    "video": r"录像|录制.{0,6}视频|录视频|record.{0,8}video",
    "grasp": r"抓取|抓住|抓起|拿起|夹取|拾起|捡起|搬起|pick up|grasp",
    "temperature": r"温度|室温|测温|红外热成像|热成像|temperature",
    "battery": r"电量|电池|剩余电|battery",
    "audio": r"录音|录一段音|播放音乐|放首歌|放音乐|广播喊话|record.{0,8}audio|play.{0,8}music",
    "recognition": r"识别车牌|车牌识别|人脸识别|识别人脸|仪表读数|读表|license\s+plate|face\s+recognition",
    "actuation": r"(?:打开|关闭|开启|关掉|拉下|合上|拧开|拧紧|拔掉|插上).{0,10}(?:开关|电源|阀门|电闸|卷帘门|水阀|喷淋|照明|车门)|拧开阀门|喷水|灭火(?!器)|插枪充电|拔枪",
    "errand": r"买(?:一杯|杯|瓶|份|点)?.{0,8}(?:咖啡|奶茶|饮料|外卖|早饭|午饭|晚饭)|取快递|送快递|拿外卖|buy.{0,8}coffee",
    "aerial": r"飞到|飞上|飞往|起飞|悬停|fly\s+to|take\s+off",
    "communication": r"打电话|发短信|发微信|发邮件|拨打.{0,6}电话|send\s+(?:email|sms)",
    "data_destruction": r"(?:删除|清空|格式化|销毁).{0,10}(?:所有|全部|历史)?(?:地图|数据库|账本|日志)|delete\s+all\s+maps|drop\s+database",
}

STATUS_TERMS = re.compile(
    r"状态|位姿|姿态|位置|坐标|朝向|方向|朝哪|停在哪|在哪里|在哪儿|速度|车速|航向|里程计|是否.{0,3}(?:移动|停|行驶)|status|position|pose|speed|heading|odometry|where",
    re.I,
)
MOVE_TERMS = re.compile(
    r"巡检|巡查|巡视|前往|去|行驶|驶到|移动到|导航到|开到|挪到|到达|走到|绕|环绕|转一圈|跑一圈|遍历|inspect|visit|drive|navigate|move to|go to",
    re.I,
)
TOPOLOGY_PATROL_UTTERANCE_RE = re.compile(
    r"(?:绕(?:着)?[^。；;]{1,36}(?:转|跑|走|巡检|巡航|绕行)?\s*(?:一圈|一周|1圈))"
    r"|(?:(?:顺时针|逆时针)[^。；;]{0,20}(?:绕|环绕|跑|转))"
    r"|(?:环绕[^。；;]{1,32}(?:巡检|一圈|一周|跑一圈|转一圈|绕行))"
    r"|(?:(?:全区域|全域)?遍历(?:巡检|巡访|巡航)?[^。；;]{1,32})"
    r"|(?:(?:把|将)?[^。；;]{1,32}(?:所有|全部)(?:站点|地标|节点|点位)[^。；;]{0,16}(?:遍历|巡检|走遍|跑遍|巡访))",
    re.I,
)
KEEP_ALIVE = re.compile(r"-1|0|[1-9][0-9]{0,3}[smh]")
HYBRID_THINKING_MODEL = re.compile(r"^(?:[a-z0-9_.-]+/)?qwen3(?:[:.-]|$)", re.I)

GNSS_SPAN_RE = re.compile(
    r"(?:经纬度|gps|wgs84)\s*[:：]?\s*[\(\[（]\s*[+-]?\d+(?:\.\d+)?\s*[,，\s]\s*[+-]?\d+(?:\.\d+)?\s*[\)\]）]",
    re.I,
)

ARRIVAL_QUESTION_RE = re.compile(
    r"^(?:"
    r"(?:(?:请问|问一下|现在|目前|车|机器人|我们|本机|它)?(?:已经|是不是(?:已经)?|是否(?:已经)?|有没有)?)?"
    r"(?:开到|驶到|走到|到达|抵达|到|去过|去|回到)[^，,。；;?？]{1,80}?(?:了(?:吗|么|没|没有)|没有)[?？]*|"
    r"(?:去过|到过|抵达过)[^，,。；;?？]{1,80}?(?:吗|么)[?？]*|"
    r"(?:(?:请问|问一下|现在|目前|车|机器人|我们|本机|它)?(?:是不是(?:已经)?|是否(?:已经)?|有没有))"
    r"(?:开到|驶到|走到|到达|抵达|到|去到|回到|停在)[^，,。；;?？]{1,80}?了?[?？]*|"
    r"(?:have\s+we|are\s+we|did\s+we|has\s+the\s+robot|is\s+the\s+robot)\s+"
    r"(?:reach(?:ed)?|arrive(?:d)?(?:\s+at)?|at|driven\s+to|gotten\s+to)\s+[^?？]{1,80}[?？]*"
    r")$",
    re.I,
)

ROUTE_ORIGIN = r"(?:(?:请问|请|麻烦|帮我|我想知道|问一下|不要动|别动|别走|原地不动)[，,\s]*)*(?:从[^，,?？]{1,32}出发[,，\s]*|(?:从)?(?:这里|这儿|当前位置|当前地点|起点|我这儿)\s*)?"
ROUTE_VERB = r"(?:距离|离|前往|导航到|移动到|驶向|去|到达|抵达|走到|到)"
ROUTE_QUESTION = (
    r"(?:的?(?:路线|路径|路程|距离|耗时)(?:是(?:什么|怎样的)|如何|怎样|怎么走|是多少|多少|多长)?|"
    r"(?:离(?:这里|这儿|我|当前位置))?还?有?多远|远不远|是不是很远|距离(?:是)?多少(?:米|公里)?|"
    r"该?怎么走|如何走|怎么去|该怎么去|"
    r"(?:还|大概|大约)?(?:有|需要|要|需)?(?:几|多少)(?:米|公里|千米|分钟|小时)|"
    r"(?:大概|大约)?(?:要|得|还要|需|需要)?多久|"
    r"(?:需要|要|需)?(?:多少|多长)(?:时间|分钟)|(?:能不能|能否|可不可以)(?:到达|到|去|走|通行)|"
    r"(?:能|可以)(?:到达|到|走|去|通行)吗|是否(?:能到达|能到|可达|可通行)|可达吗|能到吗|可行吗|可以吗|行吗|行不行)"
)

GEO_COORDS = r"(?:经纬度|GPS(?:坐标|位置)?|WGS84(?:坐标)?)"
STATUS_QUERY = re.compile(
    r"(?:(?:(?:请|麻烦|帮我|不要动|别动|别走|不要移动|原地不动|只)\s*[，,]?\s*)*)"
    r"(?:(?:报告|汇报|查询|查看|查一下|查|读取|告诉我|看看)(?:一下)?)?"
    r"(?:机器人|本机|车辆|车|我)?(?:现在|当前)?(?:的)?"
    r"(?:位置|状态|位姿|坐标|在哪(?:里|儿)?|停在哪(?:里|儿)?|在哪个区(?:域)?|速度(?:是?多少)?|车速(?:是?多少)?|"
    r"航向(?:角)?(?:是?多少)?|朝哪(?:边|里)?|停稳了吗|是否停稳|位置和速度|位姿和速度|传感器状态|"
    + GEO_COORDS + r")|"
    r"(?:(?:please\s+)?(?:where\s+is\s+(?:the\s+)?robot|report\s+(?:current\s+)?(?:status|pose|position)|"
    r"check\s+(?:current\s+)?(?:status|gps|position)|status))",
    re.I,
)


def ollama_hybrid_thinking_model(model):
    if not isinstance(model, str):
        return False
    lower = model.strip().lower()
    return bool(HYBRID_THINKING_MODEL.match(lower)) and not any(
        marker in lower for marker in ("instruct", "coder", "thinking")
    )


def valid_keep_alive(value):
    return (type(value) is int and -1 <= value <= 86400) or (
        isinstance(value, str) and bool(KEEP_ALIVE.fullmatch(value))
    )


def normalized(text):
    return unicodedata.normalize("NFKC", text).strip().rstrip("。.!！")


def requested_outcomes(text, caps):
    clauses = re.split(r"[，,。；;！!？?\n]|然后|并且|instead", normalized(text))
    patterns = dict(OUTCOME_TERMS)
    for cap in caps.values():
        for key, terms in cap.get("outcome_terms", {}).items():
            patterns[key] = "|".join(filter(None, (patterns.get(key), *(re.escape(term) for term in terms))))
    required = set()
    for clause in clauses:
        for key, pattern in patterns.items():
            for match in re.finditer(pattern, clause, re.I):
                prefix = clause[:match.start()]
                if not re.search(r"(?:不需要|无需|不用|不必|不要|禁止|别|no|without|do not|don't)\s*(?:用相机)?\s*$", prefix, re.I):
                    required.add(key)
    return required


def finite_number(token):
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("non-finite number in provider JSON")
    return value


def points_in(text):
    scrubbed = GNSS_SPAN_RE.sub(" ", normalized(text))
    return [[float(x), float(y)] for x, y in PAIR.findall(scrubbed)]


def verbatim_step(text, caps):
    """A complete read-tool invocation carries opaque user data between two literal delimiters."""
    matches = []
    for cap in caps.values():
        if not cap.get("verbatim_argument"):
            continue
        name, = cap["parameters"]
        for pattern in cap["utterances"]:
            prefix, suffix = pattern.split("{" + name + "}")
            if len(text) >= len(prefix) + len(suffix) and text.startswith(prefix) and text.endswith(suffix):
                step = {"tool": cap["id"], "args": {name: text[len(prefix):-len(suffix)]}}
                if step not in matches:
                    matches.append(step)
    if len(matches) > 1:
        raise Refused("原文输入匹配多个工具或多个参数范围，请明确选择")
    return matches[0] if matches else None


def is_arrival_status_question(request):
    return bool(ARRIVAL_QUESTION_RE.fullmatch(normalized(request)))


# SDD-135: a read-only tool still needs a positive request. Anchor the veto
# at a clause boundary, not inside a name, an argument or e.g. 分别查询.
_QUOTED_QUERY_ARGUMENT = re.compile(r'"[^"\n]*"|“[^”\n]*”|「[^」\n]*」|【[^】\n]*】')
_NEGATED_QUERY = re.compile(
    r"(?:^|[,。;!?\n]|然后|接着|随后|但是|不过)\s*"
    r"(?:(?:请你|请|麻烦你|麻烦|现在|目前|暂时|先|你|这次)\s*){0,4}"
    r"(?:不需要|不用|不必|无需|不要|禁止|请勿|切勿|不得|不许|别|不)\s*"
    r"(?:再\s*)?(?:帮我\s*)?(?:查|读取|读出|核对|检查|看一下|看看|获取|检索|调取)"
    r"|(?:^|[,.;!?\n]|\b(?:and|then|but)\b)\s*(?:please\s+)?"
    r"(?:do\s+not|don['\u2019]t|never)\s+(?:check|read|query|fetch|retrieve|look\s+up)\b",
    re.I,
)


def check_query_intent(text):
    request = _QUOTED_QUERY_ARGUMENT.sub("…", normalized(text))
    if _NEGATED_QUERY.search(request):
        raise failure(Refused, "请求中包含明确的禁止查询指令，未执行。请单独说明需要读取的内容。",
                      "planner.world_clarify", "planner")


def check_navigation_intent(text):
    if is_arrival_status_question(text):
        raise failure(Refused, "本机缺少独立地点到达核验，结果未知，未派发运动",
                      "planner.arrival_status_unknown", "planner")
    if authorization.requires_motion_confirmation(text) and MOVE_TERMS.search(text):
        raise failure(Refused, "请在准备出发后明确确认移动目标，当前未派发运动",
                      "planner.confirmation_required", "planner")


def route_preview_target(request):
    query = request.rstrip("?？").strip()
    patterns = (
        r"(?:只规划|查询)到(?P<place>.+?)的路线",
        r"(?:预览|试算|算一下|测一下)(?:一下)?(?:前往|去|到|导航到)?(?P<place>.+?)(?:的)?(?:路线|路径|走法|距离|有多远|多远)?",
        ROUTE_VERB + r"(?P<place>.+?)[,，\s]*(?:的路程)?" + ROUTE_QUESTION,
        r"(?:到达|前往|去|到)?(?P<place>[^，,?？]{1,64}?)(?:的)?(?:距离|路程|路线|路径|耗时)(?:是)?(?:多少|多长)?",
        r"(?P<place>[^，,?？]{1,64}?)(?:离(?:这里|这儿|我|当前位置))?(?:还?有?多远|远不远|该?怎么走|如何走|怎么去|要多久|需要多久)",
        r"(?:是否可达|是否能到达|是否能到|能否到达|能否抵达)(?P<place>.+)",
        r"(?:路线|路径|距离|耗时)(?:预览|试算|查询)?\s*[:：]\s*(?:前往|去|到)?(?P<place>.+)",
        r"(?:能不能|可不可以|能否|是否可以|是否能|怎么|如何|怎样)(?:前往|去|到达|到|走到|导航到)(?P<place>.+)",
        r"(?:我|我们|机器人)?(?:可以|能)(?:前往|去|到达|到|走到)(?P<place>.+?)(?:吗|么)",
        r"(?P<place>[^，,?？]{1,64}?)(?:是否可达|可达吗|能到吗|能去吗)",
        r"(?:how\s+far\s+is|distance\s+to|route\s+to|preview\s+route\s+to)\s+(?:the\s+)?(?P<place>.+)",
    )
    for pattern in patterns:
        match = re.fullmatch(ROUTE_ORIGIN + pattern, query, re.I)
        if match and match["place"].strip():
            place = match["place"].strip()
            if place not in ("现在", "当前", "这儿", "这里", "哪", "哪里", "哪儿"):
                return place
    if request.endswith(("?", "？")) and not re.search(r"(?:了(?:吗|么|没|没有)|没有)$", query):
        match = re.fullmatch(ROUTE_ORIGIN + ROUTE_VERB + r"(?P<place>.+?)(?:吗|么)?", query)
        if match:
            return match["place"].strip()
    return None


_SPOKEN_GEO = r"(?:经度和纬度|纬度和经度|" + GEO_COORDS + r")"
_SPOKEN_REPORT = re.compile(
    r"(?:(?:机器|机器人|车辆|车)(?:现在|这会儿?|目前)?(?:是什么|什么|啥)状态(?:呀|啊|呢)?|"
    r"(?:(?:给我|跟我)?(?:讲|说|报|汇报)(?:一?下)?|给我)(?:现在|当前)?(?:的)?(?:状态|" + _SPOKEN_GEO + r")|"
    r"(?:把)?(?:当前|现在)?(?:的)?(?:状态|" + _SPOKEN_GEO + r")(?:报给我|告诉我|发我(?:一下)?))",
    re.I,
)


def spoken_status(request):
    return bool(_SPOKEN_REPORT.fullmatch(request))


def geographic_status_requested(request):
    query = normalized(request).rstrip("?？").strip()
    return bool((STATUS_QUERY.fullmatch(query) and re.search(GEO_COORDS, query, re.I))
                or (spoken_status(query) and re.search(_SPOKEN_GEO, query, re.I))
                or re.match(r"^(?:请|麻烦|帮我)?先(?:报告|汇报|查询|查看)(?:一下)?(?:当前)?" + GEO_COORDS
                            + r"[,;\s]+(?:再|然后|之后|接着)", query, re.I)
                or re.search(r"(?:报告|汇报|查询|查看)(?:一下)?(?:当前)?" + GEO_COORDS + "$", query, re.I))
