"""Ollama 客户端：统一 chat / stream / embed 调用入口。

本版包含：
  - chat / stream：原有方法（保留 keep_alive 读 yml 的修复）
  - embed / embed_batch：知识库入库 + 检索用（走 /api/embed）
    · 内部自动持有 GPUResource.OLLAMA_EMBEDDING 租约
    · 与 chat 共存（8GB 上 chat 4.7G + bge 1.2G = 5.9G < 8G）
    · 外层已有 GPU 租约时命中 ContextVar 嵌套识别，不重复抢锁
"""

import json
import requests

from app.config.loader import config
from app.core.logger import logger


class LLMTimeoutError(Exception):
    """Ollama 调用超时（连接超时 / 读取超时）。"""
    pass


class OllamaClient:
    DEFAULT_HOST = "http://localhost:11434"

    def _resolve_host(self, service: str = None) -> str:
        if service:
            host = config.get(f"ollama.hosts.{service}")
            if host:
                return host.rstrip("/")
        base = config.get("ollama.base_url")
        if base:
            return base.rstrip("/")
        return self.DEFAULT_HOST

    def get_unload_hosts(self):
        hosts = set()
        hosts_map = config.get("ollama.hosts", {}) or {}
        for h in hosts_map.values():
            if h:
                hosts.add(h.rstrip("/"))
        base = config.get("ollama.base_url")
        if base:
            hosts.add(base.rstrip("/"))
        if not hosts:
            hosts.add(self.DEFAULT_HOST)
        return hosts

    def _get_url(self, service: str):
        return f"{self._resolve_host(service)}/api/chat"

    def _timeout(self, stream: bool):
        connect = config.get("ollama.timeout.connect", 8)
        if stream:
            read = config.get("ollama.timeout.read_stream", 300)
        else:
            read = config.get("ollama.timeout.read_chat", 300)
        return (connect, read)

    def _build_payload(self, model_key: str, messages: list, stream: bool,
                       keep_alive, format: str, temperature: float):
        model = config.get(f"ollama.models.{model_key}")
        if not model:
            raise ValueError(f"未配置模型: ollama.models.{model_key}")

        # keep_alive=None 时读 yml；显式传值仍然优先
        if keep_alive is None:
            keep_alive = config.get(f"ollama.keep_alive.{model_key}", "-1")
        if str(keep_alive) == "-1":
            keep_alive = "-1m"

        num_predict = int(
            config.get(f"ollama.num_predict.{model_key}",
                       config.get("ollama.num_predict.default", 4096))
        )
        num_ctx = int(
            config.get(f"ollama.num_ctx.{model_key}",
                       config.get("ollama.num_ctx.default",
                                  config.get("ollama.default_num_ctx", 32768)))
        )

        payload = {
            "model": model,
            "messages": messages,
            "stream": stream,
            "keep_alive": keep_alive,
            "options": {
                "temperature": temperature,
                "num_ctx": num_ctx,
                "num_predict": num_predict,
            },
        }
        if format == "json":
            payload["format"] = "json"
        return payload

    # ──────────── chat / stream ────────────

    def chat(self, service: str, model_key: str, messages: list,
             keep_alive: str | None = None, format: str = "",
             temperature: float = 0.7) -> str:
        url = self._get_url(service)
        payload = self._build_payload(model_key, messages, False, keep_alive, format, temperature)

        from app.core.llm_tracker import track_llm

        with track_llm(service=service, model_key=model_key) as t:
            try:
                res = requests.post(url, json=payload, timeout=self._timeout(False))
            except requests.exceptions.Timeout as e:
                logger.error(f"【OllamaClient】请求超时 service={service} model={model_key}: {e}")
                raise LLMTimeoutError(f"Ollama 调用超时(service={service})") from e
            try:
                if res.status_code != 200:
                    logger.error(f"【OllamaClient】HTTP {res.status_code}: {res.text[:500]}")
                res.raise_for_status()

                data = res.json()
                t.from_ollama_response(data)
                msg = data.get("message", {}) or {}
                thinking = (msg.get("thinking") or "").strip()
                content = (msg.get("content") or "").strip()
                if thinking:
                    return f"<think>\n{thinking}\n</think>\n\n{content}"
                return content
            except requests.exceptions.RequestException as e:
                logger.error(f"【OllamaClient】请求失败: {e}")
                raise
            except Exception as e:
                logger.error(f"【OllamaClient】响应解析失败: {e}")
                raise

    def stream(self, service: str, model_key: str, messages: list,
               keep_alive: str | None = None, temperature: float = 0.6):
        url = self._get_url(service)
        payload = self._build_payload(model_key, messages, True, keep_alive, "", temperature)

        from app.core.llm_tracker import track_llm

        with track_llm(service=service, model_key=model_key) as t:
            try:
                with requests.post(url, json=payload, stream=True, timeout=self._timeout(True)) as r:
                    if r.status_code != 200:
                        logger.error(f"【OllamaClient】流式 HTTP {r.status_code}: {r.text[:500]}")
                    r.raise_for_status()
                    for line in r.iter_lines():
                        if line:
                            data = json.loads(line)
                            t.from_ollama_chunk(data)
                            msg = data.get("message", {}) or {}
                            thinking_chunk = msg.get("thinking")
                            content_chunk = msg.get("content")
                            if thinking_chunk:
                                yield thinking_chunk
                            if content_chunk:
                                yield content_chunk
                            if data.get("done"):
                                break
            except requests.exceptions.Timeout as e:
                logger.error(f"【OllamaClient】流式超时 service={service} model={model_key}: {e}")
                raise LLMTimeoutError(f"Ollama 流式调用超时(service={service})") from e
            except requests.exceptions.RequestException as e:
                logger.error(f"【OllamaClient】流式请求失败: {e}")
                raise

    # ──────────── 向量化接口（embedding）────────────

    def embed(self, text: str, model_key: str = "embedding",
              keep_alive: str | None = None) -> list:
        """单条文本向量化。空文本返回 []。"""
        if not text or not isinstance(text, str) or not text.strip():
            return []
        with self._embed_lease():
            results = self._embed_raw_batch([text], model_key, keep_alive)
        return results[0] if results else []

    def embed_batch(self, texts, model_key: str = "embedding",
                    keep_alive: str | None = None,
                    batch_size: int = 16) -> list:
        """批量文本向量化。

        texts: 元素可以是 str / DocumentChunk（带 .content）/ 其它对象
        batch_size: 每批发送条数（显存小的机器建议 8-16）
        """
        if not texts:
            return []

        clean = []
        for t in texts:
            if isinstance(t, str):
                s = t
            elif hasattr(t, "content") and isinstance(getattr(t, "content", None), str):
                s = t.content
            else:
                s = str(t)
            clean.append(s)

        if not clean:
            return []

        results = []
        with self._embed_lease():
            for i in range(0, len(clean), batch_size):
                batch = clean[i:i + batch_size]
                results.extend(self._embed_raw_batch(batch, model_key, keep_alive))
        return results

    def _embed_lease(self):
        """embedding 专用 GPU 租约（延迟导入避免循环依赖）。"""
        from app.core.gpu_lock import gpu_lock, GPUResource, DEFAULT_TIMEOUTS
        return gpu_lock.lease(
            GPUResource.OLLAMA_EMBEDDING,
            task="embedding",
            timeout=DEFAULT_TIMEOUTS.get(GPUResource.OLLAMA_EMBEDDING, 30),
        )

    def _embed_raw_batch(self, texts: list, model_key: str,
                         keep_alive: str | None) -> list:
        """底层：调 Ollama /api/embed（不含锁）。"""
        model = config.get(f"ollama.models.{model_key}")
        if not model:
            raise ValueError(f"未配置模型: ollama.models.{model_key}")

        if keep_alive is None:
            keep_alive = config.get(f"ollama.keep_alive.{model_key}", "5m")
        if str(keep_alive) == "-1":
            keep_alive = "-1m"

        base = self._resolve_host("embedding")
        url = f"{base}/api/embed"
        payload = {
            "model": model,
            "input": texts,
            "keep_alive": keep_alive,
        }

        from app.core.llm_tracker import track_llm
        with track_llm(service="embedding", model_key=model_key) as t:
            try:
                r = requests.post(url, json=payload, timeout=self._timeout(False))
                if r.status_code != 200:
                    logger.error(f"【OllamaClient】embed HTTP {r.status_code}: {r.text[:300]}")
                r.raise_for_status()
                data = r.json()
                t.from_ollama_response(data)
                embs = data.get("embeddings") or []
                # 兼容"单条返回一维数组"的旧格式
                if embs and isinstance(embs[0], (int, float)):
                    embs = [embs]
                if not embs:
                    logger.warning(f"【OllamaClient】embed 返回空向量 model={model} texts={len(texts)}")
                return embs
            except requests.exceptions.Timeout as e:
                logger.error(f"【OllamaClient】embed 超时 model={model} url={url}: {e}")
                raise LLMTimeoutError(f"Ollama embed 超时(model={model})") from e
            except requests.exceptions.RequestException as e:
                logger.error(f"【OllamaClient】embed 请求失败: {e}")
                raise
            except Exception as e:
                logger.error(f"【OllamaClient】embed 响应解析失败: {e}")
                raise


ollama_client = OllamaClient()