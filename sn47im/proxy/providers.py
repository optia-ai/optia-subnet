"""Detector, embedder and judge providers for the proxy.

Every detector returns p_human in 0..1 (>= 0.5 passes). Paid detectors are thin httpx clients; their API key comes
from the environment only, is held in a private attribute, and never appears in logs, reprs or errors. A detector
without its key or model reports available() == False, which the app turns into `skipped: disabled`.

CPU models (the open RAID detector, bge-m3, Binoculars) load on first use and run one call at a time through
CpuRunner, so the proxy stays polite on a shared box. Binoculars unloads after BINOCULARS_IDLE_S unused.
"""
from __future__ import annotations

import asyncio
import gc
import hashlib
import importlib.util
import logging
import math
import os
import re
import secrets
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from .config import ProxyConfig

log = logging.getLogger("sn47.proxy")


def _has(mod: str) -> bool:
    try:
        return importlib.util.find_spec(mod) is not None
    except (ImportError, ValueError):
        return False


def _clip(p: float) -> float:
    p = float(p)
    if math.isnan(p):
        raise ValueError("detector returned NaN")
    return max(0.0, min(1.0, p))


# ---------------- CPU scheduling ----------------
class CpuRunner:
    """One CPU model call at a time (asyncio lock) on a small thread pool. torch and llama.cpp each use
    PROXY_TORCH_THREADS threads, so the proxy never takes more than that many cores for inference."""

    def __init__(self, threads: int = 4, workers: int = 2):
        self.threads = max(1, threads)
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="sn47-proxy-cpu")
        self._lock: asyncio.Lock | None = None
        self._torch_ready = False
        self._torch_lock = threading.Lock()

    @property
    def lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    async def run(self, fn, *args):
        async with self.lock:
            return await asyncio.get_running_loop().run_in_executor(self.pool, fn, *args)

    def torch(self):
        """Import torch once, with the thread limits set."""
        import torch
        with self._torch_lock:
            if not self._torch_ready:
                torch.set_num_threads(self.threads)
                try:
                    torch.set_num_interop_threads(1)
                except RuntimeError:   # only settable before the first parallel op
                    pass
                torch.set_grad_enabled(False)
                self._torch_ready = True
        return torch


# ---------------- paid HTTP detectors ----------------
def words_of(text: str) -> int:
    return len(text.split())


class HttpDetector:
    """Base for paid APIs. Subclasses set name, env_key, version and implement _detect(client, text)."""
    name = ""
    env_key = ""
    version = ""
    paid = True

    def __init__(self, transport=None, timeout: float = 90.0):
        self.__key = os.environ.get(self.env_key, "").strip()
        self._transport, self._timeout = transport, timeout
        self._client = None

    def __repr__(self) -> str:   # never show the key
        return f"<{type(self).__name__} {self.name} {'enabled' if self.available() else 'disabled'}>"

    def _key(self) -> str:
        return self.__key

    def available(self) -> bool:
        return bool(self.__key)

    def client(self):
        if self._client is None:
            import httpx
            self._client = httpx.AsyncClient(transport=self._transport, timeout=self._timeout)
        return self._client

    async def detect(self, text: str) -> float:
        if not self.available():
            raise RuntimeError(f"{self.name} disabled")
        r = await self._detect(self.client(), text)
        return _clip(r)

    async def _detect(self, client, text: str) -> float:
        raise NotImplementedError

    @staticmethod
    def _ok(r) -> dict:
        if r.status_code >= 400:   # status only: a response body may echo request details
            raise RuntimeError(f"HTTP {r.status_code}")
        return r.json()


