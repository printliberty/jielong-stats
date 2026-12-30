# -*- coding: utf-8 -*-
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from openpyxl import load_workbook

# app.py 在导入时会创建 module-level app；测试时必须让它使用临时库，
# 避免运行测试时触发真实 data/app.db 的初始化或数据迁移。
os.environ["JIELONG_DB"] = str(Path(tempfile.gettempdir()) / "jielong-test-import.db")
from app import create_app  # noqa: E402
from ai_parser import exclude_first_order_line  # noqa: E402
from parser import parse_chain  # noqa: E402


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.app = create_app(self.db_path)
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        # API 流程测试用规则解析器作为 DeepSeek 的测试替身，避免测试消耗真实 API 额度；
        # 同时套用生产规则：第 1 条示例订单不计入统计。
        def parse_like_production(raw, products, *, remove_first_line=True):
            parsed = parse_chain(raw, products)
            return exclude_first_order_line(parsed) if remove_first_line else parsed

        self.ai_parse_patch = mock.patch(
            "app.parse_chain_for_storage",
            side_effect=parse_like_production,
        )
        self.ai_parse_patch.start()
        self.addCleanup(self.ai_parse_patch.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def state(self):
        response = self.client.get("/api/admin/state")
        self.assertEqual(response.status_code, 200)
        return response.get_json()["state"]

    def test_seed_state_and_sample_totals(self):
        state = self.state()
        self.assertEqual(state["campaign"]["name"], "示例团购第十二期优惠购")
        self.assertEqual(state["stats"]["branch_total"], 3)
        self.assertEqual(state["stats"]["chain_total"], 4)
        self.assertEqual(state["stats"]["pending_chains"], 1)
        self.assertEqual(state["summary"]["totals"], [1.0, 3.0, 3.0, 8.0, 3.0])
        self.assertEqual(state["summary"]["grand_amount"], 567.0)
        self.assertIn("configured", state["ai"])
        self.assertIn("model", state["ai"])
        self.assertNotIn("api_key", state["ai"])
        product_totals = {item["name"]: item for item in state["summary"]["product_totals"]}
        self.assertEqual(product_totals["微微残虾仁"]["qty"], 8.0)
        self.assertEqual(product_totals["微微残虾仁"]["unit"], "份")
        self.assertEqual(product_totals["微微残虾仁"]["branch_count"], 3)
        self.assertEqual(product_totals["微微残虾仁"]["item_count"], 7)
        self.assertEqual(product_totals["微微残虾仁"]["amount"], 384.0)
        self.assertEqual(product_totals["荆家大锅饼"]["qty"], 3.0)
        self.assertEqual(product_totals["荆家大锅饼"]["branch_count"], 2)
        self.assertEqual(product_totals["纯手工肉丝辣椒酱"]["amount"], 27.0)
        branch_a = next(branch for branch in state["branches"] if branch["name"] == "示例支局A")
        self.assertEqual(branch_a["chain_count"], 2)
        self.assertEqual(branch_a["complete"], True)
        self.assertEqual(branch_a["all_chain_count"], 2)
        self.assertTrue(all("all_chain_count" in branch for branch in state["branches"]))

    def test_branch_add_rename_delete(self):
        response = self.client.post("/api/admin/branches", json={"name": "测试支局"})
        self.assertEqual(response.status_code, 200)
        branch = response.get_json()["branch"]
        self.assertRegex(branch["token"], r"^[0-9a-f]{10}$")
        # 名称唯一
        response = self.client.post("/api/admin/branches", json={"name": "测试支局"})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.get_json()["code"], "branch_exists")
        # 改名后 token 会重新生成，二维码也随之改变
        old_token = branch["token"]
        response = self.client.patch(f"/api/admin/branches/{branch['id']}", json={"name": "测试支局改名"})
        self.assertEqual(response.status_code, 200)
        renamed = response.get_json()["branch"]
        self.assertTrue(renamed["token_changed"])
        self.assertNotEqual(renamed["token"], old_token)
        self.assertRegex(renamed["token"], r"^[0-9a-f]{10}$")
        # 名称没有变化时，token 不变
        response = self.client.patch(f"/api/admin/branches/{branch['id']}", json={"name": "测试支局改名"})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.get_json()["branch"]["token_changed"])
        self.assertEqual(response.get_json()["branch"]["token"], renamed["token"])
        # 有接龙的支局不能删除
        state = self.state()
        token_a = next(b for b in state["branches"] if b["name"] == "示例支局A")["token"]
        response = self.client.delete(
            f"/api/admin/branches/{next(b for b in state['branches'] if b['name'] == '示例支局A')['id']}"
        )
        self.assertEqual(response.status_code, 409)
        # 空支局可以删除
        response = self.client.delete(f"/api/admin/branches/{branch['id']}")
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(token_a)

    def test_branch_qr_code_is_stable_and_unique(self):
        state = self.state()
        branch_a = next(branch for branch in state["branches"] if branch["name"] == "示例支局A")
        branch_b = next(branch for branch in state["branches"] if branch["name"] == "示例支局B")
        headers = {"Host": "jielong.example.com"}
        response_a1 = self.client.get(
            f"/api/admin/branches/{branch_a['id']}/qr.png", headers=headers
        )
        response_a2 = self.client.get(
            f"/api/admin/branches/{branch_a['id']}/qr.png", headers=headers
        )
        response_b = self.client.get(
            f"/api/admin/branches/{branch_b['id']}/qr.png", headers=headers
        )
        self.assertEqual(response_a1.status_code, 200)
        self.assertEqual(response_a1.mimetype, "image/png")
        self.assertTrue(response_a1.data.startswith(b"\x89PNG\r\n\x1a\n"))
        # 同一支局重复生成完全相同；不同支局二维码不同
        self.assertEqual(response_a1.data, response_a2.data)
        self.assertNotEqual(response_a1.data, response_b.data)
        # 需要时可以作为附件下载
        download = self.client.get(
            f"/api/admin/branches/{branch_a['id']}/qr.png?download=1", headers=headers
        )
        self.assertEqual(download.status_code, 200)
        self.assertIn("attachment", download.headers.get("Content-Disposition", ""))
        # 改名会换 token，旧链接和旧二维码失效，新二维码不同
        old_token = branch_b["token"]
        renamed = self.client.patch(
            f"/api/admin/branches/{branch_b['id']}", json={"name": "示例支局B改名"}
        )
        self.assertEqual(renamed.status_code, 200)
        self.assertNotEqual(renamed.get_json()["branch"]["token"], old_token)
        response_b_renamed = self.client.get(
            f"/api/admin/branches/{branch_b['id']}/qr.png", headers=headers
        )
        self.assertNotEqual(response_b_renamed.data, response_b.data)
        self.assertEqual(self.client.get(f"/api/submit/{old_token}").status_code, 404)

    def test_seed_chains_remove_first_example_order(self):
        state = self.state()
        self.assertEqual(len(state["chains"]), 4)
        for chain in state["chains"]:
            parsed = chain["parsed"]
            self.assertTrue(parsed.get("first_line_excluded"))
            self.assertEqual(parsed.get("excluded_first_line", {}).get("person"), "群主（示例）")
            self.assertNotIn(
                "群主（示例）",
                [line.get("person") for line in parsed.get("lines", [])],
            )
        # 演示数据在示例首条前面加了一条示例，移除后仍保持原来的统计结果
        self.assertEqual(state["summary"]["totals"], [1.0, 3.0, 3.0, 8.0, 3.0])
        self.assertEqual(state["summary"]["grand_amount"], 567.0)

    def test_share_base_url_resolution(self):
        # 不是本机地址时，直接使用当前请求域名
        response = self.client.get(
            "/api/admin/state", headers={"Host": "jielong.example.com"}
        )
        self.assertEqual(response.get_json()["state"]["share_base_url"], "http://jielong.example.com")
        # 在本机打开时，自动换成本机局域网 IP + 端口
        with mock.patch("app.detect_lan_ip", return_value="192.168.1.50"):
            response = self.client.get(
                "/api/admin/state", headers={"Host": "127.0.0.1:8000"}
            )
        self.assertEqual(response.get_json()["state"]["share_base_url"], "http://192.168.1.50:8000")
        # 环境变量可覆盖，适合端口转发/隧道/公网域名
        with mock.patch.dict(os.environ, {"JIELONG_PUBLIC_BASE_URL": "https://jielong.example.com/"}):
            response = self.client.get("/api/admin/state")
        self.assertEqual(response.get_json()["state"]["share_base_url"], "https://jielong.example.com")

    def test_branch_reorder(self):
        state = self.state()
        original_ids = [int(branch["id"]) for branch in state["branches"]]
        reversed_ids = list(reversed(original_ids))
        original_names = [branch["name"] for branch in state["branches"]]
        expected_names = list(reversed(original_names))
        response = self.client.post(
            "/api/admin/branches/reorder", json={"branch_ids": reversed_ids}
        )
        self.assertEqual(response.status_code, 200)
        after = self.state()
        self.assertEqual([int(branch["id"]) for branch in after["branches"]], reversed_ids)
        self.assertEqual([row["branch_name"] for row in after["summary"]["rows"]], expected_names)
        # 接龙记录也按新的支局顺序分组
        chain_branch_sequence = []
        for chain in after["chains"]:
            if not chain_branch_sequence or chain_branch_sequence[-1] != chain["branch_name"]:
                chain_branch_sequence.append(chain["branch_name"])
        self.assertEqual(chain_branch_sequence, expected_names)
        # 新支局追加到最后
        response = self.client.post("/api/admin/branches", json={"name": "排序新支局"})
        self.assertEqual(response.status_code, 200)
        after = self.state()
        self.assertEqual(after["branches"][-1]["name"], "排序新支局")
        # 顺序不完整或重复时拒绝
        response = self.client.post(
            "/api/admin/branches/reorder", json={"branch_ids": reversed_ids}
        )
        self.assertEqual(response.status_code, 400)
        response = self.client.post(
            "/api/admin/branches/reorder", json={"branch_ids": [original_ids[0], original_ids[0]]}
        )
        self.assertEqual(response.status_code, 400)

    def test_submit_chain_update_duplicate_and_complete(self):
        state = self.state()
        branch = next(b for b in state["branches"] if b["name"] == "示例支局A")
        token = branch["token"]
        response = self.client.get(f"/api/submit/{token}")
        self.assertEqual(response.status_code, 200)
        initial = response.get_json()["state"]
        self.assertEqual(initial["is_complete"], True)
        # 填报页应拿到本支局的商品合计和金额
        branch_totals = {item["name"]: item for item in initial["product_totals"]}
        self.assertEqual(branch_totals["纯手工肉丝辣椒酱"]["qty"], 1.0)
        self.assertEqual(branch_totals["纯手工肉丝辣椒酱"]["amount"], 27.0)
        self.assertEqual(branch_totals["粑粑柑"]["qty"], 2.0)
        self.assertEqual(branch_totals["微微残虾仁"]["qty"], 5.0)
        self.assertEqual(branch_totals["微微残虾仁"]["amount"], 240.0)
        self.assertEqual(initial["total_amount"], 363.0)
        self.assertEqual(initial["included_chain_count"], 2)
        self.assertEqual(initial["pending_chain_count"], 1)
        self.assertEqual(initial["pricing_complete"], True)

        raw = "1. 示例 虾仁1份\n2. 测试人 虾仁2份锅饼1\n3. 测试人二 辣椒酱2份"
        response = self.client.post(
            f"/api/submit/{token}/chains",
            json={"label": "客户群A3", "raw_text": raw},
        )
        self.assertEqual(response.status_code, 200, response.get_json())
        chain = response.get_json()["chain"]
        self.assertEqual(chain["item_count"], 3)
        self.assertEqual(chain["parse_status"], "ok")
        self.assertEqual(chain["parsed"]["excluded_first_line"]["person"], "示例")
        # 新提交会使已交齐状态失效
        state = self.state()
        self.assertEqual(next(b for b in state["branches"] if b["name"] == "示例支局A")["complete"], False)
        self.assertEqual(state["summary"]["totals"], [3.0, 3.0, 3.0, 10.0, 4.0])
        branch_state = self.client.get(f"/api/submit/{token}").get_json()["state"]
        branch_totals = {item["name"]: item for item in branch_state["product_totals"]}
        self.assertEqual(branch_totals["微微残虾仁"]["qty"], 7.0)
        self.assertEqual(branch_totals["微微残虾仁"]["amount"], 336.0)
        self.assertEqual(branch_totals["纯手工肉丝辣椒酱"]["qty"], 3.0)
        self.assertEqual(branch_state["total_amount"], 521.0)
        self.assertEqual(branch_state["included_chain_count"], 3)

        # 完全相同内容再次新增应要求确认
        response = self.client.post(
            f"/api/submit/{token}/chains",
            json={"label": "客户群A4", "raw_text": raw},
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.get_json()["code"], "duplicate_content")
        # 确认后允许作为另一条接龙强制保存
        response = self.client.post(
            f"/api/submit/{token}/chains",
            json={"label": "客户群A4", "raw_text": raw, "force": True},
        )
        self.assertEqual(response.status_code, 200)
        state = self.state()
        duplicate_chain = [c for c in state["chains"] if c["label"] == "客户群A4"][0]
        self.assertTrue(duplicate_chain["duplicate_alert"])

        # 同名接龙不允许再次新增
        response = self.client.post(
            f"/api/submit/{token}/chains",
            json={"label": "客户群A4", "raw_text": raw + "\n3. 另外 锅饼1", "force": True},
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.get_json()["code"], "label_exists")

        # 更新原接龙会生成新版本，并且仍只需一个 chain 记录
        response = self.client.post(
            f"/api/submit/{token}/chains",
            json={"label": "客户群A3", "raw_text": "1. 示例 虾仁1份\n2. 测试人 虾仁3份锅饼1", "chain_id": chain["id"]},
        )
        self.assertEqual(response.status_code, 200, response.get_json())
        updated = response.get_json()["chain"]
        self.assertEqual(updated["version"], 2)
        self.assertEqual(updated["item_count"], 2)

        # 状态不合法
        response = self.client.post(f"/api/submit/{token}/complete", json={"complete": True})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["is_complete"])
        response = self.client.post(f"/api/submit/{token}/complete", json={"complete": False})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.get_json()["is_complete"])

    def test_admin_supplement_counts_first_line_and_reopens_branch(self):
        state = self.state()
        branch = next(b for b in state["branches"] if b["name"] == "示例支局A")
        self.assertTrue(branch["complete"])
        response = self.client.post(
            "/api/admin/chains/supplement",
            json={
                "branch_id": branch["id"],
                "label": "管理员补充测试",
                "raw_text": "1. 测试补单 虾仁2份\n2. 测试补单二 锅饼1个",
            },
        )
        self.assertEqual(response.status_code, 200, response.get_json())
        payload = response.get_json()
        chain = payload["chain"]
        self.assertEqual(chain["entry_type"], "supplement")
        self.assertEqual(chain["item_count"], 2)
        self.assertEqual(chain["parse_status"], "ok")
        self.assertEqual(payload["message"], "补充订单已添加，支局已恢复为未交齐")
        # 第1条也计入；支局已恢复为未交齐
        state = self.state()
        self.assertEqual(state["summary"]["totals"], [1.0, 3.0, 3.0, 10.0, 4.0])
        self.assertEqual(state["summary"]["grand_amount"], 671.0)
        branch_after = next(b for b in state["branches"] if b["id"] == branch["id"])
        self.assertFalse(branch_after["complete"])
        saved = next(c for c in state["chains"] if c["id"] == chain["id"])
        self.assertEqual(saved["entry_type"], "supplement")
        # 支局端可以看到补充订单，但不能修改或删除
        branch_state = self.client.get(f"/api/submit/{branch['token']}").get_json()["state"]
        self.assertTrue(any(c["entry_type"] == "supplement" for c in branch_state["chains"]))
        response = self.client.post(
            f"/api/submit/{branch['token']}/chains",
            json={"chain_id": chain["id"], "label": saved["label"], "raw_text": saved["raw_text"]},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.get_json()["code"], "supplement_admin_only")
        response = self.client.delete(f"/api/submit/{branch['token']}/chains/{chain['id']}")
        self.assertEqual(response.status_code, 403)
        # 管理员重新解析全部接龙时，补充订单的第1条仍然保留
        response = self.client.post("/api/admin/reparse")
        self.assertEqual(response.status_code, 200)
        state = self.state()
        saved = next(c for c in state["chains"] if c["id"] == chain["id"])
        self.assertEqual(saved["item_count"], 2)
        self.assertEqual(saved["entry_type"], "supplement")

    def test_ai_failure_keeps_raw_chain_and_marks_error(self):
        state = self.state()
        branch = next(b for b in state["branches"] if b["name"] == "示例支局B")
        error_result = {
            "lines": [],
            "issues": [{"line_no": None, "message": "AI 识别失败：模拟接口错误", "severity": "error"}],
            "stats": {"line_count": 0, "item_count": 0, "reported_people": 0},
            "status": "error",
            "parser": "ai",
        }
        with mock.patch("app.parse_chain_for_storage", return_value=error_result):
            response = self.client.post(
                f"/api/submit/{branch['token']}/chains",
                json={"label": "AI失败测试", "raw_text": "1. 张三 虾仁1份"},
            )
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["chain"]["parse_status"], "error")
        self.assertIn("AI 识别失败", payload["message"])
        # 原文仍然保存，管理员之后可以重试；但它不会进入汇总。
        after = self.state()
        saved = next(chain for chain in after["chains"] if chain["label"] == "AI失败测试")
        self.assertEqual(saved["raw_text"], "1. 张三 虾仁1份")
        self.assertEqual(saved["parse_status"], "error")
        self.assertEqual(saved["parsed"]["parser"], "ai")
        self.assertEqual(after["summary"]["totals"], [1.0, 3.0, 3.0, 8.0, 3.0])

    def test_empty_branch_cannot_complete_without_chain(self):
        response = self.client.post("/api/admin/branches", json={"name": "空支局"})
        token = response.get_json()["branch"]["token"]
        response = self.client.post(f"/api/submit/{token}/complete", json={"complete": True})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["code"], "no_chains")

    def test_closed_campaign_blocks_submit(self):
        state = self.state()
        branch = next(b for b in state["branches"] if b["name"] == "示例支局A")
        self.client.patch(
            f"/api/admin/campaigns/{state['campaign']['id']}",
            json={"status": "closed"},
        )
        response = self.client.post(
            f"/api/submit/{branch['token']}/chains",
            json={"label": "客户群X", "raw_text": "1. 张三 虾仁1份"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.get_json()["code"], "campaign_closed")
        # 关闭后仍可查看
        response = self.client.get(f"/api/submit/{branch['token']}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["state"]["campaign"]["status"], "closed")

    def test_admin_chain_review_and_include(self):
        state = self.state()
        pending = [chain for chain in state["chains"] if chain["pending"]][0]
        response = self.client.patch(
            f"/api/admin/chains/{pending['id']}", json={"review_status": "reviewed"}
        )
        self.assertEqual(response.status_code, 200)
        state = self.state()
        self.assertEqual(state["stats"]["pending_chains"], 0)
        response = self.client.patch(
            f"/api/admin/chains/{pending['id']}", json={"included": 0}
        )
        self.assertEqual(response.status_code, 200)
        state = self.state()
        # A2 被移出汇总后，虾仁数量从 8 降到 6，对应金额减少 140 元。
        self.assertEqual(state["summary"]["totals"][3], 6.0)
        self.assertLess(state["summary"]["grand_amount"], 567.0)
        # 支局填报页的合计只统计“计入汇总”的接龙
        branch_a = next(b for b in state["branches"] if b["name"] == "示例支局A")
        branch_state = self.client.get(f"/api/submit/{branch_a['token']}").get_json()["state"]
        self.assertEqual(branch_state["included_chain_count"], 1)
        self.assertEqual(branch_state["total_amount"], 223.0)
        # 恢复
        self.client.patch(f"/api/admin/chains/{pending['id']}", json={"included": 1})
        self.client.patch(f"/api/admin/chains/{pending['id']}", json={"review_status": "auto"})

    def test_admin_edit_raw_and_reparse(self):
        state = self.state()
        chain = next(c for c in state["chains"] if c["label"] == "客户群A2")
        response = self.client.patch(
            f"/api/admin/chains/{chain['id']}",
            json={"raw_text": "1. 示例 虾仁1份\n2. 示例成员D 虾仁2份瓜子一份粑粑柑1份"},
        )
        self.assertEqual(response.status_code, 200)
        state = self.state()
        edited = next(c for c in state["chains"] if c["id"] == chain["id"])
        self.assertEqual(edited["version"], 2)
        self.assertEqual(edited["parse_status"], "ok")
        self.assertEqual(state["stats"]["pending_chains"], 0)
        # 编辑原文会重置交齐状态
        branch_a = next(b for b in state["branches"] if b["name"] == "示例支局A")
        self.assertEqual(branch_a["complete"], False)

    def test_admin_edit_pending_line_reparse_only_that_line(self):
        state = self.state()
        chain = next(c for c in state["chains"] if c["label"] == "客户群A2")
        self.assertTrue(chain["pending"])
        self.assertEqual(len(chain["parsed"]["lines"]), 1)

        response = self.client.patch(
            f"/api/admin/chains/{chain['id']}/lines/0",
            json={"raw": "2. 示例成员D 虾仁2份瓜子1份粑粑柑1份"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["message"], "该条订单已重新匹配")

        state = self.state()
        edited = next(c for c in state["chains"] if c["id"] == chain["id"])
        self.assertEqual(edited["version"], 2)
        self.assertEqual(edited["parse_status"], "ok")
        self.assertFalse(edited["pending"])
        self.assertIn("2. 示例成员D 虾仁2份瓜子1份粑粑柑1份", edited["raw_text"])
        self.assertIn("1. 群主（示例） 虾仁1份", edited["raw_text"])
        self.assertEqual(len(edited["parsed"]["lines"]), 1)
        self.assertEqual(edited["parsed"]["lines"][0]["person"], "示例成员D")
        branch_a = next(b for b in state["branches"] if b["name"] == "示例支局A")
        self.assertFalse(branch_a["complete"])

    def test_admin_edit_line_rejects_invalid_index_and_multiple_lines(self):
        state = self.state()
        chain = next(c for c in state["chains"] if c["label"] == "客户群A2")
        response = self.client.patch(
            f"/api/admin/chains/{chain['id']}/lines/99",
            json={"raw": "2. 示例成员D 虾仁2份"},
        )
        self.assertEqual(response.status_code, 404)
        response = self.client.patch(
            f"/api/admin/chains/{chain['id']}/lines/0",
            json={"raw": "2. 示例成员D 虾仁2份\n3. 李四 虾仁1份"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["code"], "line_must_be_single")

    def test_products_bulk_add_update_delete_and_reparse(self):
        state = self.state()
        products = state["products"]
        payload = [
            {
                "id": p["id"], "name": p["name"], "order_unit": p["order_unit"],
                "price": p["price"], "spec": p["spec"], "aliases": p["aliases"],
            }
            for p in products
        ]
        # 重名商品拒绝
        duplicate_payload = payload + [{
            "name": "打手瓜子", "order_unit": "份", "price": 1, "spec": "", "aliases": [],
        }]
        response = self.client.post("/api/admin/products/bulk", json={"products": duplicate_payload})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["code"], "duplicate_product_name")

        # 新增一个商品
        response = self.client.post("/api/admin/products/bulk", json={"products": payload + [{
            "name": "测试新品", "order_unit": "盒", "price": 12.5, "spec": "1盒", "aliases": "新品，测试品",
        }]})
        self.assertEqual(response.status_code, 200)
        state = self.state()
        new_product = [p for p in state["products"] if p["name"] == "测试新品"][0]
        self.assertEqual(new_product["aliases"], ["新品", "测试品"])
        # 未使用的商品可以删除
        response = self.client.delete(f"/api/admin/products/{new_product['id']}")
        self.assertEqual(response.status_code, 200)
        # 已使用的商品不能删除
        used_product = next(p for p in state["products"] if p["name"] == "微微残虾仁")
        response = self.client.delete(f"/api/admin/products/{used_product['id']}")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.get_json()["code"], "product_in_use")

        # 修改别名并重新解析
        state = self.state()
        payload = [
            {
                "id": p["id"], "name": p["name"], "order_unit": p["order_unit"],
                "price": p["price"], "spec": p["spec"],
                "aliases": (p["aliases"] + ["粑粑干"]) if p["name"] == "粑粑柑" else p["aliases"],
            }
            for p in state["products"]
        ]
        response = self.client.post("/api/admin/products/bulk", json={"products": payload})
        self.assertEqual(response.status_code, 200)
        response = self.client.post("/api/admin/reparse")
        self.assertEqual(response.status_code, 200)
        state = self.state()
        self.assertEqual(state["stats"]["pending_chains"], 0)
        self.assertEqual(state["summary"]["totals"], [1.0, 3.0, 3.0, 8.0, 3.0])

    def test_campaign_create_resets_products_and_switch(self):
        state = self.state()
        old_id = state["campaign"]["id"]
        old_products = len(state["products"])
        response = self.client.post(
            "/api/admin/campaigns",
            json={"name": "示例团购第十三期优惠购", "deadline": "下周日 12:00"},
        )
        self.assertEqual(response.status_code, 200)
        new_id = response.get_json()["campaign_id"]
        state = self.state()
        self.assertEqual(state["campaign"]["name"], "示例团购第十三期优惠购")
        # 新一期商品设置重置为空，不会复制上一期商品
        self.assertEqual(state["products"], [])
        self.assertEqual(state["summary"]["product_totals"], [])
        self.assertEqual(state["stats"]["chain_total"], 0)
        self.assertEqual(state["summary"]["rows"][0]["chain_count"], 0)
        # 旧活动的商品仍保留
        response = self.client.post(f"/api/admin/campaigns/{old_id}/activate")
        self.assertEqual(response.status_code, 200)
        state = self.state()
        self.assertEqual(state["campaign"]["id"], old_id)
        self.assertEqual(len(state["products"]), old_products)
        self.assertEqual(state["stats"]["chain_total"], 4)

    def test_export_xlsx(self):
        response = self.client.get("/export.xlsx")
        self.assertEqual(response.status_code, 200)
        workbook = load_workbook(io.BytesIO(response.data), read_only=True)
        self.assertEqual(
            workbook.sheetnames,
            ["支局汇总", "商品合计", "支局分群汇总", "订单明细", "接龙台账", "说明"],
        )
        summary = workbook["支局汇总"]
        rows = list(summary.iter_rows(values_only=True))
        # 第4行是表头，第5行开始是支局数据。
        header = rows[3]
        self.assertEqual(header[0], "支局")
        self.assertIn("合计金额（元）", header)
        self.assertEqual(rows[4][0], "示例支局A")
        self.assertEqual(rows[4][1:6], (1.0, 2.0, 2.0, 5.0, 1.0))
        self.assertEqual(rows[-2][0], "合计")
        self.assertEqual(rows[-1][0], "商品金额")
        self.assertGreater(rows[-1][-1], 0)
        self.assertEqual(rows[-1][-1], 567.0)
        # 商品合计表：每个商品的合计数量、支局数和金额
        product_sheet = workbook["商品合计"]
        product_rows = list(product_sheet.iter_rows(values_only=True))
        self.assertEqual(product_rows[3], ("商品", "下单单位", "合计数量", "购买支局数", "订单项次", "参考金额（元）"))
        product_by_name = {row[0]: row for row in product_rows[4:-1]}
        self.assertEqual(product_by_name["微微残虾仁"][2:], (8.0, 3, 7, 384.0))
        self.assertEqual(product_by_name["荆家大锅饼"][2:], (3.0, 2, 2, 24.0))
        self.assertEqual(product_rows[-1][0], "合计")
        self.assertEqual(product_rows[-1][-1], 567.0)
        # 确保没有凭空生成的“提交人”列
        self.assertNotIn("提交人", [cell.value for row in workbook["接龙台账"].iter_rows(min_row=4, max_row=4) for cell in row])

    def test_invalid_token(self):
        response = self.client.get("/api/submit/not-a-real-token")
        self.assertEqual(response.status_code, 404)
        response = self.client.get("/submit/not-a-real-token")
        self.assertEqual(response.status_code, 404)

    def test_healthz(self):
        response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"ok": True, "status": "ok"})

    def test_production_empty_seed(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with mock.patch.dict(os.environ, {
            "JIELONG_SEED_DEMO": "0",
            "JIELONG_INITIAL_CAMPAIGN": "正式采购活动",
        }):
            application = create_app(Path(tmp.name) / "empty.db")
        client = application.test_client()
        state = client.get("/api/admin/state").get_json()["state"]
        self.assertEqual(state["campaign"]["name"], "正式采购活动")
        self.assertEqual(state["branches"], [])
        self.assertEqual(state["products"], [])
        self.assertEqual(state["chains"], [])
        self.assertEqual(state["summary"]["product_totals"], [])

    def test_optional_admin_password(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with mock.patch.dict(os.environ, {
            "JIELONG_ADMIN_PASSWORD": "correct horse battery staple",
            "JIELONG_SECRET_KEY": "test-secret",
        }):
            application = create_app(Path(tmp.name) / "auth.db")
        application.config["TESTING"] = True
        client = application.test_client()
        # 未登录时管理 API 返回 401，管理页跳转到登录页。
        self.assertEqual(client.get("/api/admin/state").status_code, 401)
        response = client.get("/admin")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])
        # 错误口令不登录。
        response = client.post("/login", data={"password": "wrong", "next": "/admin"})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(client.get("/api/admin/state").status_code, 401)
        # 正确口令登录后可访问。
        response = client.post("/login", data={
            "password": "correct horse battery staple", "next": "/admin",
        })
        self.assertEqual(response.status_code, 302)
        response = client.get("/api/admin/state")
        self.assertEqual(response.status_code, 200)
        token = response.get_json()["state"]["branches"][0]["token"]
        # 退出后再次被拦截。
        client.get("/logout")
        self.assertEqual(client.get("/api/admin/state").status_code, 401)
        # 支局填报链接仍可直接访问，不需要管理员登录。
        response = client.get(f"/api/submit/{token}")
        self.assertEqual(response.status_code, 200)
        response = client.get(f"/submit/{token}")
        self.assertEqual(response.status_code, 200)


if __name__ == "__main__":
    unittest.main()
