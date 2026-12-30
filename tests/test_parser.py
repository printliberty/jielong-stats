# -*- coding: utf-8 -*-
import unittest

from parser import parse_chain


PRODUCTS = [
    {"id": 1, "name": "纯手工肉丝辣椒酱", "order_unit": "份", "aliases": ["辣椒酱", "肉丝辣椒酱"]},
    {"id": 2, "name": "粑粑柑", "order_unit": "份", "aliases": ["耙耙柑"]},
    {"id": 3, "name": "打手瓜子", "order_unit": "份", "aliases": ["瓜子"]},
    {"id": 4, "name": "微微残虾仁", "order_unit": "份", "aliases": ["虾仁"]},
    {"id": 5, "name": "荆家大锅饼", "order_unit": "个", "aliases": ["锅饼"]},
]

SAMPLE = """#接龙
[庆祝]示例团购第十二期优惠购产品[庆祝][庆祝]

1️⃣ 纯手工肉丝辣椒酱:
⛵会员价:27元/3瓶

2️⃣粑粑柑:
⛵会员价:20元/8斤

3️⃣打手瓜子:
⛵会员价:24元/3斤

4️⃣微微残虾仁
干净漂亮，炒菜、包水饺均可，经济又实惠
⛵会员价:48元/1盒（3斤左右）

5️⃣荆家大锅饼
⛵会员价:8元/个

[礼物]本次接龙到周日上午12点，大约周一送货，请大家按需接龙！

1. 示例成员A:瓜子1份，辣椒酱1份，虾仁1份，粑粑柑1份，锅饼1个
2. 示例成员B 虾仁一份
3. 示例成员C 虾仁一份。
4. 示例成员D 虾仁2份瓜子一份粑粑干1份
5. 示例成员E 耙耙柑一份  打手瓜子一份 虾仁一份
6. 示例成员F 虾仁一份
7. 示例成员G  虾仁一份
8. 示例成员H 锅饼2
"""


def totals(result):
    output = {}
    for line in result["lines"]:
        for item in line["items"]:
            output[item["product_name"]] = output.get(item["product_name"], 0) + item["qty"]
    return output


class SampleParserTests(unittest.TestCase):
    def test_sample_totals(self):
        result = parse_chain(SAMPLE, PRODUCTS)
        self.assertEqual(result["stats"]["line_count"], 8)
        self.assertEqual(result["stats"]["item_count"], 16)
        self.assertEqual(result["stats"]["reported_people"], 8)
        self.assertEqual(
            totals(result),
            {"打手瓜子": 3, "纯手工肉丝辣椒酱": 1, "微微残虾仁": 8, "粑粑柑": 3, "荆家大锅饼": 3},
        )
        self.assertEqual(result["status"], "review")
        # “粑粑干”按相似字匹配，必须进入待核对，而不是静默当成精确匹配。
        self.assertEqual(result["lines"][3]["person"], "示例成员D")
        baba = [item for item in result["lines"][3]["items"] if item["product_name"] == "粑粑柑"][0]
        self.assertTrue(baba["needs_review"])
        self.assertEqual(baba["qty"], 1)

    def test_names_and_colons(self):
        result = parse_chain(SAMPLE, PRODUCTS)
        self.assertEqual(result["lines"][0]["person"], "示例成员A")
        self.assertEqual(result["lines"][1]["person"], "示例成员B")
        self.assertEqual(result["lines"][2]["person"], "示例成员C")
        self.assertEqual(result["lines"][5]["person"], "示例成员F")
        self.assertEqual(result["lines"][7]["person"], "示例成员H")
        self.assertEqual(result["lines"][7]["items"][0]["qty"], 2)
        self.assertEqual(result["lines"][7]["items"][0]["unit"], "个")


class GeneralParserTests(unittest.TestCase):
    def test_quantity_before_product_and_no_colon(self):
        result = parse_chain("1. 张三 2份虾仁 1份瓜子\n2. 李四 要3份锅饼", PRODUCTS)
        self.assertEqual(result["lines"][0]["person"], "张三")
        first = {item["product_name"]: item["qty"] for item in result["lines"][0]["items"]}
        self.assertEqual(first, {"微微残虾仁": 2, "打手瓜子": 1})
        # 单位与默认单位不一致不再作为待核对提示。
        item = result["lines"][1]["items"][0]
        self.assertEqual(item["qty"], 3)
        self.assertFalse(item["needs_review"])
        self.assertNotIn("单位", item["note"])

    def test_missing_quantity_centers_one_and_reviews(self):
        result = parse_chain("1. 张三 虾仁\n2. 李四 锅饼", PRODUCTS)
        items = [line["items"][0] for line in result["lines"]]
        self.assertEqual([item["qty"] for item in items], [1, 1])
        self.assertTrue(all(item["needs_review"] for item in items))

    def test_each_pattern(self):
        result = parse_chain("1. 张三 虾仁、瓜子各2份", PRODUCTS)
        items = result["lines"][0]["items"]
        self.assertEqual({item["product_name"]: item["qty"] for item in items}, {"微微残虾仁": 2, "打手瓜子": 2})
        self.assertTrue(any(item["needs_review"] for item in items))

    def test_fuzzy_only_line(self):
        result = parse_chain("1. 张三 粑粑干1份", PRODUCTS)
        self.assertEqual(result["lines"][0]["person"], "张三")
        item = result["lines"][0]["items"][0]
        self.assertEqual(item["product_name"], "粑粑柑")
        self.assertTrue(item["needs_review"])
        self.assertIn("粑粑干", item["note"])

    def test_unknown_product_becomes_error_line(self):
        result = parse_chain("1. 张三 虾仁2份\n2. 李四 苹果2个", PRODUCTS)
        self.assertEqual(result["lines"][1]["status"], "error")
        self.assertEqual(len(result["lines"][1]["items"]), 0)
        self.assertEqual(result["status"], "review")

    def test_correction_line_is_not_counted(self):
        result = parse_chain("1. 张三 虾仁1份\n2. 李四 虾仁1份改成2份", PRODUCTS)
        self.assertEqual(len(result["lines"][0]["items"]), 1)
        self.assertEqual(len(result["lines"][1]["items"]), 0)
        self.assertTrue(any("改单" in warning or "取消" in warning for warning in result["lines"][1]["warnings"]))

    def test_header_numbered_products_not_parsed_as_orders(self):
        result = parse_chain(
            "1. 虾仁\n会员价48元/份\n2. 锅饼\n\n1. 张三 虾仁2份\n2. 李四 锅饼3",
            PRODUCTS,
        )
        self.assertEqual(result["stats"]["line_count"], 2)
        self.assertEqual(result["lines"][0]["person"], "张三")
        self.assertEqual(result["lines"][1]["person"], "李四")

    def test_no_numbered_lines(self):
        result = parse_chain("张三 虾仁2份\n李四 锅饼1", PRODUCTS)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["lines"], [])

    def test_half_quantity(self):
        result = parse_chain("1. 张三 虾仁半份", PRODUCTS)
        self.assertEqual(result["lines"][0]["items"][0]["qty"], 0.5)


if __name__ == "__main__":
    unittest.main()