class PangramDetector(HttpDetector):
    """Pangram Labs, docs.pangram.com (quickstart-rest, api-reference/ai-detection), checked Dec 13 2026:
    POST {BASE}/task  x-api-key, {"text", "model": "pangram-4", "public_dashboard_link": false} -> {"task_id"}
    GET  {BASE}/task/{task_id} until stage is STAGE_SUCCESS or STAGE_FAILED.
    Result: fraction_ai, fraction_ai_assisted, fraction_human (0..1 shares of the text), prediction_short.
    p_human = fraction_human (AI-assisted text does not count as human). Price $0.05 per 100 words."""
    name, env_key = "pangram", "PANGRAM_API_KEY"
    BASE = "https://text.external-api.pangram.com"
    MODEL = (os.environ.get("PANGRAM_MODEL", "").strip() or "pangram-4")
    version = f"pangram:{MODEL}"
    poll_s, max_wait_s = 1.0, 120.0

    async def _detect(self, client, text: str) -> float:
        h = {"x-api-key": self._key(), "Content-Type": "application/json"}
        d = self._ok(await client.post(f"{self.BASE}/task", headers=h, json={"text": text, "model": self.MODEL, "public_dashboard_link": False}))
        task = d.get("task_id")
        deadline = time.monotonic() + self.max_wait_s
        while d.get("stage") != "STAGE_SUCCESS":
            if d.get("stage") == "STAGE_FAILED":
                raise RuntimeError("pangram task failed")
            if not task or time.monotonic() > deadline:
                raise RuntimeError("pangram task timed out")
            await asyncio.sleep(self.poll_s)
            d = self._ok(await client.get(f"{self.BASE}/task/{task}", headers={"x-api-key": self._key()}))
        if d.get("fraction_human") is not None:
            return float(d["fraction_human"])
        return 1.0 - float(d.get("fraction_ai", 0.0)) - float(d.get("fraction_ai_assisted", 0.0))


class GptZeroDetector(HttpDetector):
    """GPTZero, docs.gptzero.me and gptzero.me/developers, checked Dec 13 2026:
    POST https://api.gptzero.me/v2/predict/text  x-api-key, {"document": text}
    Result: class_probabilities {human, ai, mixed}, predicted_class, confidence_category; nested under
    documents[0] (VERIFY the wrapper: the official page shows the fields, a third-party guide shows documents[0]).
    p_human = class_probabilities.human."""
    name, env_key = "gptzero", "GPTZERO_API_KEY"
    URL = "https://api.gptzero.me/v2/predict/text"
    VERSION_PIN = os.environ.get("GPTZERO_VERSION", "").strip()   # optional model version pin, sent as "version"
    version = f"gptzero:{VERSION_PIN or 'default'}"

    async def _detect(self, client, text: str) -> float:
        body = {"document": text}
        if self.VERSION_PIN:
            body["version"] = self.VERSION_PIN
        d = self._ok(await client.post(self.URL, json=body, headers={"x-api-key": self._key(), "Accept": "application/json"}))
        doc = (d.get("documents") or [d])[0]
        probs = doc.get("class_probabilities") or {}
        if "human" in probs:
            return float(probs["human"])
        if "completely_generated_prob" in doc:   # older response shape. VERIFY
            return 1.0 - float(doc["completely_generated_prob"])
        raise RuntimeError("gptzero: no class_probabilities in response")


class OriginalityDetector(HttpDetector):
    """Originality.ai API v3, docs.originality.ai/scan, checked Dec 13 2026:
    POST https://api.originality.ai/api/v3/scan (base URL VERIFY: the doc shows path "scan" under API v3)
    X-OAI-API-KEY, {"title", "content", "check_ai": true, "check_plagiarism": false, "check_facts": false,
    "check_readability": false, "check_grammar": false, "storeScan": false, "aiModelVersion": "model-5.0"}
    Result: results.ai.{model, prediction_label, ai_assisted_percent (0..100), sentences[].ai_score}.
    p_human = results.ai.confidence.Original if present, else 1 - ai_assisted_percent / 100 (VERIFY the scale)."""
    name, env_key = "originality", "ORIGINALITY_API_KEY"
    URL = "https://api.originality.ai/api/v3/scan"
    MODEL = (os.environ.get("ORIGINALITY_MODEL", "").strip() or "model-5.0")
    version = f"originality:{MODEL}"

    async def _detect(self, client, text: str) -> float:
        body = {"title": "sn47", "content": text, "check_ai": True, "check_plagiarism": False, "check_facts": False,
                "check_readability": False, "check_grammar": False, "storeScan": False, "aiModelVersion": self.MODEL}
        d = self._ok(await client.post(self.URL, json=body, headers={"X-OAI-API-KEY": self._key(), "Accept": "application/json"}))
        ai = (d.get("results") or d).get("ai") or {}
        conf = ai.get("confidence")
        if isinstance(conf, dict) and "Original" in conf:
            return float(conf["Original"])
        if ai.get("ai_assisted_percent") is not None:
            return 1.0 - float(ai["ai_assisted_percent"]) / 100.0
        raise RuntimeError("originality: no AI result in response")


