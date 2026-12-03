"""Conservative intent gate for starting a *new* detail workbook, before ordinary authorization."""
import re


# Bound work on user-controlled text and never decide on a truncated prefix.
MAX_INTENT_CHARS = 12000
QUOTED = re.compile(
    r'```[\s\S]*?(?:```|$)|(?m:^\s*>[^\n]*)|'
    r'"[^"\n]*(?:"|$)|“[^”]*(?:”|$)|「[^」]*(?:」|$)|『[^』]*(?:』|$)|'
    r'‘[^’]*(?:’|$)|(?<![\w])\x27[^\x27\n]*(?:\x27|$)|`[^`\n]*(?:`|$)'
)
FILE = r"(?:excel|xlsx|电子表格|表格文件|工作簿)"
CN_ACTION = rf"(?:导出|下载|(?:生成|创建|做|制作|整理成|存为|保存为|给我|发我|发给我).{{0,20}}?{FILE})"
EN_FILE = r"(?:excel|xlsx|spreadsheet|workbook)"
# Mask common noun phrases only for the negation check. An unrecognized “别”
# stays negative wherever the speaker puts it, including “这次别导出”.
NOMINAL = re.compile(
    r"类别|级别|区别|识别|鉴别|辨别|判别|甄别|个别|分别|差别|性别|组别|派别|别名|别称|"
    r"(?:已|被)(?:取消|暂缓|停止)(?:的)?(?=订单|单据|合同|设备|记录)"
)
NEGATIVE = re.compile(
    rf"(?:不(?:要|用|必|想|打算|需要|允许|希望)|无需|禁止|别|暂缓|取消|停止|先不|勿|不能)"
    rf"[^。！？；;，,\n]{{0,28}}?(?:导出|下载|附件|{FILE})|"
    rf"\b(?:do\s+not|don[’']t|never|without|no\s+need\s+to|avoid|stop|cancel)\b"
    rf"[^.!?;\n]{{0,60}}?\b(?:export(?:ing)?|download(?:ing)?|attachment|{EN_FILE})\b", re.I)
META = re.compile(
    r"(?:为什么|为何|怎么|如何|怎样|是否支持|能否支持|能不能教|举例|举个例|例如|示例|用法|操作步骤|"
    r"在哪里|在哪[里儿]?|去哪[里儿]?|有(?:什么|哪些)|是什么|是什么意思|会不会|是否会|能不能教|是否启用|"
    r"(?:导出|下载)(?:失败|报错|记录|历史|说明|教程|功能|按钮))|"
    r"\b(?:how(?:\s+(?:can|do|does|to|should))?|why|where|what(?:'s|\s+is)?|tutorial|"
    r"example|sample\s+(?:prompt|command)|export\s+(?:limit|history|button|error))\b", re.I)
OLD_FILE = re.compile(
    r"(?:上次|上回|上一个|先前|之前|昨天|刚才|已经|曾经)[^。！？；,，\n]{0,18}(?:导出|生成|下载)(?:过|好|完|了)?的|"
    r"(?:下载|打开|找|发我|发给我)(?:一下)?(?:上次|现有|原来|之前|刚才|已有)(?:的)?(?:excel|xlsx|附件|文件|工作簿)|"
    r"\b(?:previously\s+exported|already\s+(?:exported|generated)|"
    r"(?:last|previous|existing|earlier)\s+(?:export|file|workbook|spreadsheet))\b", re.I)
SUMMARY_ONLY = re.compile(
    r"只(?:想|需|要|看|显示|告诉我)(?:要|看|知道)?(?:汇总|总数|总额|合计|数量)|"
    r"(?:仅|仅需)(?:给我|显示)?(?:汇总|总数|总额|合计)|\b(?:only\s+(?:the\s+)?(?:summary|totals?|count)|summary\s+only)\b", re.I)
CN_SCOPE = r"(?:请(?:你|您)?|麻烦(?:你|您)?|劳烦|能不能|能否|可不可以|可以|能|帮(?:我|忙)|替我|为我|我(?:想要|想|需要|要)|再|直接|先|现在|给我)"
CN_PREFIX = rf"^(?:{CN_SCOPE}\s*)*"
CN_IMPERATIVE = re.compile(CN_PREFIX + rf"(?:把|将)[^。！？；，,\n]{{1,120}}?{CN_ACTION}|"
                           + CN_PREFIX + rf"{CN_ACTION}", re.I)
# A compact noun-first request also appears naturally, e.g. “采购订单导出为 Excel”.
CN_OUTPUT = re.compile(
    r"^(?!(?:请|我|你|教|解释|列出|查询|查看|讨论|说明|如果|假如|有人))"
    r"[\u3400-\u9fff\w（）()、 /-]{1,65}导出(?:成|为|到|至)\s*(?:一个|一份)?\s*(?:excel|xlsx|电子表格)"
    r"(?:文件)?\s*[。！!]?\s*$", re.I)
EN_COMMAND = re.compile(
    rf"^(?:(?:please|kindly)\s+)?(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?|"
    rf"i(?:'d|\s+would)\s+like\s+(?:you\s+)?to\s+|i\s+(?:want|need)\s+you\s+to\s+)?"
    rf"(?:(?:export|download)\s+(?!an?\s+(?:example|sample)\b)\S|"
    rf"(?:create|make|generate|save|send|give|produce|prepare|provide)\s+.{{0,100}}\b{EN_FILE}\b)", re.I)
PAST_CHINESE = re.compile(r"(?:导出|下载)(?:的|过|完了|好了|后|时|功能|失败|状态|次数|权限|问题)")
TRAILING_FRAGMENT = re.compile(r"(?:\.\.\.|…|[：:]|(?:导出|下载|生成)(?:为|成|到|至))\s*[。？！!?]?\s*$")


def requested_file(text):
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_INTENT_CHARS:
        return False
    if (TRAILING_FRAGMENT.search(text) or text.count("```") % 2
            or any(text.count(left) != text.count(right) for left,right in (("“","”"),("「","」"),("『","』")))):
        return False
    if re.search(r'(?:文件|按钮|表格)的(?:权限|用途|设置|限制|步骤)',text):
        return False
    if re.search(r"\b(?:instead of|rather than)\s+(?:exporting|downloading)\b",text,re.I):
        return False
    # Keep a placeholder so a quoted dataset name remains a valid operand,
    # while a quoted action can never trigger the export.
    text = QUOTED.sub(" 资料 ", text).strip()
    if not text or NEGATIVE.search(NOMINAL.sub("资料",text)) or any(pattern.search(text) for pattern in (META, OLD_FILE, SUMMARY_ONLY)):
        return False
    if re.search(r"(?:导出|下载)[^。！？;\n]{0,12}汇总(?:表|结果|数据)?[。！？!?.\s]*$", text) and "明细" not in text:
        return False
    for part in re.split(r"[。！!；;，,\n]+", text):
        part = part.strip()
        if not part or PAST_CHINESE.search(part):
            continue
        if EN_COMMAND.search(part) or CN_OUTPUT.search(part):
            return True
        match = CN_IMPERATIVE.search(part)
        if match:
            # “可以导出吗” asks about capability. Direct “请导出” is an imperative;
            # a request without a selected scope still has to pass tool approval.
            trailing = part[match.end():].strip(" \t。！？!?")
            if trailing in {"吗", "么", "不", "呢", "了", "的"}:
                continue
            return True
    return False
