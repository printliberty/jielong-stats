# -*- coding: utf-8 -*-
"""微信群接龙订单解析器。

输入：一段接龙文本 + 当前活动的商品配置。
输出：按接龙行、成员、商品、数量组织好的结构化结果，以及需要人工核对的问题。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

# 常见下单单位。数量解析只识别这些单位，商品名本身不会被当作单位。
UNITS = (
    "份", "个", "盒", "瓶", "斤", "袋", "箱", "包", "件", "提", "只", "根",
    "块", "条", "组", "套", "罐", "桶", "把", "串", "对", "支", "枚", "颗",
    "杯", "碗",
)
_UNIT_PATTERN = "|".join(re.escape(u) for u in sorted(UNITS, key=len, reverse=True))
_CN_NUM_CHARS = "零〇一二两三四五六七八九十百半"
_QTY_RE = re.compile(
    rf"(?<![\d.])(?:"
    rf"(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>{_UNIT_PATTERN})?"
    rf"|(?P<cnum>[{_CN_NUM_CHARS}]+)\s*(?P<cunit>{_UNIT_PATTERN})"
    rf")"
)
# 用于判断“商品名后面是否紧跟数量/另一个商品”，帮助从无冒号的句子里切出昵称。
_QTY_AT_START_RE = re.compile(
    rf"^(?:(?:要|来|订|买|拿|各)\s*)?(?:"
    rf"(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>{_UNIT_PATTERN})?"
    rf"|(?P<cnum>[{_CN_NUM_CHARS}]+)\s*(?P<cunit>{_UNIT_PATTERN})"
    rf")"
)
_ORDER_LINE_RE = re.compile(r"^\s*(\d+)\s*(?:[.．](?!\d)|、|\)|）)\s*(.+?)\s*$")
_CORRECTION_RE = re.compile(r"取消|改成|改为|换成|不要了|退订|删除|改单|换单")
_SEPARATOR_CHARS = " \t\r\n:：,，。.；;、-—_~～|"
_TRAILING_QTY_WITH_UNIT_RE = re.compile(
    rf"(?:(?:要|来|订|买|拿|各)\s*)?"
    rf"(?:(?:\d+(?:\.\d+)?|[{_CN_NUM_CHARS}]+)\s*(?:{_UNIT_PATTERN}))\s*$"
)
_FUZZY_STOP_WORDS = {
    "可以", "谢谢", "麻烦", "老板", "你好", "好的", "收到", "一份", "各要", "每个",
    "来一", "订一", "买一", "要一", "还有", "加上", "另外", "顺便", "只要", "不要",
    "其他", "其它", "以上", "以下", "共计", "合计", "总共", "一共", "各一", "各两",
}
_FUZZY_CHUNK_RE = re.compile(r"[\u4e00-\u9fff]{2,}")


def _fullwidth_to_ascii_digits(text: str) -> str:
    return text.translate(str.maketrans("０１２３４５６７８９", "0123456789"))


def _clean_person(text: str) -> str:
    return text.strip(_SEPARATOR_CHARS).strip()


def _format_qty(value: float) -> int | float:
    if abs(value - round(value)) < 1e-9:
        return int(round(value))
    return round(value, 2)


def _cn_to_number(text: str) -> float:
    """把常见的简写中文数字转成数字。支持一、两、十、十二、二十三、一百零五、半。"""
    if text == "半":
        return 0.5
    if not text:
        return 0.0
    digits = {
        "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
        "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
    }
    total = 0
    section = 0
    number = 0
    for ch in text:
        if ch in digits:
            number = digits[ch]
        elif ch == "十":
            section += (number or 1) * 10
            number = 0
        elif ch == "百":
            section += (number or 1) * 100
            number = 0
        elif ch == "半":
            return 0.5
        else:
            # 无法识别的字符直接忽略，后续会按默认规则处理并提示核对
            continue
    total += section + number
    return float(total)


def _parse_qty_value(match: re.Match[str]) -> tuple[float, str | None, str]:
    if match.group("num") is not None:
        value = float(match.group("num"))
        unit = match.group("unit")
        raw = match.group(0).strip()
        return value, unit, raw
    value = _cn_to_number(match.group("cnum") or "")
    unit = match.group("cunit")
    raw = match.group(0).strip()
    return value, unit, raw


@dataclass
class ProductSpan:
    start: int
    end: int
    product: dict[str, Any]
    matched_text: str
    confidence: str = "exact"
    note: str = ""


@dataclass
class QtySpan:
    start: int
    end: int
    qty: float
    unit: str | None
    raw: str
    used: bool = False
    preceded_by_ge: bool = False


@dataclass
class ChainParser:
    products: list[dict[str, Any]]
    aliases: list[tuple[str, dict[str, Any]]] = field(init=False)
    alias_re: re.Pattern[str] = field(init=False)
    alias_map: dict[str, dict[str, Any]] = field(init=False)

    def __post_init__(self) -> None:
        self.products = [p for p in self.products if str(p.get("name", "")).strip()]
        seen: set[str] = set()
        alias_pairs: list[tuple[str, dict[str, Any]]] = []
        for product in self.products:
            names = [product.get("name", "")]
            raw_aliases = product.get("aliases") or []
            if isinstance(raw_aliases, str):
                try:
                    import json
                    raw_aliases = json.loads(raw_aliases)
                except Exception:
                    raw_aliases = [x.strip() for x in raw_aliases.split(",") if x.strip()]
            if isinstance(raw_aliases, (list, tuple)):
                names.extend(raw_aliases)
            for name in names:
                alias = _fullwidth_to_ascii_digits(str(name)).strip()
                if not alias:
                    continue
                key = alias.casefold()
                if key in seen:
                    continue
                seen.add(key)
                alias_pairs.append((alias, product))
        # 长的别名优先，避免“瓜子”抢先吃掉“打手瓜子”。
        alias_pairs.sort(key=lambda pair: (-len(pair[0]), pair[0]))
        self.aliases = alias_pairs
        self.alias_map = {alias.casefold(): product for alias, product in alias_pairs}
        if alias_pairs:
            self.alias_re = re.compile(
                "|".join(re.escape(alias) for alias, _ in alias_pairs),
                re.IGNORECASE,
            )
        else:
            self.alias_re = re.compile(r"(?!x)x")

    # ------------------------------------------------------------------
    # 商品匹配
    # ------------------------------------------------------------------
    def _find_known_spans(self, text: str) -> list[ProductSpan]:
        spans: list[ProductSpan] = []
        for match in self.alias_re.finditer(text):
            product = self.alias_map.get(match.group(0).casefold())
            if product is None:
                continue
            spans.append(ProductSpan(
                start=match.start(),
                end=match.end(),
                product=product,
                matched_text=text[match.start():match.end()],
                confidence="exact",
            ))
        return spans

    @staticmethod
    def _levenshtein(a: str, b: str) -> int:
        if a == b:
            return 0
        if len(a) < len(b):
            a, b = b, a
        previous = list(range(len(b) + 1))
        for i, ca in enumerate(a, 1):
            current = [i]
            for j, cb in enumerate(b, 1):
                current.append(min(
                    previous[j] + 1,
                    current[j - 1] + 1,
                    previous[j - 1] + (ca != cb),
                ))
            previous = current
        return previous[-1]

    def _best_fuzzy_product(self, candidate: str) -> tuple[dict[str, Any] | None, float, str]:
        """返回最相似的商品、相似度、命中的别名。"""
        candidate = candidate.strip()
        if len(candidate) < 3:
            return None, 0.0, ""
        best: tuple[dict[str, Any] | None, float, str] = (None, 0.0, "")
        for product in self.products:
            names = [product.get("name", "")]
            raw_aliases = product.get("aliases") or []
            if isinstance(raw_aliases, str):
                try:
                    import json
                    raw_aliases = json.loads(raw_aliases)
                except Exception:
                    raw_aliases = raw_aliases.split(",")
            if isinstance(raw_aliases, (list, tuple)):
                names.extend(raw_aliases)
            for name in names:
                alias = _fullwidth_to_ascii_digits(str(name)).strip()
                if not alias or alias.casefold() == candidate.casefold():
                    continue
                if min(len(alias), len(candidate)) < 3:
                    continue
                distance = self._levenshtein(candidate, alias)
                max_len = max(len(alias), len(candidate))
                similarity = 1 - distance / max_len if max_len else 0.0
                min_len = min(len(alias), len(candidate))
                # 三个字只容忍一个错字；名称越长越可以容忍两个错字。
                if min_len <= 4:
                    accepted = distance <= 1
                else:
                    accepted = distance <= 2 and similarity >= 0.55
                if min_len <= 3:
                    accepted = distance <= 1 and similarity >= 0.6
                if accepted and similarity > best[1]:
                    best = (product, similarity, alias)
        return best

    def _mask_spans(self, text: str, spans: Iterable[tuple[int, int]]) -> str:
        chars = list(text)
        for start, end in spans:
            for i in range(max(0, start), min(len(chars), end)):
                chars[i] = " "
        return "".join(chars)

    def _fuzzy_spans(
        self,
        text: str,
        occupied: list[tuple[int, int]],
        require_qty_after: bool = False,
    ) -> list[ProductSpan]:
        """在未被识别商品/数量占用的文本里，找与商品名相近的错别字写法。"""
        # 数量先遮掉，否则“一份粑粑干1份”会把“份”和数字混进候选词。
        occupied_all = list(occupied)
        for qty in self._find_qty_spans(text, occupied):
            occupied_all.append((qty.start, qty.end))
        masked = self._mask_spans(text, occupied_all)
        result: list[ProductSpan] = []
        for chunk_match in _FUZZY_CHUNK_RE.finditer(masked):
            chunk = chunk_match.group(0).strip()
            if chunk in _FUZZY_STOP_WORDS or len(chunk) < 3:
                continue
            base_start = chunk_match.start()
            candidate_windows: list[tuple[str, int]] = [(chunk, base_start)]
            # 一整段文字里可能粘着多个商品或语气词，尝试其中的短窗口。
            if len(chunk) > 3:
                for size in range(min(8, len(chunk)), 2, -1):
                    for offset in range(0, len(chunk) - size + 1):
                        part = chunk[offset:offset + size]
                        if part not in _FUZZY_STOP_WORDS:
                            candidate_windows.append((part, base_start + offset))
            chosen: list[tuple[dict[str, Any], float, int, int, str]] = []
            for part, start in candidate_windows:
                product, similarity, alias = self._best_fuzzy_product(part)
                if product is not None:
                    chosen.append((product, similarity, start, start + len(part), alias))
            if not chosen:
                continue
            product, similarity, start, end, _alias = max(chosen, key=lambda item: item[1])
            if require_qty_after and not self._itemish_after(text, end):
                # 还允许出现在句末的短商品，因为接龙里经常只写商品不写数量。
                if text[end:].strip(_SEPARATOR_CHARS):
                    continue
            if any(not (end <= s or start >= e) for s, e in occupied_all):
                continue
            if any(not (end <= s.start or start >= s.end) for s in result):
                continue
            result.append(ProductSpan(
                start=start,
                end=end,
                product=product,
                matched_text=text[start:end],
                confidence="fuzzy",
                note=f"原文“{text[start:end]}”按相似字识别",
            ))
        result.sort(key=lambda span: span.start)
        return result

    def _itemish_after(self, text: str, end: int) -> bool:
        after = text[end:]
        stripped = after.lstrip(_SEPARATOR_CHARS)
        if not stripped:
            return True
        # 商品后面先出现“一份/要2份”这种数量。
        if _QTY_AT_START_RE.match(stripped):
            return True
        # 商品后面没有数量但紧跟另一个商品，说明它本身是订单项（数量省略）。
        if self.alias_re.match(stripped):
            return True
        return False

    # ------------------------------------------------------------------
    # 昵称、商品、数量切分
    # ------------------------------------------------------------------
    def _split_person_and_order(self, content: str) -> tuple[str, str, list[str]]:
        warnings: list[str] = []
        content = content.strip()
        # 有冒号时，冒号前基本是昵称；冒号后没有识别到商品也不在这里武断改判。
        colon_match = re.search(r"[:：]", content)
        if colon_match:
            prefix = content[:colon_match.start()]
            suffix = content[colon_match.end():]
            if prefix.strip() and suffix.strip():
                return _clean_person(prefix) or "未填写", suffix.strip(), warnings
        known = self._find_known_spans(content)
        fuzzy = self._fuzzy_spans(content, occupied=[], require_qty_after=True)
        spans = sorted(known + fuzzy, key=lambda span: span.start)
        if spans:
            chosen = None
            for span in spans:
                if self._itemish_after(content, span.end):
                    chosen = span
                    break
            if chosen is None:
                chosen = spans[0]
                warnings.append("昵称与订单的分界不清晰，已按第一个商品位置切分")
            order_start = chosen.start
            # “张三 2份虾仁 1份瓜子”这类数量写在商品前面的写法，
            # 切昵称时要把“2份”留给订单，而不是算到昵称里。
            prefix_before_product = content[:chosen.start]
            trailing_qty = _TRAILING_QTY_WITH_UNIT_RE.search(prefix_before_product)
            if trailing_qty:
                candidate_start = trailing_qty.start()
                if _clean_person(content[:candidate_start]):
                    order_start = candidate_start
            nickname = _clean_person(content[:order_start]) or "未填写"
            order_text = content[order_start:].strip()
            return nickname, order_text, warnings
        # 没有商品时仍保留可读的原始内容，交给上层标记“未识别商品”。
        return _clean_person(content) or "未填写", "", warnings

    def _find_qty_spans(self, text: str, occupied: list[tuple[int, int]]) -> list[QtySpan]:
        masked = self._mask_spans(text, occupied)
        spans: list[QtySpan] = []
        for match in _QTY_RE.finditer(masked):
            value, unit, raw = _parse_qty_value(match)
            if value <= 0:
                continue
            # “各1份”里的“各”紧挨数量。单独记住，后面用于常见的均摊写法。
            before = text[:match.start()].rstrip()
            preceded_by_ge = bool(before) and before[-1] == "各"
            spans.append(QtySpan(
                start=match.start(),
                end=match.end(),
                qty=value,
                unit=unit,
                raw=raw,
                preceded_by_ge=preceded_by_ge,
            ))
        return spans

    def _parse_order_text(self, order_text: str) -> tuple[list[dict[str, Any]], list[str]]:
        warnings: list[str] = []
        if not order_text.strip():
            return [], ["未识别到商品和数量"]
        if self._is_correction(order_text):
            return [], ["内容含改单、取消或退货字样，未自动计入，请人工确认"]

        known = self._find_known_spans(order_text)
        known_occupied = [(span.start, span.end) for span in known]
        fuzzy = self._fuzzy_spans(order_text, known_occupied, require_qty_after=False)
        products = sorted(known + fuzzy, key=lambda span: span.start)
        if not products:
            return [], ["未识别到商品，请检查商品别名或手动处理"]
        # 防止模糊匹配与已知商品重叠（正常情况下已由 occupied 保证）。
        cleaned_products: list[ProductSpan] = []
        for span in products:
            if cleaned_products and span.start < cleaned_products[-1].end:
                continue
            cleaned_products.append(span)
        products = cleaned_products

        quant_spans = self._find_qty_spans(order_text, [(s.start, s.end) for s in products])
        direction = "after"
        if quant_spans and quant_spans[0].start < products[0].start:
            direction = "before"

        def quantity_for(index: int, product: ProductSpan) -> QtySpan | None:
            prev_end = products[index - 1].end if index > 0 else 0
            next_start = products[index + 1].start if index + 1 < len(products) else len(order_text)
            if direction == "after":
                candidates = [q for q in quant_spans if q.start >= product.end and q.end <= next_start]
                if candidates:
                    return candidates[0]
                return None
            candidates = [q for q in quant_spans if q.start >= prev_end and q.end <= product.start]
            return candidates[-1] if candidates else None

        assigned: list[QtySpan | None] = []
        for index, product in enumerate(products):
            assigned.append(quantity_for(index, product))

        # 常见补充写法：数量写在商品前面，或者一条里混用了前后两种写法。
        for index, product in enumerate(products):
            if assigned[index] is not None:
                continue
            prev_end = products[index - 1].end if index > 0 else 0
            next_start = products[index + 1].start if index + 1 < len(products) else len(order_text)
            if direction == "after":
                candidates = [q for q in quant_spans if q.start >= prev_end and q.end <= product.start]
            else:
                candidates = [q for q in quant_spans if q.start >= product.end and q.end <= next_start]
            if candidates:
                assigned[index] = candidates[-1] if direction == "after" else candidates[0]
                warnings.append(f"“{product.matched_text}”的数量写在商品前面，已按就近位置识别")

        for qty in assigned:
            if qty is not None:
                qty.used = True
        unused = [qty for qty in quant_spans if not qty.used]
        if unused:
            warnings.append("存在没有对应商品的数字或数量，已忽略：" + "、".join(q.raw for q in unused))

        items: list[dict[str, Any]] = []
        for index, product_span in enumerate(products):
            qty_span = assigned[index]
            product = product_span.product
            needs_review = False
            notes: list[str] = []
            if product_span.confidence == "fuzzy":
                needs_review = True
                notes.append(product_span.note or "商品名为近似匹配")
            if qty_span is None:
                qty_value = 1.0
                unit = str(product.get("order_unit") or "份")
                needs_review = True
                notes.append("未写数量，暂按1处理")
            else:
                qty_value = qty_span.qty
                unit = qty_span.unit or str(product.get("order_unit") or "份")
            items.append({
                "product_id": product.get("id"),
                "product_name": product.get("name", ""),
                "matched_text": product_span.matched_text,
                "qty": _format_qty(qty_value),
                "unit": unit,
                "confidence": product_span.confidence,
                "needs_review": needs_review,
                "note": "；".join(notes),
            })

        # “虾仁、瓜子各1份”这类写法：若“各”后面的数量没有明确只属于最后一个商品，
        # 把同一条里缺失数量的商品按该数量补齐，并提示人工核对。
        ge_quantities = [q for q in quant_spans if q.preceded_by_ge]
        if len(ge_quantities) == 1 and any(a is None for a in assigned) and len(products) > 1:
            ge_qty = ge_quantities[0]
            for index, item in enumerate(items):
                if assigned[index] is None:
                    item["qty"] = _format_qty(ge_qty.qty)
                    item["unit"] = ge_qty.unit or item["unit"]
                    item["needs_review"] = True
                    old_notes = [n for n in item["note"].split("；") if n and n != "未写数量，暂按1处理"]
                    if "按“各”字补充数量" not in old_notes:
                        old_notes.append("按“各”字补充数量")
                    item["note"] = "；".join(old_notes)
            warnings.append("识别到“各”字数量写法，已为同条中未写数量的商品补齐，请核对")

        # 同一行重复写同一种商品时，不偷偷合并，提示核对。
        counts: dict[Any, int] = {}
        for item in items:
            counts[item["product_id"]] = counts.get(item["product_id"], 0) + 1
        for product_id, count in counts.items():
            if count > 1:
                product_name = next(i["product_name"] for i in items if i["product_id"] == product_id)
                warnings.append(f"同一条里“{product_name}”出现了{count}次，已分别列出并会相加，请核对")

        for item in items:
            if item["needs_review"]:
                warning = f"“{item['product_name']}”{item['qty']}{item['unit']}：{item['note'] or '需要核对'}"
                if warning not in warnings:
                    warnings.append(warning)
        return items, warnings

    @staticmethod
    def _is_correction(text: str) -> bool:
        return bool(_CORRECTION_RE.search(text))

    # ------------------------------------------------------------------
    # 对外入口
    # ------------------------------------------------------------------
    def parse(self, raw_text: str) -> dict[str, Any]:
        raw_text = (raw_text or "").replace("\r\n", "\n").replace("\r", "\n")
        raw_lines = raw_text.split("\n")
        candidates: list[dict[str, Any]] = []
        for source_index, line in enumerate(raw_lines):
            match = _ORDER_LINE_RE.match(line)
            if not match:
                continue
            candidates.append({
                "source_index": source_index,
                "num": int(match.group(1)),
                "content": match.group(2).strip(),
                "raw": line.strip(),
            })

        selected: list[dict[str, Any]] = []
        if candidates:
            # 微信接龙里商品区偶尔也会出现“1.”这种编号。订单区通常在最后，
            # 所以选最后一个从 1 开始的连续编号段；这样也能绕开前面的商品说明。
            starts = [i for i, item in enumerate(candidates) if item["num"] == 1]
            if starts:
                start = starts[-1]
                selected = candidates[start:]
                # 只保留这一段，直到遇到下一个重新从 1 开始的编号段。
                trimmed: list[dict[str, Any]] = []
                for offset, item in enumerate(selected):
                    if offset > 0 and item["num"] == 1:
                        break
                    trimmed.append(item)
                selected = trimmed
            else:
                selected = candidates

        result: dict[str, Any] = {
            "lines": [],
            "issues": [],
            "stats": {"line_count": 0, "item_count": 0, "reported_people": 0},
            "status": "ok",
        }
        if not selected:
            result["issues"].append({
                "line_no": None,
                "message": "没有识别到编号的接龙订单行（示例格式：1. 张三 虾仁1份）",
                "severity": "error",
            })
            result["status"] = "error"
            return result

        seen_people: set[str] = set()
        for candidate in selected:
            person, order_text, split_warnings = self._split_person_and_order(candidate["content"])
            items, item_warnings = self._parse_order_text(order_text)
            warnings = split_warnings + item_warnings
            line_status = "ok"
            if not items:
                line_status = "error"
            elif warnings or any(item.get("needs_review") for item in items):
                line_status = "review"
            line = {
                "line_no": candidate["num"],
                "source_index": candidate["source_index"],
                "person": person,
                "raw": candidate["raw"],
                "order_text": order_text,
                "items": items,
                "warnings": warnings,
                "status": line_status,
            }
            result["lines"].append(line)
            if person:
                seen_people.add(person)
            if not items:
                result["issues"].append({
                    "line_no": candidate["num"],
                    "message": f"{person}：{'；'.join(warnings) or '没有识别到订单项'}",
                    "severity": "warn",
                })
            else:
                for warning in warnings:
                    result["issues"].append({
                        "line_no": candidate["num"],
                        "message": f"{person}：{warning}",
                        "severity": "warn",
                    })

        result["stats"]["line_count"] = len(result["lines"])
        result["stats"]["item_count"] = sum(len(line["items"]) for line in result["lines"])
        result["stats"]["reported_people"] = len(seen_people)
        if result["stats"]["item_count"] == 0:
            result["status"] = "error"
        elif result["issues"] or any(line["status"] == "review" for line in result["lines"]):
            result["status"] = "review"
        return result


def parse_chain(raw_text: str, products: list[dict[str, Any]]) -> dict[str, Any]:
    return ChainParser(products).parse(raw_text)


def product_match_names(product: dict[str, Any]) -> list[str]:
    names: list[str] = [str(product.get("name", "")).strip()]
    raw_aliases = product.get("aliases") or []
    if isinstance(raw_aliases, str):
        try:
            import json
            raw_aliases = json.loads(raw_aliases)
        except Exception:
            raw_aliases = [x.strip() for x in raw_aliases.split(",") if x.strip()]
    if isinstance(raw_aliases, (list, tuple)):
        names.extend(str(x).strip() for x in raw_aliases)
    return [name for name in names if name]
