"""Runtime settings, read once from the environment."""
import os
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path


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
    # POST /suggest_reply shares the provider key with /process, so it has its own hard caps
    suggest_rpm: int = 6  # drafting requests per rolling minute (429 beyond)
    suggest_daily_tokens: int = 20000  # LLM tokens per rolling 24 h (10% of Groq's free 200K/day), then templates
    suggest_min_window_tokens: int = 3000  # skip the LLM when the provider's minute window is lower than this
    suggest_max_tokens: int = 400  # completion cap per draft (gpt-oss reasoning tokens count here)
    # Advisor cockpit. On Render the disk is ephemeral: the SQLite file is lost on every redeploy/restart.
    cockpit_db_path: str = str(Path(tempfile.gettempdir()) / "service-desk-cockpit.sqlite3")
    cockpit_seed_demo: bool = True  # load the saved dev examples at startup (no model calls)
    cockpit_access_token: str = field(default="", repr=False)  # unset = live runs and model drafts are off
    cockpit_live_runs_per_day: int = 20  # cap on token-spending live runs, even with access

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
            suggest_rpm=int(get("SUGGEST_RPM", d.suggest_rpm)),
            suggest_daily_tokens=int(get("SUGGEST_DAILY_TOKENS", d.suggest_daily_tokens)),
            suggest_min_window_tokens=int(get("SUGGEST_MIN_WINDOW_TOKENS", d.suggest_min_window_tokens)),
            suggest_max_tokens=int(get("SUGGEST_MAX_TOKENS", d.suggest_max_tokens)),
            cockpit_db_path=get("COCKPIT_DB_PATH", d.cockpit_db_path),
            cockpit_seed_demo=get("COCKPIT_SEED_DEMO", "1").strip().lower() not in ("0", "false", "no"),
            cockpit_access_token=env.get("COCKPIT_ACCESS_TOKEN", ""),
            cockpit_live_runs_per_day=int(get("COCKPIT_LIVE_RUNS_PER_DAY", d.cockpit_live_runs_per_day)),
        )

    def public(self):
        """Everything except the API key: safe to log, expose on /health and store with eval runs."""
        out = {k: v.isoformat() if isinstance(v, date) else v for k, v in asdict(self).items()}
        del out["llm_api_key"], out["cockpit_access_token"]
        out["llm_api_key_set"] = bool(self.llm_api_key)
        out["cockpit_access_token_set"] = bool(self.cockpit_access_token)
        return out
