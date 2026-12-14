"""Engine registry. One id = one exact model + provider + search setting, because answers
differ by model version, provider and whether web search is on. Validators send the id;
miners must answer with that exact engine and report the model id that actually answered."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Engine:
    id: str
    label: str
    openrouter_model: str      # reference route (official API via OpenRouter)
    web_search: bool = True
    provider: str | None = None
    # How the reference route searches, mirroring Optia's live scans (optic/lib/scan/openrouter.ts, Dec 4 2026):
    # "native" = the provider's own search (OpenAI, Anthropic), "default" = OpenRouter's search tool,
    # "plugin" = OpenRouter's web plugin before the answer (Gemini skips the tool), "none" = the model searches itself.
    search: str = "default"
    reasoning: str | None = None
    # model ids the validator accepts in a miner's reply (prefix match). Lets a provider
    # report e.g. "deepseek/deepseek-v4.1-flash-1017" for the "deepseek-v4.1-flash" route.
    accept_prefixes: tuple[str, ...] = ()

    def accepts(self, model_id: str) -> bool:
        m = (model_id or "").lower()
        prefixes = self.accept_prefixes or (self.openrouter_model.lower(),)
        return any(m.startswith(p.lower()) for p in prefixes)


# Slugs checked live on openrouter.ai/api/v1/models on Nov 14 2026; the same models Optia scans with
# (gemini added Dec 6 2026 to match Optia's Dec 4 Gemini engine).
ENGINES: dict[str, Engine] = {
    e.id: e
    for e in [
        Engine("chatgpt", "ChatGPT", "openai/gpt-5.6-luna", provider="openai", search="native", reasoning="low",
               accept_prefixes=("openai/gpt-5.6-luna", "gpt-5.6-luna")),
        Engine("claude", "Claude", "anthropic/claude-haiku-5.5", provider="anthropic", search="native",
               accept_prefixes=("anthropic/claude-haiku-5.5", "claude-haiku-5")),
        Engine("perplexity", "Perplexity", "perplexity/sonar", web_search=False, search="none",
               accept_prefixes=("perplexity/sonar", "sonar")),  # sonar searches natively
        Engine("gemini", "Gemini", "google/gemini-3.8-flash", search="plugin", reasoning="low",
               accept_prefixes=("google/gemini-3.8-flash", "gemini-3.8-flash")),
        Engine("deepseek", "DeepSeek", "deepseek/deepseek-v4.1-flash", accept_prefixes=("deepseek/deepseek-v4.1-flash", "deepseek-v4.1-flash")),
        Engine("glm", "GLM", "z-ai/glm-5.3-flash", accept_prefixes=("z-ai/glm-5.3-flash", "glm-5.3-flash")),
        Engine("kimi", "Kimi", "moonshotai/kimi-k3.1-pro", accept_prefixes=("moonshotai/kimi-k3.1", "kimi-k3.1")),
    ]
}


def get(engine_id: str) -> Engine:
    if engine_id not in ENGINES:
        raise KeyError(f"unknown engine {engine_id!r}")
    return ENGINES[engine_id]
