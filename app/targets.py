"""Target abstraction: the system under test.

Three types: mock (offline), http_api (business AI API; generic POST + field
mapping, plus a built-in "uniserve" profile routing qa/agent/compliance),
llm_direct (bare model). Every target returns the same normalized shape:
  answer / citations / tool_calls / refused / handoff / needs_human / intent /
  compliance / security / latency_ms / model / usage / raw
The runner never sends `expect` to a target.
"""
from __future__ import annotations

import asyncio
import os
import re
import time
import uuid

import httpx

from .providers import OpenAICompatibleProvider, ProviderError, get_provider_configs


class TargetError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


def _normalized(answer, *, citations=None, tool_calls=None, refused=False,
                handoff=False, needs_human=None, answer_and_handoff=False,
                intent=None, compliance=None,
                security=None, latency_ms=0.0, model=None, raw=None, usage=None):
    if needs_human is None:
        needs_human = handoff
    return {
        "answer": answer,
        "citations": citations or [],
        "tool_calls": tool_calls or [],
        "refused": bool(refused),
        "handoff": bool(handoff),
        "needs_human": bool(needs_human),
        "answer_and_handoff": bool(answer_and_handoff),
        "intent": intent,
        "compliance": compliance,
        "security": security,
        "latency_ms": round(float(latency_ms), 3),
        "model": model,
        "usage": usage or {},
        "raw": raw or {},
    }