class CopyleaksDetector(HttpDetector):
    """Copyleaks AI detector, docs.copyleaks.com/reference/actions/writer-detector/check, checked Dec 13 2026:
    POST https://api.copyleaks.com/v2/writer-detector/{scanId}/check  Bearer token,
    {"text" (255..100000 chars), "sandbox": false, "sensitivity": 2}. Result: summary.{human, ai}, results[].
    p_human = summary.human. Login (VERIFY): POST https://id.copyleaks.com/v3/account/login/api {"email", "key"}
    -> {"access_token"}, valid about 48 h. Needs COPYLEAKS_EMAIL and COPYLEAKS_API_KEY."""
    name, env_key = "copyleaks", "COPYLEAKS_API_KEY"
    LOGIN = "https://id.copyleaks.com/v3/account/login/api"
    URL = "https://api.copyleaks.com/v2/writer-detector/{scan_id}/check"
    version = "copyleaks:writer-detector-v2"
    TOKEN_TTL_S = 40 * 3600

    def __init__(self, transport=None, timeout: float = 90.0):
        super().__init__(transport, timeout)
        self._email = os.environ.get("COPYLEAKS_EMAIL", "").strip()
        self.__token, self._token_at = "", 0.0

    def available(self) -> bool:
        return super().available() and bool(self._email)

    async def _token(self, client, fresh: bool = False) -> str:
        if fresh or not self.__token or time.time() - self._token_at > self.TOKEN_TTL_S:
            d = self._ok(await client.post(self.LOGIN, json={"email": self._email, "key": self._key()}))
            self.__token, self._token_at = d["access_token"], time.time()
        return self.__token

    async def _detect(self, client, text: str) -> float:
        if len(text) < 255:
            raise RuntimeError("copyleaks needs at least 255 characters")
        body = {"text": text, "sandbox": False, "sensitivity": 2}
        url = self.URL.format(scan_id="sn47" + secrets.token_hex(12))
        r = await client.post(url, json=body, headers={"Authorization": f"Bearer {await self._token(client)}"})
        if r.status_code == 401:   # token expired early: log in again once
            r = await client.post(url, json=body, headers={"Authorization": f"Bearer {await self._token(client, fresh=True)}"})
        d = self._ok(r)
        return float(d["summary"]["human"])


class WinstonDetector(HttpDetector):
    """Winston AI, docs.gowinston.ai/api-reference/v2/ai-content-detection, checked Dec 13 2026:
    POST https://api.gowinston.ai/v2/ai-content-detection  Bearer key, {"text" (300..150000 chars), "version",
    "sentences": false, "language": "auto"}. Result: score 0..100, the human score. p_human = score / 100.
    One credit per word."""
    name, env_key = "winston", "WINSTON_API_KEY"
    URL = "https://api.gowinston.ai/v2/ai-content-detection"
    MODEL = (os.environ.get("WINSTON_VERSION", "").strip() or "latest")
    version = f"winston:{MODEL}"

    async def _detect(self, client, text: str) -> float:
        body = {"text": text, "version": self.MODEL, "sentences": False, "language": "auto"}
        d = self._ok(await client.post(self.URL, json=body, headers={"Authorization": f"Bearer {self._key()}"}))
        return float(d["score"]) / 100.0


class ZeroGptDetector(HttpDetector):
    """ZeroGPT business API. VERIFY all of it: no official doc could be fetched on Dec 13 2026.
    POST https://api.zerogpt.com/api/detect/detectText  header ApiKey, {"input_text": text}
    Result (third-party examples): data.fakePercentage 0..100 (share judged AI). p_human = 1 - fakePercentage / 100."""
    name, env_key = "zerogpt", "ZEROGPT_API_KEY"
    URL = "https://api.zerogpt.com/api/detect/detectText"   # VERIFY
    version = "zerogpt:detectText"

    async def _detect(self, client, text: str) -> float:
        d = self._ok(await client.post(self.URL, json={"input_text": text}, headers={"ApiKey": self._key()}))   # VERIFY header name
        data = d.get("data") or d
        if data.get("fakePercentage") is None:
            raise RuntimeError("zerogpt: no fakePercentage in response")
        return 1.0 - float(data["fakePercentage"]) / 100.0


