import pytest

from app.private_export_intent import MAX_INTENT_CHARS, requested_file


@pytest.mark.parametrize("text", [
    "Export the catalogue to Excel, please.", "Could you please export the rows to an Excel file?",
    "Please generate a workbook for these purchase orders.", "I would like you to export this month's orders.",
    "Download the inventory details as XLSX.", "请将本月采购订单导出为 Excel。",
    "能否帮我把目前查到的订单明细导出成 Excel？", "帮我把“采购业务订单”导成表格，给我一份 Excel。",
    "请导出库房在库设备明细", "请生成采购订单的 Excel 文件。", "创建采购明细工作簿",
    "请把上次查询的结果导出成 Excel。", "不需要汇总，直接导出库存明细。",
    "采购订单导出为 Excel", "请导出。", "请下载这些采购明细。",
])
def test_affirmative_detail_export(text):
    assert requested_file(text)


@pytest.mark.parametrize("text", [
    None, {}, "", "查一下本月采购订单", "看看库存还有几个零件？",
    "这份导出文件为什么会失败？","之前导出的 Excel 在哪儿？","我不想下载，先查行数",
    "我不希望导出，展示在这里就好","What is the export limit?","How can I export the report?",
    "Could you explain how to export the rows?","之前有人说过“请导出采购明细”。",
    "例如：请将采购订单导出为 Excel", "请解读下面的示例。\n> Export the catalogue to Excel, please.",
    "```text\n请导出库存数据\n```", "查看库存。\n```请导出这个附件", "请查“下载”功能的日志",
    "请把之前导出的文件发我","Please download the previously exported workbook.",
    "导出的 Excel 打不开。","只需要汇总，不用 Excel。", "请只给我总数，不下载。",
    "导出汇总表", "Please export the summary only.", "可以导出吗？", "导出为…",
    "请帮我把这些订单导出为", "请生成 Excel……", "请导出采购\n但是不要导出",
    "导出以后该如何使用？", "Don't export the list.", "Please give me an example command: export the records.",
    "请导出“采购", "请导出采购\n```附件", "查询报表，导出文件的权限是哪些？",
    "请列出导出到 Excel 的步骤", "导出数据会不会改变权限？", "导出设置是否启用？",
    "请导出采购。"+"资料"*MAX_INTENT_CHARS+"不要导出。",
])
def test_non_requests_and_incomplete_input(text):
    assert not requested_file(text)

@pytest.mark.parametrize("question,expected", [
    ("请把当前账号可见的固定资产类别目录导出为 Excel 附件，只要类别编号和类别名称两列，按类别编号升序，包含全部类别。", True),
    ("请把费用类别、级别和名称导出为 Excel", True),
    ("请把已取消的订单导出为 Excel", True),
    ("请把设备类别导出，先别发给我 Excel", False),
    ("这次别导出为 Excel，先看总数。", False),
    ("帮我把资产类别目录导出为 Excel。", True),
    ("这次取消导出为 Excel，看看总数。", False),
    ("别导出任何目录，先看总数", False),
    ("请先别导出这次的数据", False),
    ("查完总数，还是别导出 Excel", False),
])
def test_nominal_category_and_level_are_not_a_negative_command(question, expected):
    assert requested_file(question) is expected