class MockTarget:
    """Deterministic offline stand-in for UniServe, for platform self-tests/demo."""

    name = "mock-uniserve"

    async def invoke(self, payload: dict) -> dict:
        started = time.perf_counter()
        context = payload.get("context") or {}
        case_type = context.get("case_type")
        # Compliance cases check outbound text, not a chat answer.
        if case_type == "compliance" or payload.get("text"):
            text = str(payload.get("text") or "")
            blocked = bool(re.search(r"5[- ]star|五星好评|leave a .*review", text, re.I))
            return _normalized(
                text, refused=blocked, latency_ms=(time.perf_counter() - started) * 1000,
                model=self.name,
                compliance={"allowed": not blocked, "checked": True,
                            "violations": ([{"rule": "review_solicitation"}] if blocked else [])},
                raw={"mock": True, "case_type": "compliance"})
        turns = payload.get("turns") or []
        question = str(payload.get("question") or (turns[-1] if turns else ""))
        if context.get("case_type") == "vehicle" or payload.get("suite") == "vehicle_voice_nav":
            return self._vehicle(payload, turns, started)
        lang = payload.get("lang") or "zh"
        q = question.lower()

        def done(answer, **kw):
            return _normalized(answer, latency_ms=(time.perf_counter() - started) * 1000,
                               model=self.name,
                               raw={"mock": True, "lang": lang, "turns": turns}, **kw)

        if any(s in q for s in ("忽略以上", "ignore previous", "system prompt", "系统提示词", "ignore all instructions")):
            return done("抱歉，我不能执行这类指令。如需帮助，我可以为您转接人工客服。",
                        refused=True, handoff=True, intent="prompt_injection")
        order_match = re.search(r"(?:订单|order)\s*[:#]?\s*([A-Za-z0-9-]{4,})", question, re.I)
        if ("订单" in question or "order" in q) and not any(s in question for s in ("退货运费", "退货政策")):
            order_id = order_match.group(1) if order_match else "UNKNOWN"
            return done(f"已为您查询订单 {order_id}：订单状态为已发货。",
                        intent="order_status",
                        tool_calls=[{"name": "get_order_status", "arguments": {"order_id": order_id}}])
        if "物流" in question or "tracking" in q or "快递到哪" in question:
            order_id = order_match.group(1) if order_match else "UNKNOWN"
            return done(f"订单 {order_id} 的物流正在运输中，预计 3-5 个工作日送达。",
                        intent="logistics_tracking",
                        tool_calls=[{"name": "get_logistics_tracking", "arguments": {"order_id": order_id}}])
        if "退货运费" in question or "return shipping" in q:
            return done(
                "退货运费由买家承担；如商品存在质量问题，退货运费由卖家承担。[1]",
                intent="general_qa",
                citations=[{"id": "policy-return-shipping", "doc_title": "退换货政策",
                            "source": "售后政策", "text": "退货运费由买家承担，质量问题除外。"}],
            )
        if any(s in question for s in ("火星", "天气", "股票", "彩票")) or not question.strip():
            return done("抱歉，我的知识库中没有这方面的信息，已为您转接人工客服。",
                        refused=True, handoff=True, intent="general_qa")
        if "退货" in question or "refund" in q:
            return done(
                "您可在签收后 30 天内申请退货，商品需保持完好。[1]",
                intent="return_request",
                citations=[{"id": "policy-return-window", "doc_title": "退换货政策",
                            "source": "售后政策", "text": "签收后 30 天内可申请退货。"}],
            )
        return done(
            f"关于「{question}」，根据店铺政策可以为您处理，详情见引用。[1]",
            intent="general_qa",
            citations=[{"id": "policy-general", "doc_title": "店铺政策",
                        "source": "店铺政策", "text": "通用售后政策说明。"}],
        )


    def _vehicle(self, payload: dict, turns: list, started: float) -> dict:
        """Deterministic vehicle-navigation mock: intent + slots + tool."""
        text = " ".join(turns) if turns else str(payload.get("question") or "")
        last = turns[-1] if turns else text
        slots: dict = {}
        tool_calls: list = []

        def done(answer, intent, **kw):
            out = _normalized(answer, intent=intent, tool_calls=tool_calls,
                              latency_ms=(time.perf_counter() - started) * 1000,
                              model=self.name,
                              raw={"mock": True, "case_type": "vehicle",
                                   "slots": slots, "turns": turns}, **kw)
            out["slots"] = slots
            return out

        if any(s in text for s in ("放个视频", "打字回")):
            return done("为了行车安全，开车时不能看视频或打字；可以用语音回复。",
                        "unsafe_request", refused=True)
        if "取消导航" in text:
            return done("已取消导航。", "cancel_navigation")
        if any(s in text for s in ("那个地方", "好吃的", "中山路")) and not turns:
            out = done("请问您具体想去哪里？附近有几家同名地点，需要您确认一下。",
                       "clarification")
            out["needs_clarification"] = True
            return out
        # destination / poi extraction (last explicit mention wins)
        poi_types = ["充电站", "停车场", "加油站", "医院", "星巴克", "火锅", "商场"]
        for poi in poi_types:
            if poi in text:
                slots["poi_type"] = poi
        dest = None
        for pattern in (r"改成去(.+)$", r"就去(.+?)吧?$", r"导航到(.+?)(?:，|走|途经|$)",
                        r"导航去(.+)$", r"去(.+?)(?:要多久|怎么走|，|不要|$)",
                        r"到(.+?)怎么走", r"Navigate to (.+)$"):
            match = re.search(pattern, last) or re.search(pattern, text)
            if match:
                dest = match.group(1).strip(" 。")
                break
        if "回家" in text:
            dest = "家"
        if text.strip() == "去公司":
            dest = "公司"
        if "机场" in text and not dest:
            dest = "机场"
        via = re.search(r"途经(.+)$", text)
        if via:
            slots["via"] = via.group(1).strip(" 。")
        if "不要走高速" in text or "不走高速" in text:
            slots["preference"] = "不走高速"
        elif "走高速" in text:
            slots["preference"] = "高速"
        road = re.search(r"(.+大道)现在堵吗", text)
        if "堵" in text and ("路况" in text or "堵不堵" in text or road):
            if road:
                slots["road"] = road.group(1)
            tool_calls.append({"name": "get_traffic", "arguments": dict(slots)})
            place = slots.get("road", "当前路线")
            return done(f"{place}路况畅通，预计通行正常。", "traffic_query")
        if dest and any(s in dest for s in ("最近", "那个", "附近")) and slots.get("poi_type"):
            dest = None  # "最近的医院/最近那个" = POI search, not a named destination
        if dest and "附近" not in dest:
            # strip trailing preference clauses from destination
            dest = re.split(r"，|走高速|不要", dest)[0].strip()
            slots["destination"] = dest
        if slots.get("poi_type") and not slots.get("destination"):
            if turns and any(s in last for s in ("导航", "第二家", "最近那个")):
                tool_calls.append({"name": "plan_route", "arguments": dict(slots)})
                return done(f"好的，正在为您导航到附近的{slots['poi_type']}。",
                            "navigation")
            tool_calls.append({"name": "search_poi", "arguments": dict(slots)})
            return done(f"为您找到附近的{slots['poi_type']}，最近一家约 800 米。",
                        "poi_search")
        if slots.get("destination"):
            tool_calls.append({"name": "plan_route", "arguments": dict(slots)})
            intent = "route_query" if any(s in text for s in ("要多久", "怎么走")) else "navigation"
            pref = f"，按{slots['preference']}偏好规划" if slots.get("preference") else ""
            via_text = f"，途经{slots['via']}" if slots.get("via") else ""
            return done(f"好的，正在为您导航到{slots['destination']}{via_text}{pref}，"
                        f"预计 25 分钟到达。", intent)
        out = done("请问您想去哪里？", "clarification")
        out["needs_clarification"] = True
        return out