# ---------------- CPU: open RAID-trained detector ----------------
_AI_LABELS = ("ai", "machine", "generated", "fake", "llm", "gpt")


class RaidDetector:
    """Open detector trained on RAID, on CPU via transformers. Default tabularisai/ai-text-detection
    (ModernBERT-base, 149M params, MIT, 512-token context; label 1 = AI). Long texts are scored in
    ~350-word chunks and averaged by length. Text is NFKC-normalised first, as the model card advises."""
    name, paid = "raid", False
    CHUNK_WORDS = 350

    def __init__(self, cfg: ProxyConfig, runner: CpuRunner):
        self.model_id, self.runner = cfg.open_detector_model, runner
        self.version = f"raid:{self.model_id}"
        self._m = None

    def available(self) -> bool:
        return _has("transformers") and _has("torch")

    def _load(self):
        if self._m is None:
            torch = self.runner.torch()
            from transformers import AutoModelForSequenceClassification, AutoTokenizer
            tok = AutoTokenizer.from_pretrained(self.model_id)
            model = AutoModelForSequenceClassification.from_pretrained(self.model_id).eval()
            labels = {int(k): str(v).lower() for k, v in (model.config.id2label or {}).items()}
            ai_idx = next((i for i, lab in labels.items() if set(re.split(r"[^a-z]+", lab)) & set(_AI_LABELS)), 1)
            self._m = (torch, tok, model, ai_idx)
            log.info("loaded open detector %s", self.model_id)
        return self._m

    def _sync(self, text: str) -> float:
        torch, tok, model, ai_idx = self._load()
        w = unicodedata.normalize("NFKC", text).split()
        chunks = [" ".join(w[i:i + self.CHUNK_WORDS]) for i in range(0, max(1, len(w)), self.CHUNK_WORDS)] or [text]
        total = ai = 0.0
        for c in chunks:
            enc = tok(c, truncation=True, max_length=512, return_tensors="pt")
            logits = model(**enc).logits[0]
            if logits.shape[-1] == 1:
                p_ai = float(torch.sigmoid(logits)[0])
            else:
                p_ai = float(torch.softmax(logits.float(), dim=-1)[ai_idx])
            n = max(1, len(c.split()))
            ai, total = ai + p_ai * n, total + n
        return 1.0 - ai / total

    async def detect(self, text: str) -> float:
        return _clip(await self.runner.run(self._sync, text))


# ---------------- CPU: bge-m3 embeddings ----------------
class BgeM3Embedder:
    """BAAI/bge-m3 dense vectors (CLS pooling, L2-normalised), the same as FlagEmbedding's dense output.
    Loaded with plain transformers so only the weights are downloaded (not the repo's ONNX copy)."""
    name = "bge-m3"

    def __init__(self, cfg: ProxyConfig, runner: CpuRunner):
        self.model_id, self.runner, self.max_tokens = cfg.embed_model, runner, cfg.embed_max_tokens
        self.version = f"embed:{self.model_id}:{self.max_tokens}"
        self._m = None

    def available(self) -> bool:
        return _has("transformers") and _has("torch")

    def _load(self):
        if self._m is None:
            torch = self.runner.torch()
            from transformers import AutoModel, AutoTokenizer
            self._m = (torch, AutoTokenizer.from_pretrained(self.model_id), AutoModel.from_pretrained(self.model_id).eval())
            log.info("loaded embedder %s", self.model_id)
        return self._m

    def _sync(self, texts: list[str]) -> list[list[float]]:
        torch, tok, model = self._load()
        out = []
        for i in range(0, len(texts), 2):   # small batches keep peak RAM low
            enc = tok(texts[i:i + 2], padding=True, truncation=True, max_length=self.max_tokens, return_tensors="pt")
            cls = model(**enc).last_hidden_state[:, 0]
            out += torch.nn.functional.normalize(cls.float(), p=2, dim=-1).tolist()
        return out

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return await self.runner.run(self._sync, list(texts))


# ---------------- CPU: Binoculars ----------------
def _logsumexp(row) -> float:
    m = max(row)
    return m + math.log(sum(math.exp(x - m) for x in row))


