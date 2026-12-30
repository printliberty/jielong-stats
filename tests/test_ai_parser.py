# -*- coding: utf-8 -*-
import json
import unittest
from unittest import mock

import ai_parser

PRODUCTS = [
    {"id": 1, "name": "纯手工肉丝辣椒酱", "order_unit": "份", "price": 27, "spec": "3瓶", "aliases": ["辣椒酱"]},
    {"id": 2, "name": "粑粑柑", "order_unit": "份", "price": 20, "spec": "8斤", "aliases": ["耙耙柑"]},
    {"id": 3, "name": "打手瓜子", "order_unit": "份", "price": 24, "spec": "3斤", "aliases": ["瓜子"]},
    {"id": 4, "name": "微微残虾仁", "order_unit": "份", "price": 48, "spec": "1盒", "aliases": ["虾仁"]},
    {"id": 5, "name": "荆家大锅饼", "order_unit": "个", "price": 8, "spec": "1个", "aliases": ["锅饼"]},
]

CONFIG = {
    "api_key": "test-key",
    "base_url": "https://example.invalid",
    "model": "deepseek-flash",
    "timeout": 30.0,
    "max_tokens": 2000,
    "configured": True,
}


class AIParserTests(unittest.TestCase):
    def test_ai_response_normalization(self):
        payload = {
            "lines": [
                {
                    "line_no": 1,
                    "person": "张三",
                    "raw": "1. 张三 虾仁2份锅饼1",
                    "order_text": "虾仁2份锅饼1",
                    "items": [
                        {"product_id": 4, "matched_text": "虾仁", "qty": 2, "unit": "份", "needs_review": False, "note": ""},
                        {"product_id": 5, "matched_text": "锅饼", "qty": 1, "unit": "个", "needs_review": False, "note": ""},
                    ],
                    "warnings": [],
                },
                {
                    "line_no": 2,
                    "person": "李四",
                    "raw": "2. 李四 没听过的商品2盒",
                    "order_text": "没听过的商品2盒",
                    "items": [
                        {"product_id": None, "product_name": "没听过的商品", "matched_text": "没听过的商品", "qty": "2", "unit": "盒", "needs_review": True, "note": ""},
                    ],
                    "warnings": [],
                },
                {
                    "line_no": 3,
                    "person": "王五",
                    "raw": "3. 王五 虾仁2瓶",
                    "order_text": "虾仁2瓶",
                    "items": [
                        {"product_id": "4", "matched_text": "虾仁", "qty": 2, "unit": "瓶", "needs_review": False, "note": ""},
                    ],
                    "warnings": [],
                },
                {
                    "line_no": 4,
                    "person": "赵六",
                    "raw": "4. 赵六 虾仁2份改成3份",
                    "order_text": "虾仁2份改成3份",
                    "items": [],
                    "warnings": ["疑似改单，请人工确认"],
                },
            ]
        }
        calls = []

        def fake_call(messages, config):
            calls.append((messages, config))
            return json.dumps(payload, ensure_ascii=False), {"total_tokens": 123}

        result = ai_parser.parse_chain_ai_safe("raw text", PRODUCTS, CONFIG, call_api=fake_call)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["parser"], "ai")
        self.assertEqual(result["status"], "review")
        # 第1条示例订单被移除，不计入 lines 和 stats
        self.assertTrue(result["first_line_excluded"])
        self.assertEqual(result["excluded_first_line"]["person"], "张三")
        self.assertEqual(result["stats"]["line_count"], 3)
        self.assertEqual(result["stats"]["item_count"], 2)
        self.assertEqual(result["ai_usage"], {"total_tokens": 123})
        self.assertEqual(result["lines"][0]["line_no"], 2)
        unknown = result["lines"][0]["items"][0]
        self.assertIsNone(unknown["product_id"])
        self.assertTrue(unknown["needs_review"])
        self.assertEqual(unknown["qty"], 2)
        unit_mismatch = result["lines"][1]["items"][0]
        self.assertFalse(unit_mismatch["needs_review"])
        self.assertNotIn("单位", unit_mismatch["note"])
        correction = result["lines"][2]
        self.assertEqual(correction["items"], [])
        self.assertEqual(correction["status"], "error")
        self.assertTrue(any("改单" in warning for warning in correction["warnings"]))

    def test_product_name_similarity_rules(self):
        self.assertTrue(ai_parser.product_name_is_close("瓜子", "打手瓜子"))
        self.assertTrue(ai_parser.product_name_is_close("虾仁", "微微残虾仁"))
        self.assertTrue(ai_parser.product_name_is_close("粑粑干", "粑粑柑"))
        self.assertTrue(ai_parser.product_name_is_close("耙耙柑", "粑粑柑"))
        self.assertTrue(ai_parser.product_name_is_close("橙子", "纽荷尔脐橙"))
        self.assertTrue(ai_parser.product_name_is_close("花生原味", "原味花生"))
        self.assertTrue(ai_parser.product_name_is_close("吓仁", "虾仁"))
        self.assertFalse(ai_parser.product_name_is_close("牛肉", "打手瓜子"))
        self.assertFalse(ai_parser.product_name_is_close("锅饼", "蒜香花生"))
        self.assertFalse(ai_parser.product_name_is_close("虾", "微微残虾仁"))

    def test_supplement_mode_keeps_first_order_line(self):
        payload = {
            "lines": [
                {
                    "line_no": 1,
                    "person": "张三",
                    "raw": "1. 张三 虾仁2份",
                    "order_text": "虾仁2份",
                    "items": [
                        {"product_id": 4, "matched_text": "虾仁", "qty": 2, "unit": "份", "needs_review": False, "note": ""},
                    ],
                    "warnings": [],
                },
                {
                    "line_no": 2,
                    "person": "李四",
                    "raw": "2. 李四 锅饼1个",
                    "order_text": "锅饼1个",
                    "items": [
                        {"product_id": 5, "matched_text": "锅饼", "qty": 1, "unit": "个", "needs_review": False, "note": ""},
                    ],
                    "warnings": [],
                },
            ]
        }
        result = ai_parser.parse_chain_ai_safe(
            "raw", PRODUCTS, CONFIG,
            call_api=lambda messages, config: (json.dumps(payload, ensure_ascii=False), {"total_tokens": 1}),
            remove_first_line=False,
        )
        self.assertEqual(result["stats"]["line_count"], 2)
        self.assertEqual(result["stats"]["item_count"], 2)
        self.assertNotIn("first_line_excluded", result)
        self.assertEqual(result["lines"][0]["person"], "张三")

    def test_prompt_uses_official_names_without_aliases(self):
        messages = ai_parser._build_messages("raw", PRODUCTS)
        self.assertNotIn('"aliases"', messages[1]["content"])
        self.assertIn("纯手工肉丝辣椒酱", messages[1]["content"])

    def test_far_product_name_is_not_counted_and_is_flagged(self):
        payload = {
            "lines": [
                {
                    "line_no": 1,
                    "person": "群主示例",
                    "raw": "1. 群主示例 虾仁1份",
                    "order_text": "虾仁1份",
                    "items": [
                        {"product_id": 4, "matched_text": "虾仁", "qty": 1, "unit": "份", "needs_review": False, "note": ""},
                    ],
                    "warnings": [],
                },
                {
                    "line_no": 2,
                    "person": "张三",
                    "raw": "2. 张三 牛肉2份",
                    "order_text": "牛肉2份",
                    "items": [
                        {
                            "product_id": 4,
                            "product_name": "微微残虾仁",
                            "matched_text": "牛肉",
                            "qty": 2,
                            "unit": "份",
                            "needs_review": False,
                            "note": "",
                        },
                    ],
                    "warnings": [],
                },
            ]
        }
        result = ai_parser.parse_chain_ai_safe(
            "raw", PRODUCTS, CONFIG,
            call_api=lambda messages, config: (json.dumps(payload, ensure_ascii=False), {"total_tokens": 1}),
        )
        self.assertEqual(len(result["lines"]), 1)
        line = result["lines"][0]
        item = line["items"][0]
        self.assertIsNone(item["product_id"])
        self.assertEqual(item["product_name"], "牛肉")
        self.assertTrue(item["needs_review"])
        self.assertIn("差异较大", item["note"])
        self.assertIn("未计入统计", item["note"])
        self.assertTrue(any("差异较大" in warning for warning in line["warnings"]))
        self.assertEqual(line["status"], "review")
        self.assertEqual(result["status"], "review")
        # 仍保留在解析明细里用于提示，但 product_id 为空，汇总不会计入。
        self.assertEqual(result["stats"]["item_count"], 1)

    def test_apply_product_name_guard_rechecks_existing_result(self):
        parsed = {
            "lines": [
                {
                    "line_no": 1,
                    "person": "张三",
                    "raw": "1. 张三 牛肉2份",
                    "order_text": "牛肉2份",
                    "items": [
                        {
                            "product_id": 3,
                            "product_name": "打手瓜子",
                            "matched_text": "牛肉",
                            "qty": 2,
                            "unit": "份",
                            "confidence": "ai",
                            "needs_review": False,
                            "note": "",
                        },
                    ],
                    "warnings": [],
                    "status": "ok",
                },
            ],
            "issues": [],
            "stats": {"line_count": 1, "item_count": 1, "reported_people": 1},
            "status": "ok",
        }
        self.assertTrue(ai_parser.apply_product_name_guard(parsed, PRODUCTS))
        item = parsed["lines"][0]["items"][0]
        self.assertIsNone(item["product_id"])
        self.assertEqual(item["product_name"], "牛肉")
        self.assertEqual(item["qty"], 2)
        self.assertTrue(item["needs_review"])
        self.assertIn("差异较大", item["note"])
        self.assertEqual(parsed["lines"][0]["status"], "review")
        self.assertEqual(parsed["status"], "review")
        self.assertTrue(any("差异较大" in issue["message"] for issue in parsed["issues"]))
        # 再次检查已经不会重复修改
        self.assertFalse(ai_parser.apply_product_name_guard(parsed, PRODUCTS))

    def test_first_line_only_chain_is_flagged_after_removal(self):
        payload = {
            "lines": [
                {
                    "line_no": 1,
                    "person": "群主示例",
                    "raw": "1. 群主示例 虾仁1份",
                    "order_text": "虾仁1份",
                    "items": [
                        {"product_id": 4, "matched_text": "虾仁", "qty": 1, "unit": "份", "needs_review": False, "note": ""},
                    ],
                    "warnings": [],
                }
            ]
        }
        result = ai_parser.parse_chain_ai_safe(
            "raw", PRODUCTS, CONFIG,
            call_api=lambda messages, config: (json.dumps(payload, ensure_ascii=False), {"total_tokens": 1}),
        )
        self.assertEqual(result["lines"], [])
        self.assertEqual(result["status"], "review")
        self.assertEqual(result["excluded_first_line"]["person"], "群主示例")
        self.assertIn("没有剩余订单", result["issues"][0]["message"])
        self.assertEqual(result["stats"]["line_count"], 0)
        self.assertEqual(result["stats"]["item_count"], 0)

    def test_missing_key_returns_error_without_calling_api(self):
        calls = []

        def fake_call(messages, config):
            calls.append(1)
            return "", {}

        result = ai_parser.parse_chain_ai_safe(
            "1. 张三 虾仁1份", PRODUCTS,
            {**CONFIG, "api_key": "", "configured": False},
            call_api=fake_call,
        )
        self.assertEqual(calls, [])
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["parser"], "ai")
        self.assertIn("API Key 未配置", result["issues"][0]["message"])

    def test_invalid_json_retries_then_returns_error(self):
        calls = []

        def fake_call(messages, config):
            calls.append(1)
            return "这不是 JSON", {}

        with mock.patch("ai_parser.time.sleep"):
            result = ai_parser.parse_chain_ai_safe("1. 张三 虾仁1份", PRODUCTS, CONFIG, call_api=fake_call)
        self.assertEqual(len(calls), 2)
        self.assertEqual(result["status"], "error")
        self.assertIn("不是合法 JSON", result["issues"][0]["message"])

    def test_call_deepseek_payload_disables_thinking_and_requests_json(self):
        captured = {}

        class FakeResponse:
            status_code = 200
            text = ""

            def json(self):
                return {
                    "choices": [{"message": {"content": '{"lines":[]}'}, "finish_reason": "stop"}],
                    "usage": {"total_tokens": 10},
                }

        def fake_post(url, headers, json, timeout):
            captured["url"] = url
            captured["headers"] = headers
            captured["body"] = json
            captured["timeout"] = timeout
            return FakeResponse()

        with mock.patch("ai_parser.requests.post", side_effect=fake_post):
            content, usage = ai_parser.call_deepseek(
                [{"role": "user", "content": "return json"}], CONFIG
            )
        self.assertEqual(captured["url"], "https://example.invalid/chat/completions")
        self.assertEqual(captured["headers"]["Authorization"], "Bearer test-key")
        self.assertEqual(captured["body"]["model"], "deepseek-flash")
        self.assertEqual(captured["body"]["response_format"], {"type": "json_object"})
        self.assertEqual(captured["body"]["thinking"], {"type": "disabled"})
        self.assertIn("json", captured["body"]["messages"][0]["content"])
        self.assertEqual(content, '{"lines":[]}')
        self.assertEqual(usage, {"total_tokens": 10})

    def test_unit_issue_prompts_are_removed_without_losing_other_notes(self):
        result = {
            "lines": [
                {
                    "line_no": 2,
                    "person": "张三",
                    "raw": "2. 张三 虾仁2瓶 粑粑柑1份",
                    "order_text": "虾仁2瓶 粑粑柑1份",
                    "items": [
                        {
                            "product_id": 4,
                            "product_name": "微微残虾仁",
                            "matched_text": "虾仁",
                            "qty": 2,
                            "unit": "瓶",
                            "needs_review": True,
                            "note": "单位“瓶”与商品默认单位“份”不一致",
                        },
                        {
                            "product_id": 2,
                            "product_name": "粑粑柑",
                            "matched_text": "粑粑柑",
                            "qty": 1,
                            "unit": "份",
                            "needs_review": True,
                            "note": "数量异常偏大，请核对；原文未写单位，按商品下单单位“份”处理",
                        },
                    ],
                    "warnings": [
                        "“微微残虾仁”2瓶：单位“瓶”与商品默认单位“份”不一致",
                        "“粑粑柑”1份：数量异常偏大，请核对；原文未写单位，按商品下单单位“份”处理",
                        "原文未写单位，已按商品下单单位处理",
                    ],
                }
            ],
            "issues": [
                {
                    "line_no": 2,
                    "message": "张三：“微微残虾仁”2瓶：单位“瓶”与商品默认单位“份”不一致",
                    "severity": "warn",
                }
            ],
            "stats": {"line_count": 1, "item_count": 2, "reported_people": 1},
            "status": "review",
        }
        changed = ai_parser.strip_unit_issues(result)
        self.assertTrue(changed)
        items = result["lines"][0]["items"]
        self.assertFalse(items[0]["needs_review"])
        self.assertEqual(items[0]["note"], "")
        self.assertTrue(items[1]["needs_review"])
        self.assertEqual(items[1]["note"], "数量异常偏大，请核对")
        self.assertEqual(
            result["lines"][0]["warnings"],
            [
                "“粑粑柑”1份：数量异常偏大，请核对",
            ],
        )
        self.assertNotIn("单位", json.dumps(result, ensure_ascii=False))
        self.assertEqual(result["status"], "review")

    def test_public_config_never_exposes_key(self):
        public = ai_parser.public_ai_config(CONFIG)
        self.assertTrue(public["configured"])
        self.assertNotIn("api_key", public)


if __name__ == "__main__":
    unittest.main()
