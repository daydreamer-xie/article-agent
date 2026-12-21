"""大模型调用（OpenAI 兼容协议，零第三方依赖）。

兼容 DeepSeek / 通义千问 / 智谱 GLM / Moonshot / OpenAI 等提供 /v1/chat/completions 的服务。
未配置密钥时不抛致命错误，由上层降级为纯规则处理，并明确提示用户。
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

from ..config import read_settings
from ..security import decrypt


class LLMError(RuntimeError):
    pass


def _cfg() -> dict:
    s = read_settings()
    key = decrypt(s.get("llm_api_key", ""))
    return {
        "base_url": (s.get("llm_base_url") or "").rstrip("/"),
        "model": s.get("llm_model") or "",
        "api_key": key,
        "temperature": float(s.get("llm_temperature") or 0.4),
        "timeout": int(s.get("llm_timeout") or 120),
        "enabled": bool(s.get("llm_enabled")) and bool(key),
    }


def is_configured() -> bool:
    c = _cfg()
    return bool(c["enabled"] and c["base_url"] and c["model"])


def _endpoint(base_url: str) -> str:
    if base_url.endswith("/chat/completions"):
        return base_url
    if base_url.endswith("/v1"):
        return base_url + "/chat/completions"
    return base_url + "/v1/chat/completions"


def chat(messages: list[dict], json_mode: bool = True, temperature: float | None = None,
         max_tokens: int = 4096) -> str:
    c = _cfg()
    if not c["api_key"]:
        raise LLMError("未配置大模型 API Key，请前往「设置」填写。")
    payload: dict = {
        "model": c["model"],
        "messages": messages,
        "temperature": c["temperature"] if temperature is None else temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    req = urllib.request.Request(
        _endpoint(c["base_url"]),
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {c['api_key']}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=c["timeout"]) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8")[:400]
        except Exception:
            pass
        if e.code == 401:
            raise LLMError("API Key 无效或已过期（401）。请检查设置中的密钥。") from e
        if e.code == 404:
            raise LLMError(f"接口地址不正确（404）：{_endpoint(c['base_url'])}") from e
        if e.code == 429:
            raise LLMError("请求过于频繁或额度不足（429）。请稍后重试或检查账户余额。") from e
        raise LLMError(f"大模型接口返回 {e.code}：{detail}") from e
    except urllib.error.URLError as e:
        raise LLMError(f"无法连接大模型服务：{e.reason}。请检查网络与接口地址。") from e
    except TimeoutError as e:
        raise LLMError("大模型请求超时，可在设置中调大超时时间。") from e

    try:
        return data["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError) as e:
        raise LLMError(f"大模型返回结构异常：{str(data)[:300]}") from e


def chat_json(messages: list[dict], temperature: float | None = None) -> dict:
    raw = chat(messages, json_mode=True, temperature=temperature)
    return parse_json(raw)


def parse_json(raw: str) -> dict:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except Exception:
        pass
    m = re.search(r"\{.*\}", text, flags=re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except Exception:
            pass
    raise LLMError("大模型返回内容不是有效 JSON，请重试或更换模型。")


def test_connection() -> dict:
    c = _cfg()
    if not c["api_key"]:
        return {"ok": False, "message": "未填写 API Key"}
    try:
        out = chat(
            [{"role": "user", "content": "只回复 JSON：{\"ok\":true}"}],
            json_mode=True,
            max_tokens=32,
        )
        return {"ok": True, "message": "连接成功", "model": c["model"], "sample": out[:80]}
    except LLMError as e:
        return {"ok": False, "message": str(e)}
    except Exception as e:  # pragma: no cover
        return {"ok": False, "message": f"未知错误：{e}"}
