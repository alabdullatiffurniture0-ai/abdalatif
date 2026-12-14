# -*- coding: utf-8 -*-
"""Pure helpers for the WhatsApp AI assistant.

No Odoo imports here on purpose: this file can be unit-tested outside Odoo.
The LLM is reached through the OpenAI-compatible Chat Completions API, which
Google AI Studio (Gemini) exposes at
https://generativelanguage.googleapis.com/v1beta/openai/
"""
import re
import time

import requests

HANDOVER_TAG = "[HANDOVER]"


class LLMError(Exception):
    """Raised when the LLM call fails or returns an unusable answer."""


def normalize_number(number):
    """Keep digits only and drop a leading 00 (international prefix)."""
    digits = re.sub(r"\D", "", number or "")
    if digits.startswith("00"):
        digits = digits[2:]
    return digits


def parse_number_list(text):
    """Parse a whitelist written one number per line (commas also accepted)."""
    numbers = set()
    for chunk in re.split(r"[\n,;]+", text or ""):
        digits = normalize_number(chunk)
        if digits:
            numbers.add(digits)
    return numbers


def parse_keywords(text):
    return [k.strip().lower() for k in re.split(r"[\n,،]+", text or "") if k.strip()]


def contains_keyword(text, keywords):
    lowered = (text or "").lower()
    return any(k and k in lowered for k in keywords)


def build_system_content(system_prompt, knowledge_base):
    content = (system_prompt or "").strip()
    kb = (knowledge_base or "").strip()
    if kb:
        content += "\n\n# قاعدة المعرفة\n" + kb
    content += (
        "\n\n# التحويل لموظف\n"
        "إذا العميل طلب يكلم موظف، أو كان معصب، أو طلبه خارج المهام، أو ما لقيتي المعلومة، "
        "ردي بجملة قصيرة إنك بتحولينه لزميلتك، واكتبي في آخر الرد بالضبط: " + HANDOVER_TAG
    )
    return content


def build_messages(system_content, history):
    """history: list of (role, text) oldest first, role in {'user', 'assistant'}."""
    messages = [{"role": "system", "content": system_content}]
    for role, text in history:
        text = (text or "").strip()
        if not text:
            continue
        if messages[-1]["role"] == role and role != "system":
            # merge consecutive messages from the same side (customer sends 3 short lines)
            messages[-1]["content"] += "\n" + text
        else:
            messages.append({"role": role, "content": text})
    return messages


def build_payload(model, messages, temperature=0.3, max_tokens=600, reasoning_effort=None):
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if reasoning_effort and reasoning_effort != "default":
        payload["reasoning_effort"] = reasoning_effort
    return payload


def parse_response(data):
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise LLMError("Unexpected LLM response: %s" % str(data)[:500])
    if isinstance(content, list):  # some providers return content parts
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    content = (content or "").strip()
    if not content:
        raise LLMError("Empty LLM response")
    return content


def split_handover(reply):
    """Return (clean_reply, handover_requested)."""
    if HANDOVER_TAG in reply:
        return reply.replace(HANDOVER_TAG, "").strip(), True
    return reply, False


def chat_completion(base_url, api_key, payload, timeout=30, session=None):
    """Call an OpenAI-compatible /chat/completions endpoint. Returns (text, seconds)."""
    if not api_key:
        raise LLMError("API key is not set")
    url = (base_url or "").rstrip("/") + "/chat/completions"
    http = session or requests
    started = time.monotonic()
    try:
        response = http.post(
            url,
            json=payload,
            headers={"Authorization": "Bearer %s" % api_key, "Content-Type": "application/json"},
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise LLMError("Connection error: %s" % exc)
    elapsed = time.monotonic() - started
    if response.status_code >= 400:
        raise LLMError("HTTP %s: %s" % (response.status_code, response.text[:500]))
    try:
        data = response.json()
    except ValueError:
        raise LLMError("Invalid JSON from LLM: %s" % response.text[:500])
    return parse_response(data), elapsed