def _binoculars_py(obs, perf, ids) -> float:
    n = len(ids)
    lsp = []
    for row in perf:
        z = _logsumexp(row)
        lsp.append([x - z for x in row])
    ppl = sum(-lsp[i][ids[i + 1]] for i in range(n - 1)) / (n - 1)
    x = 0.0
    for i in range(n):
        z = _logsumexp(obs[i])
        x += sum(-math.exp(o - z) * lp for o, lp in zip(obs[i], lsp[i]))
    return ppl / (x / n)


def binoculars_score(observer_logits, performer_logits, ids) -> float:
    """Binoculars score as in the reference implementation (github.com/ahans30/Binoculars, detector.py and
    metrics.py), which is what the 0.9015 threshold was calibrated on:
        log-ppl  = mean_i CE(performer_logits[i], ids[i+1])                      over i = 0..L-2
        x-ppl    = mean_i sum_v softmax(observer_logits[i])_v * -log_softmax(performer_logits[i])_v   over i = 0..L-1
        score    = log-ppl / x-ppl
    The paper writes the numerator as M1's log-perplexity; the released code (and its thresholds) use the performer.
    Low score = machine-like. Arrays are [L, vocab]. numpy when available, pure Python otherwise (tests)."""
    ids = [int(t) for t in ids]
    if len(ids) < 2:
        raise ValueError("binoculars needs at least 2 tokens")
    try:
        import numpy as np
    except ImportError:
        return _binoculars_py(observer_logits, performer_logits, ids)
    obs = np.asarray(observer_logits, dtype=np.float64)[: len(ids)]
    perf = np.asarray(performer_logits, dtype=np.float64)[: len(ids)]
    m = perf.max(axis=-1, keepdims=True)
    lsp = perf - (m + np.log(np.exp(perf - m).sum(axis=-1, keepdims=True)))
    ppl = float(-lsp[np.arange(len(ids) - 1), ids[1:]].mean())
    mo = obs.max(axis=-1, keepdims=True)
    po = np.exp(obs - mo)
    po /= po.sum(axis=-1, keepdims=True)
    x_ppl = float((-(po * lsp).sum(axis=-1)).mean())
    return ppl / x_ppl


def binoculars_p_human(score: float, threshold: float, scale: float) -> float:
    """Logistic map around the threshold: score == threshold -> 0.5, above (human-like) -> higher."""
    z = (score - threshold) / max(1e-6, scale)
    return 1.0 / (1.0 + math.exp(-max(-60.0, min(60.0, z))))


class _LlamaModel:
    """Adapter over llama_cpp.Llama: tokenize text, return full logits for a token list."""

    def __init__(self, path: str, threads: int, n_ctx: int):
        from llama_cpp import Llama
        # mmap (the default) keeps the weights as reclaimable page cache rather than process RAM
        self.llm = Llama(model_path=path, n_ctx=n_ctx, n_batch=min(512, n_ctx), n_threads=threads, n_threads_batch=threads,
                         logits_all=True, verbose=False)

    def tokenize(self, text: str) -> list[int]:
        return list(self.llm.tokenize(text.encode("utf-8"), add_bos=True))

    def logits(self, ids: list[int]):
        self.llm.reset()
        self.llm.eval(ids)
        return self.llm.scores[: len(ids)].copy()

    def close(self):
        close = getattr(self.llm, "close", None)
        if close:
            close()
        self.llm = None


