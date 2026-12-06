"""V1 Response Guard — 回答守门检查。

ResponseAgent 完成后、正文交付前执行，将校验结果写入 harness_report。
"""

import re
import logging
from decimal import Decimal
from app.schemas.workflow import WorkflowState
from app.verification.response_prices import catalog_amount, sku_amount

_log = logging.getLogger(__name__)


class ResponseGuard:
    """回答守门器 — 轻量规则检查 + 标记。"""

    # 品牌列表（幻觉检测用 — 对齐 ecommerce_agent_dataset 全部 65 个品牌）
    _KNOWN_BRANDS = [
        # 数码电子
        "Apple", "苹果", "华为", "HUAWEI", "小米", "Samsung", "三星",
        "Sony", "索尼", "Bose", "JBL", "Sennheiser", "AirPods",
        "Anker", "安克", "Baseus", "倍思", "漫步者", "Edifier",
        "QCY", "OPPO", "vivo", "联想", "Lenovo",
        # 服饰运动
        "Nike", "耐克", "Adidas", "阿迪达斯", "优衣库", "Uniqlo",
        "李宁", "安踏", "特步", "迪卡侬", "Decathlon",
        "The North Face", "北面", "始祖鸟", "Arc'teryx",
        "露露乐蒙", "Lululemon", "萨洛蒙", "Salomon",
        "HOKA", "Osprey", "迈乐", "Merrell",
        # 美妆护肤
        "雅诗兰黛", "兰蔻", "SK-II", "资生堂", "科颜氏", "巴黎欧莱雅", "理肤泉",
        "玉兰油", "The Ordinary", "珀莱雅", "薇诺娜",
        "AHC", "安热沙", "完美日记", "花西子", "方里", "芳珂", "珊珂",
        # 食品饮料
        "雀巢", "三顿半", "蒙牛", "伊利", "元气森林", "可口可乐",
        "农夫山泉", "东方树叶", "康师傅", "统一", "红牛", "东鹏",
        "三只松鼠", "良品铺子", "百草味", "日清", "海天", "李锦记",
        "纯甄", "金典",
    ]

    def check(self, state: WorkflowState) -> dict:
        answer = state.answer or ""
        products = state.retrieved_products or []
        ids = set(state.answer_cited_pids or [])
        visible = [p for p in products if p.get("product_id") in ids] if ids else products
        context = state.context_prompt or ""
        user_query = state.user_query or ""
        previous_cards = ((state.chat_context or {}).get("snapshot") or {}).get("last_products") or []
        ordinal_scope = (previous_cards if self._ORDINAL.search(user_query) and previous_cards else
                         [p for p in visible if p.get("product_id")])
        issues: list[dict] = []

        report = {
            "evidence_bound": self._check_evidence(answer, visible),
            "price_accurate": self._check_price(
                answer, visible, user_query=user_query, ordinal_scope=ordinal_scope, issues=issues,
            ),
            "risk_warned": self._check_risk(answer, state.decision_results or []),
            "honest_on_empty": self._check_empty(answer, visible),
            "hallucination": self._check_hallucination(answer, visible, context, user_query, state.recent_turns),
            "cited_in_list": self._check_cited_in_list(answer, products,
                                                       state.answer_cited_pids or [], ordinal_scope=ordinal_scope,
                                                       issues=issues),
            "group_coverage": self._check_group_coverage(state, products, answer),
            "health_claim_safe": self._check_health_claims(answer, visible, ordinal_scope=ordinal_scope),
            "warnings": [],
        }

        # 汇总
        if not report["evidence_bound"]:
            report["warnings"].append("回答未引用证据（评价/FAQ等）")
        if not report["risk_warned"] and self._has_risks(state.decision_results or []):
            report["warnings"].append("存在风险项但回答未提醒")
        if not report["price_accurate"]:
            report["warnings"].append("价格引用不准确")
        if not report["cited_in_list"]:
            report["warnings"].append("回答未明确提及首选商品")
        if report["hallucination"]:
            report["warnings"].append(f"幻觉风险: {report['hallucination']}")
        if not report["group_coverage"]:
            report["warnings"].append("已命中的需求组未进入推荐交付")
        if not report["health_claim_safe"]:
            report["warnings"].append("健康/体重表述缺少商品事实支持")

        failures = [item["reason"] for item in issues if item["reason"] != "no_primary_reference"]
        failures.extend(key for key in ("honest_on_empty", "group_coverage", "health_claim_safe") if not report[key])
        if report["hallucination"]:
            failures.append("unbound_brand")
        if not report["price_accurate"] and not any(item["check"] == "price" for item in issues):
            failures.append("price_accurate")

        state.harness_report = {
            "schema_valid": True,
            "evidence_bound": report["evidence_bound"],
            "price_accurate": report["price_accurate"],
            "group_coverage": report["group_coverage"],
            "health_claim_safe": report["health_claim_safe"],
            "risk_warned": report["risk_warned"],
            "honest_on_empty": report["honest_on_empty"],
            "guard_warnings": report["warnings"],
            "guard_issues": issues,
            "failure_reasons": list(dict.fromkeys(failures)),
            "passed": not failures,
            "failure_source": "response_guard" if failures else None,
        }

        if failures:
            _log.info("ResponseGuard rejected: %s", state.harness_report["failure_reasons"])

        return report

    # ---- 各项检查 ----

    _ORDINAL = re.compile(r"第\s*([一二三四五六七八九1-9])\s*(?:款|件|个|项)")
    _ORDINAL_INDEX = dict(zip("一二三四五六七八九", range(9)))
    _MODEL = re.compile(r"[A-Za-z]{1,12}[-–]?\d{2,5}[A-Za-z0-9-]*")
    _UNIT_SUFFIX = re.compile(r"(?:ml|kg|mg|mah|wh|db|hz|mm|cm|gb|tb|spf|pa|km|hr)$", re.I)

    @classmethod
    def _ordinal_ids(cls, text: str, scope: list[dict]) -> set[str]:
        ids = set()
        for value in cls._ORDINAL.findall(text):
            index = cls._ORDINAL_INDEX[value] if value in cls._ORDINAL_INDEX else int(value) - 1
            if index < len(scope) and isinstance(scope[index], dict):
                product_id = scope[index].get("product_id")
                if product_id:
                    ids.add(product_id)
        return ids

    def _check_cited_in_list(self, answer: str, products: list[dict],
                             cited_pids: list[str], *, ordinal_scope: list[dict] | None = None,
                             issues: list[dict] | None = None) -> bool:
        """回答提到的商品必须在送给 LLM 的候选清单内（spec §3）。

        实现：取清单内商品（answer_cited_pids 对应，缺失时退回前 5），校验回答至少
        引用其中一款；并检查是否提到了清单外商品的品牌+商品名组合（跨清单引用）。
        空候选/空回答不算违规（由 honest_on_empty 管）。
        """
        if not answer or not products:
            return True
        pid_set = set(cited_pids) if cited_pids else {
            p.get("product_id", "") for p in products[:5]}
        in_list, out_list = [], []
        for p in products:
            (in_list if p.get("product_id", "") in pid_set else out_list).append(p)
        if not in_list:
            return True

        def _mentioned(prod: dict, *, strict: bool = False) -> bool:
            title = str(prod.get("title") or "")
            brand = str(prod.get("brand") or "")
            normalized_title = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", title.lower())
            normalized_answer = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", answer.lower())
            if strict:
                # A generic title prefix or shared brand alone cannot prove that
                # the answer named a different catalog item.
                if len(normalized_title) >= 14 and normalized_title[:14] in normalized_answer:
                    return True
                models = re.findall(r"[A-Za-z]{1,12}[-–]?\d{2,5}[A-Za-z0-9-]*", title)
                return bool(brand and brand.casefold() in answer.casefold() and any(
                    re.search(rf"(?<![A-Za-z0-9]){re.escape(model)}(?![A-Za-z0-9])", answer, re.I)
                    for model in models
                ))
            if len(normalized_title) >= 6 and normalized_title[:10] in normalized_answer:
                return True
            # 去掉品牌后的核心中文品名（如「水溶c100」「每日c」「饮用天然水」），避免食品/日用品合理简称被误杀
            norm_brand = re.sub(r"[^0-9a-z一-鿿]+", "", brand.lower())
            core = normalized_title[len(norm_brand):] if (norm_brand and normalized_title.startswith(norm_brand)) else normalized_title
            if len(core) >= 4 and core[:4] in normalized_answer:
                return True
            # 标准回答会把 100 字商品标题压缩为“品牌 + 型号”。品牌本身不能
            # 作为引用；至少还需一个型号/英文产品线词，避免仅说“小米”误判。
            model_words = re.findall(r"[A-Za-z]+[A-Za-z0-9-]*|\d+[A-Za-z-]*", title)
            if (
                brand and brand.lower() in answer.lower()
                and any(len(word) >= 3 and word.lower() in answer.lower() for word in model_words)
            ):
                return True
            # 纯中文食品/日用品：品牌命中 + 标题中的特征产品词命中（排除“耳机/手机”等泛品类词）
            generic_nouns = {"耳机", "手机", "电脑", "平板", "面霜", "精华", "衣服", "鞋子", "商品", "产品"}
            if brand and brand.lower() in answer.lower():
                cn_tokens = [
                    tok for tok in re.findall(r"[一-鿿]{2,6}", title.replace(brand, ""))
                    if tok not in generic_nouns and len(tok) >= 2
                ]
                for tok in cn_tokens[:5]:
                    if tok[:3] in answer or (len(tok) >= 2 and tok[:2] in answer and tok[:2] not in generic_nouns):
                        return True
            return False

        def _family_stub(prod: dict) -> str:
            title = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(prod.get("title") or "").lower())
            brand = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(prod.get("brand") or "").lower())
            if brand and title.startswith(brand):
                title = title[len(brand):]
            return f"{brand}:{title[:18]}"

        scope = ordinal_scope if ordinal_scope is not None else in_list
        ordinal_ids = self._ordinal_ids(answer, scope)
        indexes = [self._ORDINAL_INDEX[value] if value in self._ORDINAL_INDEX else int(value) - 1
                   for value in self._ORDINAL.findall(answer)]
        if ordinal_ids - pid_set or any(index >= len(scope) for index in indexes):
            if issues is not None:
                issues.append({"check": "product_reference", "reason": "ordinal_outside_cards"})
            return False
        # 清单外商品被引用 → 答文与列表错位
        # 同系列不同规格可能共用“品牌 + 型号”称呼。回答只要明确首选
        # 即可，不把这种无法通过短称区分的变体误判成引用了备选。
        in_stubs = {_family_stub(product) for product in in_list}
        distinct_out_list = [product for product in out_list if _family_stub(product) not in in_stubs]
        outside = next((product for product in distinct_out_list if _mentioned(product, strict=True)), None)
        if outside:
            if issues is not None:
                issues.append({"check": "product_reference", "reason": "outside_cards",
                               "product_id": outside.get("product_id")})
            return False
        # 同一品牌下虚构型号也属于卡片外商品；放行容量/计量单位（如 445ml、500g、spf50）
        known_models = {
            model.casefold()
            for product in in_list
            for model in self._MODEL.findall(str(product))
        }
        unknown = next((model for model in self._MODEL.findall(answer)
                        if model.casefold() not in known_models and not self._UNIT_SUFFIX.search(model)), None)
        if unknown and issues is not None:
            issues.append({"check": "product_reference", "reason": "unrecognized_model", "model": unknown})
        if unknown:
            return False
        mentioned = bool(ordinal_ids) or any(_mentioned(p) for p in in_list)
        if not mentioned and issues is not None:
            issues.append({"check": "product_reference", "reason": "no_primary_reference"})
        return mentioned

    def _check_evidence(self, answer: str, products: list[dict]) -> bool:
        """证据绑定：回答是否引用了具体商品信息（品牌名/标题关键词/证据内容）。"""
        if not products:
            return True
        for p in products[:3]:
            brand = p.get("brand", "")
            title = p.get("title", "")
            # 品牌名命中
            if brand and len(brand) >= 2 and brand in answer:
                return True
            # 标题滑窗：中英文都支持
            for window in [4, 3]:
                for i in range(len(title) - window + 1):
                    sub = title[i:i+window].strip()
                    if len(sub) >= 2 and sub in answer:
                        return True
            # 英文品牌/型号关键词
            eng_words = re.findall(r'[A-Za-z0-9][A-Za-z0-9\- ]{1,}[A-Za-z0-9]', title)
            for w in eng_words[:3]:
                if len(w) >= 3 and w.lower() in answer.lower():
                    return True
        return False

    _MONEY = re.compile(r"[¥￥]\s*(\d[\d,]*(?:\.\d+)?)|(?<![\d.,])(\d[\d,]*(?:\.\d+)?)\s*(?:元|块)")
    _CLAUSE = re.compile(r"[^。！？；;，、\n]+")
    _BUDGET_BEFORE = re.compile(r"(?:预算|上限|控制在|不超过|不高于)(?:\s*(?:为|是|约|在|最多|不超过))*\s*$")
    _BUDGET_AFTER = re.compile(r"^\s*(?:预算|以[内下]|之[内下]|内(?!胆))")
    _BARE_BUDGET = re.compile(r"(?:预算|上限)(?:\s*(?:为|是|约|在|最多|不超过))*\s*[¥￥]?\s*(\d[\d,]*(?:\.\d+)?)")
    _DIFFERENCE = re.compile(r"(?:差价(?:是|为|约)?|贵(?:了|约)?|便宜(?:了|约)?|多花|少花|节省)\s*$")
    _UNIT_PRICE = re.compile(r"(?:每|单)([瓶件杯袋包片支])\s*(不到|不超过|约|是|为)?\s*$")
    _TOTAL = re.compile(r"(?:折合|平均|合计|总计|一共)\s*(?:是|为|约)?\s*$")
    _EARLIER_CARDS = re.compile(r"比前([一二两三四五六七八九1-9])款\s*(便宜|贵)\s*$")

    @classmethod
    def _price_subjects(cls, clause: str, products: list[dict], ordinal_scope: list[dict]) -> list[dict]:
        ordinal_ids = cls._ordinal_ids(clause, ordinal_scope)
        if ordinal_ids:
            return [product for product in products if product.get("product_id") in ordinal_ids]
        text = re.sub(r"\W", "", clause.casefold())
        titles = [product for product in products if (title := re.sub(r"\W", "", str(product.get("title") or "").casefold()))
                  and title[:min(len(title), 12)] in text]
        if titles:
            return titles
        return [product for product in products if (brand := re.sub(r"\W", "", str(product.get("brand") or "").casefold()))
                and brand in text]

    @staticmethod
    def _variant_prices(product: dict, clause: str) -> set[Decimal]:
        text = re.sub(r"\s", "", clause.casefold())
        prices = set()
        for sku in product.get("skus") or []:
            if not isinstance(sku, dict):
                continue
            props = sku.get("properties") or {}
            labels = [re.sub(r"\s", "", str(value or "").casefold()) for value in props.values() if value]
            if labels and all(label in text for label in labels):
                price = sku_amount(product, sku)
                if price is not None:
                    prices.add(price)
        return prices

    @staticmethod
    def _matches_amount(actual: Decimal, stated: Decimal, before: str, after: str) -> bool:
        if before.rstrip().endswith("不到"):
            return actual < stated
        if before.rstrip().endswith("不超过") or after.lstrip().startswith(("以下", "以内")):
            return actual <= stated
        if after.lstrip().startswith("以上"):
            return actual >= stated
        if before.rstrip().endswith("约") or after.lstrip().startswith("左右"):
            return abs(actual - stated) <= Decimal("0.5") * Decimal(1).scaleb(stated.as_tuple().exponent)
        return actual == stated

    @classmethod
    def _check_price(cls, answer: str, products: list[dict], user_query: str = "", *,
                     ordinal_scope: list[dict] | None = None, issues: list[dict] | None = None) -> bool:
        price_sets = {
            product.get("product_id"): {
                price for price in (catalog_amount(product.get("price")), *(
                    sku_amount(product, sku) for sku in product.get("skus") or [] if isinstance(sku, dict)
                )) if price is not None
            }
            for product in products
        }
        all_prices = set().union(*price_sets.values())
        if not all_prices:
            return True
        user_amounts = {
            Decimal((m[1] or m[2]).replace(",", "")) for m in cls._MONEY.finditer(user_query or "")
        }
        user_amounts.update(Decimal(amount.replace(",", "")) for amount in cls._BARE_BUDGET.findall(user_query or ""))
        valid = True
        priced: dict[str, tuple[dict, Decimal]] = {}
        for span in cls._CLAUSE.finditer(answer):
            clause = span[0]
            matches = list(cls._MONEY.finditer(clause))
            if not matches:
                continue
            subjects = cls._price_subjects(clause, products, ordinal_scope if ordinal_scope is not None else products)
            prices_by_subject = [cls._variant_prices(p, clause) or price_sets[p.get("product_id")] for p in subjects]
            prices = set().union(*prices_by_subject) if prices_by_subject else all_prices
            for match in matches:
                amount = Decimal((match[1] or match[2]).replace(",", ""))
                before, after = clause[:match.start()], clause[match.end():]
                budget = cls._BUDGET_BEFORE.search(before) or (not subjects and cls._BUDGET_AFTER.match(after))
                if budget and amount in user_amounts:
                    continue
                difference = cls._DIFFERENCE.search(before)
                unit_price = cls._UNIT_PRICE.search(before)
                derived = difference or unit_price or cls._TOTAL.search(before)
                earlier = cls._EARLIER_CARDS.search(before)
                if earlier and priced:
                    count_text = earlier[1].replace("两", "二")
                    count = int(count_text) if count_text.isdigit() else cls._ORDINAL_INDEX[count_text] + 1
                    recent = list(priced.values())
                    direction = 1 if earlier[2] == "便宜" else -1
                    if len(recent) > count and all(cls._matches_amount(direction * (price - recent[-1][1]), amount, before, after)
                                                   for _, price in recent[-count-1:-1]):
                        continue
                if difference and before.rstrip().endswith(("差价", "差价是", "差价为", "差价约")) and len(prices_by_subject) == 2 and all(
                    len(amounts) == 1 for amounts in prices_by_subject
                ):
                    first, second = (next(iter(amounts)) for amounts in prices_by_subject)
                    if cls._matches_amount(abs(first - second), amount, before, after):
                        continue
                if unit_price and priced:
                    product, price = next(reversed(priced.values()))
                    counts = {int(count) for count in re.findall(r"[×xX*]\s*(\d+)\s*" + unit_price[1], str(product.get("title") or ""))}
                    if (not subjects or subjects == [product]) and len(counts) == 1 and next(iter(counts)) > 0:
                        if cls._matches_amount(price / next(iter(counts)), amount, before, after):
                            continue
                if not budget and not derived and amount in prices:
                    if len(subjects) == 1 and subjects[0].get("product_id"):
                        priced[subjects[0]["product_id"]] = (subjects[0], amount)
                    continue
                valid = False
                if issues is not None:
                    issue = {"check": "price", "amount": str(amount),
                             "start": span.start() + match.start(), "end": span.start() + match.end(),
                             "reason": "unverified_derived_amount" if derived or budget else "amount_outside_catalog"}
                    if len(subjects) == 1 and not budget and not derived:
                        issue.update(product_id=subjects[0].get("product_id"), reason="wrong_product_price")
                        if len(matches) == 1 and len(prices) == 1:
                            issue["expected_amount"] = str(next(iter(prices)))
                    issues.append(issue)
        return valid

    def _check_risk(self, answer: str, decisions: list[dict]) -> bool:
        """风险覆盖：有风险标签时，回答是否提及。"""
        all_risks = set()
        for d in decisions[:3]:
            for r in d.get("risk_factors", []):
                r_str = str(r)
                # 提取关键词（中英文）
                keywords = re.findall(r'[一-鿿A-Za-z0-9]{2,4}', r_str)
                all_risks.update(keywords)
                # 也加入完整风险文本的前6字
                if len(r_str) >= 2:
                    all_risks.add(r_str[:6])
        if not all_risks:
            return True
        return any(kw in answer for kw in all_risks if len(kw) >= 2)

    def _check_empty(self, answer: str, products: list[dict]) -> bool:
        """Allow buying advice and absence explanations; block concrete offers without cards."""
        if products:
            return True
        for match in self._CLAUSE.finditer(answer):
            clause = match[0]
            if re.search(r"没有找到|没找到|未找到|暂无|未收录|没搜到|没有收录|不建议|不推荐", clause):
                continue
            named = any(brand.casefold() in clause.casefold() for brand in self._KNOWN_BRANDS) or any(
                not self._UNIT_SUFFIX.search(model) for model in self._MODEL.findall(clause)
            )
            directly_recommends = re.search(r"推荐|值得买|建议入手|可以考虑|可以(?:先)?(?:选|买|看看|试试)|首选", clause)
            if (named and (directly_recommends or self._MONEY.search(clause))) or re.search(
                r"(?:首选|推荐|可以买|建议买)\s*[「『《]", clause,
            ):
                return False
        return True

    def _check_hallucination(
        self, answer: str, products: list[dict], context: str, user_query: str,
        recent_turns: list[dict] | None = None,
    ) -> str:
        """幻觉检测：回答是否引用了不在检索结果中的品牌。

        否定/解释性语境或上一轮对话已提及的历史品牌引用可放行。
        """
        if not products:
            return ""
        from app.decision.rules import BRAND_ALIASES
        product_brands = set(p.get("brand", "").lower() for p in products)
        aliased = set(product_brands)
        for b in product_brands:
            alias = BRAND_ALIASES.get(b)
            if alias:
                aliased.add(alias)

        history_text = " ".join(
            [user_query or "", context or ""]
            + [str(t.get("content") or "") for t in (recent_turns or []) if isinstance(t, dict)]
        ).lower()

        NEGATION_WORDS = ["非", "不符合", "不是", "并非", "除外", "排除",
                          "暂无", "没有该", "没有这个", "无此", "不属于", "刚才", "上轮", "搭配", "配"]

        for brand in self._KNOWN_BRANDS:
            b_low = brand.lower()
            if b_low in answer.lower() and b_low not in aliased:
                idx = answer.lower().find(b_low)
                if idx >= 0:
                    ctx_win = answer[max(0, idx - 12):idx + len(brand) + 20]
                    if any(nw in ctx_win for nw in NEGATION_WORDS):
                        continue
                    # 上轮历史出现过的品牌且本句并未给它编造新价格 → 属于自然承接对话而非幻觉
                    if b_low in history_text and not self._MONEY.search(ctx_win):
                        continue
                return f"提到了非检索结果的品牌 '{brand}'"
        return ""

    @staticmethod
    def _check_group_coverage(state: WorkflowState, _products: list[dict], _answer: str) -> bool:
        """Check whether matched goals have cards using IDs, independent of prose."""
        groups = getattr(state, "retrieval_groups", []) or []
        # 单一检索组已经由 cited_in_list 校验；把它当“多目标覆盖”会要求回答
        # 再次精确复述完整长标题，造成明明有首选卡却被误判 Guard 失败。
        if len(groups) < 2:
            return True
        delivered = set((state.primary_product_ids or []) + (state.alternative_product_ids or []))
        for group in groups:
            status = group.get("status", "") if isinstance(group, dict) else getattr(group, "status", "")
            pids = group.get("product_ids", []) if isinstance(group, dict) else getattr(group, "product_ids", [])
            if status == "matched" and pids and not set(pids) & delivered:
                return False
        return True

    @classmethod
    def _check_health_claims(cls, answer: str, products: list[dict], *, ordinal_scope: list[dict] | None = None) -> bool:
        """Weight outcomes are never product claims; dietary language needs facts."""
        outcomes = re.compile(r"不长胖|不会胖|减肥效果|保证瘦|瘦下来|燃脂|治愈|治疗|预防癌症|降低血糖|降低血压")
        disclaimer = re.compile(r"(?:不(?:能|可)?(?:承诺|保证|证明|宣称)|不能|无法|不能用于|不用于|没有证据(?:表明|支持)|不具有)\s*$")
        assertions = {
            "0糖": "nutrition.zero_sugar", "无糖": "nutrition.zero_sugar",
            "低糖": "nutrition.low_sugar", "0脂": "nutrition.zero_fat",
            "0脂肪": "nutrition.zero_fat", "低脂": "nutrition.low_fat",
            "低卡": "nutrition.low_calorie", "0卡": "nutrition.zero_calorie",
            "高蛋白": "nutrition.high_protein",
        }

        def _supported_keys(prod: dict) -> set[str]:
            keys = {
                fact.get("fact_key")
                for fact in (prod.get("product_facts") or [])
                if isinstance(fact, dict) and fact.get("fact_key")
            }
            # 商品官方标题中明确标注的营养标签（如「0糖0脂0卡」「低脂高蛋白」）同样属于事实依据
            title_text = str(prod.get("title") or "").lower()
            for phrase, key in assertions.items():
                if phrase in title_text:
                    keys.add(key)
            return keys

        for match in cls._CLAUSE.finditer(answer):
            clause = match[0].lower()
            if any(not disclaimer.search(clause[:claim.start()]) for claim in outcomes.finditer(clause)):
                return False
            required = {key for phrase, key in assertions.items() if phrase in clause}
            if not required:
                continue
            named = cls._price_subjects(clause, products, ordinal_scope if ordinal_scope is not None else products)
            if (not named and re.match(r"(?:如果|若|您?想|你?想|你?要|你?在找|追求|偏好|建议看标签)", clause)
                    and not re.search(r"这[款件个瓶]|首选|选它", clause)):
                continue
            if not products:
                return False
            if named:
                # 分句明确点名了某商品：要求被点名的商品具备对应事实（至少有一款被点名商品匹配）
                if not any(required <= _supported_keys(p) for p in named):
                    return False
            else:
                # 分句未点名（如“想喝0糖0脂的看这款”）：本轮可见商品中至少有一款具备该属性即可
                if not any(required <= _supported_keys(p) for p in products):
                    return False
        return True

    def _has_risks(self, decisions: list[dict]) -> bool:
        return any(d.get("risk_factors") for d in decisions)
