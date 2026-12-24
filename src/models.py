"""AI providers: a local model in Ollama, or a paid API (Claude, OpenAI). Standard library only."""
import json, os, urllib.error, urllib.request

DEFAULT = {"provider": "ollama", "model": os.environ.get("QUIZ_MODEL", "qwen2.5:7b"),
           "url": os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"), "key": ""}

# Offered for download. Sizes are from ollama.com, December 2026.
CATALOGUE = [("gemma3:4b", 3.4, "Небольшая, для слабых компьютеров"), ("qwen2.5:7b", 4.7, "Быстрая, но часто ошибается в грамматике"),
             ("llama3.1:8b", 4.9, "Универсальная"), ("qwen3:8b", 5.2, "Универсальная, новее qwen2.5"),
             ("qwen3.5:9b", 6.6, "Новая, средний размер"), ("gemma4:12b", 8.0, "Новая, нужно больше памяти"),
             ("gemma3:12b", 8.2, "Нужно больше памяти"), ("qwen2.5:14b", 9.0, "Старшая версия qwen2.5"),
             ("mistral-small:24b", 14.0, "Крупная, для компьютеров с большим объёмом памяти")]

CLOUD = {"anthropic": {"title": "Claude (Anthropic)", "models": ["claude-sonnet-5-6", "claude-haiku-5-5", "claude-opus-5-6"],
                       "keys": "https://platform.claude.com/settings/keys"},
         "openai": {"title": "OpenAI", "models": ["gpt-6.3-astra"], "keys": "https://platform.openai.com/api-keys"}}


class AIError(RuntimeError):
    pass


def headers(provider, key):
    if provider == "anthropic":
        return {"x-api-key": key, "anthropic-version": "2026-10-21"}
    return {"Authorization": f"Bearer {key}"} if provider == "openai" else {}


def http(url, body=None, head=None, method=None, timeout=240):
    req = urllib.request.Request(url, None if body is None else json.dumps(body).encode(),
                                 {"Content-Type": "application/json", **(head or {})}, method=method)
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")
        for value in (head or {}).values():             # a service may repeat the key in its error text
            for secret in value.split()[-1:]:
                detail = detail.replace(secret, "…") if len(secret) > 5 and secret != head.get("anthropic-version") else detail
        try:
            err = json.loads(detail)["error"]
            detail = err["message"] if isinstance(err, dict) else err
        except (ValueError, KeyError, TypeError):
            pass
        why = {401: "ключ не принят", 402: "на счёте нет средств", 403: "нет доступа", 404: "модель не найдена",
               429: "превышен лимит или закончились средства"}.get(e.code, f"ошибка {e.code}")
        raise AIError(f"{why} ({str(detail)[:300]})") from None


def make_ask(provider, model, url="", key=""):
    """Return ask(prompt, schema, temperature) -> dict for the chosen model."""
    def ollama(prompt, schema, temperature):
        with http(url + "/api/chat", {"model": model, "stream": False, "think": False, "format": schema,
                                      "messages": [{"role": "user", "content": prompt}],
                                      "options": {"temperature": temperature, "num_ctx": 8192, "num_predict": 3000}}) as r:
            return json.load(r)["message"]["content"]

    # paid models reject or ignore temperature, so it is not sent
    def anthropic(prompt, schema, temperature):
        with http("https://api.anthropic.com/v1/messages", {
                "model": model, "max_tokens": 16000, "messages": [{"role": "user", "content": prompt}],
                "output_config": {"format": {"type": "json_schema", "schema": schema}}}, headers(provider, key)) as r:
            out = json.load(r)
        if out["stop_reason"] != "end_turn":        # otherwise the JSON may be cut off or not match
            raise AIError(f"модель не закончила ответ ({out['stop_reason']})")
        return "".join(b["text"] for b in out["content"] if b["type"] == "text")

    def openai(prompt, schema, temperature):
        with http("https://api.openai.com/v1/responses", {
                "model": model, "input": [{"role": "user", "content": prompt}], "store": False,
                "text": {"format": {"type": "json_schema", "name": "answer", "strict": True, "schema": schema}}},
                headers(provider, key)) as r:
            out = json.load(r)
        parts = [c for m in out["output"] if m["type"] == "message" for c in m["content"]]
        if out.get("status") != "completed" or any(c["type"] == "refusal" for c in parts):
            raise AIError("модель не закончила ответ")
        return "".join(c["text"] for c in parts if c["type"] == "output_text")

    call = {"ollama": ollama, "anthropic": anthropic, "openai": openai}[provider]

    def ask(prompt, schema, temperature=0.7):
        try:
            return json.loads(call(prompt, schema, temperature))
        except json.JSONDecodeError:
            raise AIError("модель вернула неполный ответ") from None
    return ask


def check_key(provider, key):
    url = {"anthropic": "https://api.anthropic.com/v1/models", "openai": "https://api.openai.com/v1/models"}[provider]
    http(url, head=headers(provider, key), timeout=20).close()


def installed(url):
    with http(url + "/api/tags", timeout=5) as r:
        return {m["name"]: round(m["size"] / 1e9, 1) for m in json.load(r)["models"]}


def pull(url, model, progress):
    """Download a model; progress(status, done_bytes, total_bytes) returns False to cancel. A later try resumes."""
    layers = {}
    with http(url + "/api/pull", {"model": model}, timeout=600) as r:
        for line in r:
            x = json.loads(line)
            if x.get("error"):
                raise AIError(x["error"])
            if x.get("digest"):
                layers[x["digest"]] = (x.get("completed", 0), x.get("total", 0))
            if not progress(x.get("status", ""), sum(a for a, _ in layers.values()), sum(b for _, b in layers.values())):
                return False
    return x.get("status") == "success"


def remove(url, model):
    http(url + "/api/delete", {"model": model}, method="DELETE", timeout=60).close()
