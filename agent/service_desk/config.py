"""Runtime settings, read once from the environment."""
import os
from dataclasses import asdict, dataclass, field
from datetime import date


@dataclass(frozen=True)
class Settings:
    mock_tools_url: str = "http://localhost:8081"
    llm_provider: str = "groq"
    llm_model: str = "openai/gpt-oss-120b"
    llm_api_key: str = field(default="", repr=False)
    thread_budget_s: float = 100.0  # the eval runner times out a thread at 120 s
    ticket_reserve_s: float = 25.0  # always left for create_ticket after lookups and the LLM call
    booking_start: date = date(2027, 1, 12)  # first and last bookable day (README: slot range)
    booking_end: date = date(2027, 2, 6)
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        d = cls()

        def get(name, default):
            return env.get(name) or default  # unset and empty both mean "use the default"

        return cls(
            mock_tools_url=get("MOCK_TOOLS_URL", d.mock_tools_url),
            llm_provider=get("LLM_PROVIDER", d.llm_provider),
            llm_model=get("LLM_MODEL", d.llm_model),
            llm_api_key=env.get("LLM_API_KEY", ""),
            thread_budget_s=float(get("THREAD_BUDGET_S", d.thread_budget_s)),
            ticket_reserve_s=float(get("TICKET_RESERVE_S", d.ticket_reserve_s)),
            booking_start=date.fromisoformat(get("BOOKING_START", d.booking_start.isoformat())),
            booking_end=date.fromisoformat(get("BOOKING_END", d.booking_end.isoformat())),
            log_level=get("LOG_LEVEL", d.log_level),
        )

    def public(self):
        """Everything except the API key: safe to log, expose on /health and store with eval runs."""
        out = {k: v.isoformat() if isinstance(v, date) else v for k, v in asdict(self).items()}
        del out["llm_api_key"]
        out["llm_api_key_set"] = bool(self.llm_api_key)
        return out