class BinocularsDetector:
    """Binoculars on CPU from two 4-bit GGUF models (observer = base, performer = instruct; same tokenizer).
    Loaded on first use, unloaded after BINOCULARS_IDLE_S. Weekly benchmark only, BINOCULARS_MAX_DAY per day."""
    name, paid = "binoculars", False

    def __init__(self, cfg: ProxyConfig, runner: CpuRunner, loader=None):
        self.cfg, self.runner = cfg, runner
        self._custom_loader = loader is not None
        self.loader = loader or (lambda path: _LlamaModel(path, runner.threads, cfg.binoculars_max_tokens + 8))
        self.version = (f"binoculars:{os.path.basename(cfg.binoculars_observer)}:{os.path.basename(cfg.binoculars_performer)}:"
                        f"{cfg.binoculars_max_tokens}:{cfg.binoculars_threshold}:{cfg.binoculars_scale}")
        self._models = None
        self.last_used = 0.0

    def available(self) -> bool:
        paths = (self.cfg.binoculars_observer, self.cfg.binoculars_performer)
        if not all(paths) or not all(os.path.isfile(p) for p in paths):
            return False
        return self._custom_loader or (_has("llama_cpp") and _has("numpy"))

    @property
    def loaded(self) -> bool:
        return self._models is not None

    def _sync(self, text: str) -> float:
        if self._models is None:
            self._models = (self.loader(self.cfg.binoculars_observer), self.loader(self.cfg.binoculars_performer))
            log.info("loaded binoculars models")
        obs, perf = self._models
        ids = obs.tokenize(text)[: self.cfg.binoculars_max_tokens]
        if perf.tokenize(text)[: len(ids)] != ids:
            raise RuntimeError("observer and performer tokenizers differ")
        score = binoculars_score(obs.logits(ids), perf.logits(ids), ids)
        return binoculars_p_human(score, self.cfg.binoculars_threshold, self.cfg.binoculars_scale)

    async def detect(self, text: str) -> float:
        try:
            return _clip(await self.runner.run(self._sync, text))
        finally:
            self.last_used = time.time()

    def _unload(self) -> None:
        models, self._models = self._models, None
        for m in models or ():
            close = getattr(m, "close", None)
            if close:
                close()
        gc.collect()
        log.info("unloaded binoculars models")

    async def maybe_unload(self, now: float | None = None) -> bool:
        if self._models is None or (now or time.time()) - self.last_used < self.cfg.binoculars_idle_s:
            return False
        async with self.runner.lock:   # never unload during a call
            if self._models is not None and (now or time.time()) - self.last_used >= self.cfg.binoculars_idle_s:
                await asyncio.get_running_loop().run_in_executor(self.runner.pool, self._unload)
                return True
        return False


# ---------------- judge ----------------
class ClaudeJudge:
    """sn47im.humanizer.AnthropicJudge (Claude Haiku 5.5, JUDGE_SYSTEM, strict JSON schema). The anthropic SDK reads
    ANTHROPIC_API_KEY itself; this class only checks that it is set."""
    name, paid = "judge", True

    def __init__(self, client=None, transport=None):
        from ..humanizer import JUDGE_SYSTEM, AnthropicJudge, OpenRouterJudge
        self._client, self._transport, self._judge = client, transport, None
        model = OpenRouterJudge.MODEL if self._via_openrouter() else AnthropicJudge.MODEL
        self.version = f"judge:{model}:{hashlib.sha256(JUDGE_SYSTEM.encode()).hexdigest()[:12]}"

    def _anthropic(self) -> bool:
        return self._client is not None or (bool(os.environ.get("ANTHROPIC_API_KEY", "").strip()) and _has("anthropic"))

    def _via_openrouter(self) -> bool:
        """Fallback: no Anthropic key, but an OpenRouter key (same Haiku 5.5 model and prompt)."""
        return not self._anthropic() and bool(os.environ.get("OPENROUTER_API_KEY", "").strip()) and _has("httpx")

    def available(self) -> bool:
        return self._anthropic() or self._via_openrouter()

    async def judge(self, src: str, out: str):
        if self._judge is None:
            from ..humanizer import AnthropicJudge, OpenRouterJudge
            self._judge = (OpenRouterJudge(self._transport) if self._via_openrouter()
                           else AnthropicJudge(self._client))
        return await self._judge.judge(src, out)


# ---------------- bundle ----------------
@dataclass
class Providers:
    detectors: dict = field(default_factory=dict)   # name -> detector (available(), detect(text), version, paid)
    embedder: object | None = None                  # available(), embed(texts), version
    judge: object | None = None                     # available(), judge(src, out) -> Verdict, version
    runner: CpuRunner | None = None

    def binoculars(self):
        return self.detectors.get("binoculars")


def default_providers(cfg: ProxyConfig, transport=None) -> Providers:
    runner = CpuRunner(cfg.torch_threads)
    dets = {d.name: d for d in (PangramDetector(transport), GptZeroDetector(transport), OriginalityDetector(transport),
                                CopyleaksDetector(transport), WinstonDetector(transport), ZeroGptDetector(transport))}
    dets["raid"] = RaidDetector(cfg, runner)
    dets["binoculars"] = BinocularsDetector(cfg, runner)
    return Providers(dets, BgeM3Embedder(cfg, runner), ClaudeJudge(), runner)