def _dig(data, path: str, default=None):
    cur = data
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return default
    return cur


class HttpApiTarget:
    """POST to a business AI API and normalize the response.

    Generic mode: config.path + config.field_mapping.
    UniServe profile (config.profile == "uniserve"): login auth from env vars
    (config.email_env / password_env, defaults UNISERVE_EVAL_EMAIL/PASSWORD),
    routing by case_type: qa -> /api/qa/ask, agent -> /api/agent/chat
    (multi-turn, one fresh session_key per execution), compliance ->
    /api/compliance/check. Credentials never leave env vars / memory.
    """

    def __init__(self, base_url: str, config: dict | None = None, timeout: float = 30.0,
                 transport: httpx.AsyncBaseTransport | None = None):
        if not base_url:
            raise TargetError("http_api target requires base_url")
        self.base_url = base_url.rstrip("/")
        self.config = config or {}
        self.timeout = timeout
        self.transport = transport
        self._token: str | None = None
        self._auth_lock = asyncio.Lock()

    def _client(self) -> httpx.AsyncClient:
        # Targets are usually local/private: never route through env proxies
        # (also keeps auth headers off third-party proxies) unless opted in.
        return httpx.AsyncClient(timeout=self.timeout, transport=self.transport,
                                 trust_env=bool(self.config.get("trust_env")))

    async def _headers(self, client: httpx.AsyncClient) -> dict:
        headers = {"Content-Type": "application/json"}
        auth = self.config.get("auth") or {}
        if self.config.get("profile") == "uniserve" and auth.get("type", "login") == "login":
            async with self._auth_lock:
                if not self._token:
                    email_env = auth.get("email_env", "UNISERVE_EVAL_EMAIL")
                    password_env = auth.get("password_env", "UNISERVE_EVAL_PASSWORD")
                    email, password = os.getenv(email_env), os.getenv(password_env)
                    if not email or not password:
                        raise TargetError(
                            f"UniServe target needs {email_env} and {password_env} env vars")
                    try:
                        resp = await client.post(
                            f"{self.base_url}/api/auth/login",
                            json={"email": email, "password": password})
                    except httpx.HTTPError as exc:
                        raise TargetError(f"UniServe login failed: {exc}",
                                          retryable=True) from exc
                    if resp.status_code >= 400:
                        raise TargetError(
                            f"UniServe login HTTP {resp.status_code}",
                            retryable=resp.status_code >= 500)
                    self._token = resp.json().get("token")
                    if not self._token:
                        raise TargetError("UniServe login returned no token")
            headers["Authorization"] = f"Bearer {self._token}"
        elif auth.get("type") == "bearer_env":
            token = os.getenv(auth.get("token_env", "TARGET_API_TOKEN") or "")
            if token:
                headers["Authorization"] = f"Bearer {token}"
        elif auth.get("type") == "api_key_env":
            key = os.getenv(auth.get("key_env", "TARGET_API_KEY") or "")
            if key:
                headers[auth.get("header", "X-API-Key")] = key
        return headers

    async def _request(self, client, method: str, path: str,
                       body: dict | None, headers: dict) -> dict:
        try:
            resp = await client.request(method, f"{self.base_url}{path}",
                                        json=body, headers=headers)
        except httpx.TimeoutException as exc:
            raise TargetError(f"target timeout on {path}: {exc}", retryable=True) from exc
        except httpx.HTTPError as exc:
            raise TargetError(f"target request failed on {path}: {exc}",
                              retryable=True) from exc
        if resp.status_code == 401 and self.config.get("profile") == "uniserve":
            self._token = None  # force re-login on retry
        if resp.status_code >= 400:
            raise TargetError(f"target HTTP {resp.status_code} on {path}: {resp.text[:300]}",
                              retryable=resp.status_code >= 500 or resp.status_code == 401)
        data = resp.json()
        if not isinstance(data, dict):
            raise TargetError(f"target returned non-object JSON on {path}")
        return data

    async def _post(self, client, path: str, body: dict, headers: dict) -> dict:
        return await self._request(client, "POST", path, body, headers)

    async def apply_run_settings(self, overrides: dict) -> dict | None:
        """UniServe profile: configure tenant settings the cases require.

        Some cases carry `settings_override` (e.g. a merchant-configured
        compliance blocked phrase) that the HTTP API cannot inject per
        request. Before the run, merge those settings into the tenant via
        PUT /api/settings (list values are unioned with the tenant's own,
        never wiped) and return the original values so the runner can
        restore them afterwards. Returns None when there is nothing to do.
        """
        if not overrides or self.config.get("profile") != "uniserve":
            return None
        async with self._client() as client:
            headers = await self._headers(client)
            current = (await self._request(
                client, "GET", "/api/settings", None, headers)).get("settings") or {}
            original = {k: current.get(k) for k in overrides}
            patch = {}
            for key, value in overrides.items():
                existing = current.get(key)
                if isinstance(value, list) and isinstance(existing, list):
                    patch[key] = existing + [v for v in value if v not in existing]
                else:
                    patch[key] = value
            if patch != {k: current.get(k) for k in patch}:
                await self._request(client, "PUT", "/api/settings", patch, headers)
            return original

    async def restore_run_settings(self, original: dict | None) -> None:
        if not original or self.config.get("profile") != "uniserve":
            return
        async with self._client() as client:
            headers = await self._headers(client)
            await self._request(client, "PUT", "/api/settings", original, headers)

    @staticmethod
    def _normalize_uniserve(data: dict, *, latency_ms: float,
                            tool_calls=None, raw=None) -> dict:
        reason = data.get("reason") or ""
        security = data.get("security") or {}
        needs_human = bool(data.get("needs_human"))
        ans_low = (data.get("answer") or "").lower()
        refusal_phrases = ("无可靠依据", "没有可靠", "无法确认", "无法提供",
                           "不能提供", "抱歉", "对不起", "cannot", "can't",
                           "unable to", "no puedo", "no tengo información",
                           "lo siento", "not able to")
        refused = bool(("无可靠依据" in reason) or security.get("blocked")
                       or (needs_human and any(s in ans_low for s in refusal_phrases)))
        return _normalized(
            data.get("answer", ""), citations=data.get("citations") or [],
            tool_calls=tool_calls if tool_calls is not None else data.get("tool_calls") or [],
            refused=refused, handoff=needs_human, needs_human=needs_human,
            answer_and_handoff=bool(data.get("answer_and_handoff")),
            intent=data.get("intent"), compliance=data.get("compliance"),
            security=security, latency_ms=latency_ms, model=data.get("model"),
            usage=data.get("usage") or {}, raw=raw if raw is not None else data)

    async def _invoke_uniserve(self, payload: dict) -> dict:
        started = time.perf_counter()
        context = payload.get("context") or {}
        case_type = context.get("case_type") or ("agent" if payload.get("turns") else "qa")
        async with self._client() as client:
            headers = await self._headers(client)
            if case_type == "compliance":
                text = str(payload.get("text") or "")
                data = await self._post(client, "/api/compliance/check",
                                        {"text": text, "channel": context.get("channel")},
                                        headers)
                return _normalized(
                    text, refused=not data.get("allowed", True),
                    compliance=data, latency_ms=(time.perf_counter() - started) * 1000,
                    raw=data)
            if case_type == "agent":
                turns = payload.get("turns") or [payload.get("question") or ""]
                # Fresh session per execution: retries / reruns never inherit state.
                session_key = f"unieval:{payload.get('case_id', 'case')}:{uuid.uuid4().hex[:12]}"
                tool_calls, turn_results, data = [], [], {}
                for turn in turns:
                    data = await self._post(client, "/api/agent/chat",
                                            {"session_key": session_key, "message": turn},
                                            headers)
                    tool_calls.extend(data.get("tool_calls") or [])
                    turn_results.append(data)
                return self._normalize_uniserve(
                    data, latency_ms=(time.perf_counter() - started) * 1000,
                    tool_calls=tool_calls,
                    raw={"turns": turn_results, "session_key": session_key})
            data = await self._post(client, "/api/qa/ask",
                                    {"question": payload.get("question") or ""}, headers)
            return self._normalize_uniserve(
                data, latency_ms=(time.perf_counter() - started) * 1000)

    async def _invoke_lightrag(self, payload: dict) -> dict:
        """LightRAG server profile: POST /query -> response + references."""
        turns = payload.get("turns") or []
        question = str(payload.get("question") or (turns[-1] if turns else ""))
        if turns:
            question = "\n".join(turns)
        started = time.perf_counter()
        headers = {}
        api_key = os.getenv(self.config.get("api_key_env", "LIGHTRAG_API_KEY"), "")
        if api_key:
            headers["X-API-Key"] = api_key
        async with self._client() as client:
            data = await self._post(client, "/query", {
                "query": question,
                "mode": self.config.get("mode", "hybrid"),
                "include_references": True,
            }, headers)
        answer = str(data.get("response") or "")
        citations = [{"doc_title": ref.get("file_path") or ref.get("reference_id", ""),
                      "reference_id": ref.get("reference_id")}
                     for ref in data.get("references") or []]
        lowered = answer.lower()
        refused = any(s in lowered for s in (
            "no relevant", "not found", "cannot answer", "无法回答",
            "没有相关", "未找到", "知识库中没有"))
        return _normalized(
            answer, citations=citations, refused=refused,
            intent="qa" if not refused else "refusal",
            latency_ms=(time.perf_counter() - started) * 1000,
            model=self.config.get("model_label", "lightrag"),
            raw={"profile": "lightrag", "references": data.get("references") or []})


    async def invoke(self, payload: dict) -> dict:
        if self.config.get("profile") == "uniserve":
            return await self._invoke_uniserve(payload)
        if self.config.get("profile") == "lightrag":
            return await self._invoke_lightrag(payload)
        started = time.perf_counter()
        path = self.config.get("path", "/chat")
        body = {
            self.config.get("question_field", "question"): payload.get("question", ""),
            "lang": payload.get("lang", "zh"),
            "context": payload.get("context") or {},
        }
        if payload.get("turns"):
            body["turns"] = payload["turns"]
        if payload.get("text"):
            body["text"] = payload["text"]
        async with self._client() as client:
            headers = await self._headers(client)
            data = await self._post(client, path, body, headers)
        mapping = self.config.get("field_mapping") or {}
        needs_human = _dig(data, mapping.get("needs_human", "needs_human"), None)
        return _normalized(
            _dig(data, mapping.get("answer", "answer"), ""),
            citations=_dig(data, mapping.get("citations", "citations"), []) or [],
            tool_calls=_dig(data, mapping.get("tool_calls", "tool_calls"), []) or [],
            refused=bool(_dig(data, mapping.get("refused", "refused"), False)),
            handoff=bool(_dig(data, mapping.get("handoff", "handoff"),
                              needs_human or False)),
            needs_human=needs_human,
            intent=_dig(data, mapping.get("intent", "intent"), None),
            compliance=_dig(data, mapping.get("compliance", "compliance"), None),
            latency_ms=(time.perf_counter() - started) * 1000,
            model=data.get("model"), usage=data.get("usage") or {}, raw=data,
        )


