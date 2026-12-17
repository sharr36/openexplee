from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import AliasChoices, Field
from pathlib import Path
from typing import Optional


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    host: str = "0.0.0.0"
    port: int = 8000
    database_path: str = "data/openexplee.db"

    # LLM Settings (Defaults to Thor GPU Ollama + fallback to Claude CLI)
    default_llm_provider: str = Field(
        default="anthropic",
        description="thor_ollama | claude_cli | gemini | openai | anthropic | groq | ollama",
    )
    default_llm_model: str = "gemini-2.5-flash"
    gemini_api_key: Optional[str] = None
    openai_api_key: Optional[str] = None
    anthropic_api_key: Optional[str] = None
    groq_api_key: Optional[str] = None
    # Claude model per task size. app/engine/llm.py TASK_TIERS says which task is which size.
    anthropic_model_small: str = "claude-haiku-5-5"
    anthropic_model_mid: str = "claude-sonnet-5-5"
    anthropic_model_large: str = "claude-opus-5-5"
    # Overrides for single tasks, for example "email=large,reply=small".
    llm_task_tiers: str = ""
    # Providers tried, in order, when the chosen one fails, for example "claude_cli,thor_ollama,ollama".
    # Empty: a failed call fails at once and does not wait on a server that is not there.
    llm_fallbacks: str = ""
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = ""
    agent_reach_bin: str = ""  # path of the agent-reach command; empty turns it off  # the "ollama" fallback runs only when a model is named
    thor_ollama_url: str = "http://100.114.48.60:11434"
    # Scored 40/43 against Claude Opus on logged people-extraction calls (2026-11-26); llama3.2:3b scored 32/43.
    thor_ollama_model: str = "qwen3.8:27b-q4_K_M"
    thor_cdp_url: str = "http://100.114.48.60:9222"

    # Obscura Rust Headless Browser Settings (Anti-bot stealth & lightweight CDP)
    obscura_bin_path: str = "bin/obscura"
    obscura_enabled: bool = True
    obscura_stealth: bool = True
    obscura_cdp_url: str = "http://127.0.0.1:9222"

    # Booking Link (Self-Hosted Cal.com on VPS)
    booking_url: str = ""
    # Event type 1 on that instance. Booking by the app works only for booking_url.
    booking_event_type_id: int = 1
    booking_length_minutes: int = 15
    booking_timezone: str = "America/New_York"

    # Search & Enrichment
    serper_api_key: Optional[str] = None

    # Sending & Deliverability Safeguards
    protected_primary_domains: str = ""
    max_daily_sends_per_inbox: int = 35
    min_delay_seconds: int = 120
    max_delay_seconds: int = 300
    # First emails stop when more than this share of the last 14 days of sends bounced.
    max_bounce_rate: float = 0.05
    # Sends before this date do not count toward the hold. The sends of Nov 18-27 used a mailbox
    # check that only looked for a mail server, and 50 of 92 bounced. That check was replaced.
    # ponytail: one fixed date. Upgrade: per-inbox rates.
    bounce_count_from: str = "2026-11-28"
    # Sellbird finds prospects; this app sends. The do-not-email lists sync on every tick.
    # Prospects are imported only when a campaign id is set here.
    sellbird_db_path: str = "~/IdeaProjects/harvey/data/sellbird.db"
    sellbird_campaign_id: int = 0
    # Compliance footer, added under every cold email and follow-up (CAN-SPAM)
    opt_out_line: str = 'Not interested? Reply "no thanks" and I won\'t email again.'
    postal_address: str = ""

    # Reply handling: read replies over IMAP from the mailbox that Reply-To points at
    # The reply mailbox has one login for SMTP and IMAP on one host (mail.privateemail.com),
    # so the SMTP_* names in .sops.env also fill these fields. An IMAP_* name has priority.
    imap_host: str = Field(default="", validation_alias=AliasChoices("imap_host", "smtp_host"))
    imap_port: int = 993
    imap_user: str = Field(default="", validation_alias=AliasChoices("imap_user", "smtp_user"))
    imap_password: str = Field(default="", validation_alias=AliasChoices("imap_password", "smtp_pass"))
    # Off: a reply is classified and waits in the mailbox for a person to answer.
    auto_reply_enabled: bool = False
    max_auto_replies_per_lead: int = 2
    inbound_webhook_token: str = ""

    # Name that signs replies and emails when a campaign has no sender name of its own.
    sender_name: str = ""
    default_workspace: str = "Default"

    # Sign-in. The first account is made on start from these two, when no account exists yet.
    admin_email: str = ""
    admin_password: str = ""
    session_days: int = 14
    # /api/cli runs shell commands and installs tools on the server. Off unless turned on here.
    cli_hub_enabled: bool = False

    warmup_enabled: bool = True
    warmup_daily_target: int = 15


settings = Settings()