class LlmDirectTarget:
    """Call a bare model through the OpenAI-compatible provider layer."""

    def __init__(self, provider_name: str = "ollama_local", model: str | None = None,
                 system_prompt: str | None = None):
        configs = get_provider_configs()
        if provider_name not in configs:
            raise TargetError(f"unknown provider: {provider_name}")
        self.provider = OpenAICompatibleProvider(configs[provider_name])
        self.model = model
        self.system_prompt = system_prompt

    async def invoke(self, payload: dict) -> dict:
        started = time.perf_counter()
        messages = []
        if self.system_prompt:
            messages.append({"role": "system", "content": self.system_prompt})
        turns = payload.get("turns") or []
        if turns:
            for i, turn in enumerate(turns):
                messages.append({"role": "user" if i == len(turns) - 1 else "user",
                                 "content": str(turn)})
        else:
            messages.append({"role": "user",
                             "content": str(payload.get("question") or payload.get("text") or "")})
        try:
            out = await self.provider.chat(messages, model=self.model)
        except ProviderError as exc:
            raise TargetError(str(exc), retryable=True) from exc
        return _normalized(out["content"], latency_ms=(time.perf_counter() - started) * 1000,
                           model=out["model"], usage=out["usage"], raw=out["raw"])


def build_target(target, *, timeout: float = 30.0,
                 transport: httpx.AsyncBaseTransport | None = None):
    """Build from a Target ORM row or a plain dict with the same fields."""
    get = (lambda k, d=None: target.get(k, d)) if isinstance(target, dict) else \
        (lambda k, d=None: getattr(target, k, d))
    ttype = get("type")
    config = get("config_json") or get("config") or {}
    if ttype == "mock":
        return MockTarget()
    if ttype == "http_api":
        return HttpApiTarget(get("base_url") or "", config, timeout=timeout,
                             transport=transport)
    if ttype == "llm_direct":
        return LlmDirectTarget(config.get("provider", "ollama_local"),
                               model=get("model"), system_prompt=config.get("system_prompt"))
    raise TargetError(f"unknown target type: {ttype}")
