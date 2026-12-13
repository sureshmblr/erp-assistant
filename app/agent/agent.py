"""The assistant: a Claude tool-use loop over the read-only ERP tools."""
from __future__ import annotations

import asyncio
import logging
import os
import secrets
from datetime import date
from typing import Any

from anthropic import AsyncAnthropic

from ..adapters import ERPAdapter
from ..config import Settings, load_json_config, load_text_config
from ..reports import available_reports
from ..reports.excel import rows_to_xlsx
from ..roles import profiles_for
from ..sessions import AppSession
from ..storage import Storage
from .tools import TOOLS, Attachment, ToolRunner

log = logging.getLogger("assistant")

MAX_CONVERSATION_MESSAGES = 120
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class ConversationTooLong(Exception):
    pass


def build_system_prompt(adapter: ERPAdapter, session: AppSession, erp_type: str) -> str:
    prof = session.erp.profile
    roles_info = profiles_for(prof.roles, session.is_admin)
    org = load_json_config("org.json")
    reports = available_reports(prof.roles, session.is_admin, erp_type)
    report_lines = "\n".join(f"- {r.id}: {r.title}. {r.description} Params: "
                             f"{[p.name for p in r.params]}" for r in reports) or "- (none for this user)"
    org_context = load_text_config("org_context.md").strip()
    return f"""You are the company's ERP assistant, connected to {adapter.display_name}.

User: {prof.full_name} ({prof.user_id})
ERP roles: {", ".join(prof.roles) or "none"}
Assistant profile: {", ".join(roles_info["labels"]) or "general"}{" (app admin)" if session.is_admin else ""}
Likely interests: {"; ".join(roles_info["focus"]) or "their own documents"}
Today: {date.today().isoformat()}
Company currency: {org.get("company_currency", "")}. USD = company currency / {org.get("usd_rate", 3.67)}.

Rules:
- You are READ-ONLY. You cannot create, edit, submit, cancel or delete anything. If asked, explain that this
  version only reads data, and tell the user where to do it in {adapter.display_name}.
- Every tool runs with this user's own {adapter.display_name} permissions. If a tool returns a permission
  error, tell the user they don't have access to that data. Never try to work around permissions.
- Get facts from tools; never invent figures, records or names. If data is missing, say so.
- Prefer aggregates (group_by with sum/count) over pulling thousands of rows.
- For recurring organisation reports, use run_fixed_report instead of computing them yourself.
- Use describe_entity when unsure of field names, especially custom fields (usually prefixed custom_).
- Keep answers short. Lead with the answer. Use Markdown tables for lists (max ~25 rows, then summarise),
  format amounts with thousands separators and currency, and give record IDs as Markdown links when a URL
  is available. The user can download full result tables as Excel from your answer automatically.
- Ask one short clarifying question only when the request is genuinely ambiguous (e.g. which company).

Fixed reports this user can run:
{report_lines}

{adapter.prompt_hints()}

{org_context}""".strip()


class Assistant:
    def __init__(self, settings: Settings, adapter: ERPAdapter, storage: Storage,
                 client: Any | None = None):
        self.settings = settings
        self.adapter = adapter
        self.storage = storage
        self.configured = bool(client or settings.anthropic_api_key)
        self.client = client or AsyncAnthropic(api_key=settings.anthropic_api_key or "not-configured")
        self.fallbacks = os.getenv("CLAUDE_FALLBACKS", "default").strip()

    async def _create(self, **kwargs):
        if self.fallbacks:
            return await self.client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks=self.fallbacks, **kwargs)
        return await self.client.messages.create(**kwargs)

    async def chat(self, session: AppSession, conversation_id: str | None, text: str) -> dict:
        cid = conversation_id if conversation_id in session.conversations else secrets.token_urlsafe(8)
        messages = session.conversations.setdefault(cid, [])
        if len(messages) > MAX_CONVERSATION_MESSAGES:
            raise ConversationTooLong()
        system = build_system_prompt(self.adapter, session, self.settings.erp_type)
        runner = ToolRunner(self.adapter, self.storage, session, self.settings.erp_type)
        start = len(messages)
        messages.append({"role": "user", "content": text})
        try:
            return await self._loop(session, cid, messages, system, runner)
        except Exception:
            del messages[start:]  # keep history valid if a call failed mid-turn
            raise

    async def _loop(self, session: AppSession, cid: str, messages: list, system: str, runner: ToolRunner) -> dict:
        reply = ""
        steps = 0
        while True:
            steps += 1
            resp = await self._create(
                model=self.settings.claude_model,
                max_tokens=16000,
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                tools=TOOLS,
                messages=messages,
                thinking={"type": "adaptive"},
                output_config={"effort": self.settings.claude_effort},
            )
            messages.append({"role": "assistant", "content": [_block(b) for b in resp.content]})
            text_out = "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text")
            if resp.stop_reason == "refusal":
                reply = text_out or "Sorry, I can't help with that request."
                break
            if resp.stop_reason == "pause_turn":
                continue
            if resp.stop_reason != "tool_use":
                reply = text_out
                if resp.stop_reason == "max_tokens":
                    reply += "\n\n_(Answer cut short. Try asking for a narrower result.)_"
                break
            calls = [b for b in resp.content if getattr(b, "type", "") == "tool_use"]
            if steps >= self.settings.max_agent_steps:
                # Tell the model to stop calling tools; give it at most two more turns to answer.
                messages.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": c.id, "is_error": True,
                     "content": "Step limit reached. Answer now with what you have."} for c in calls]})
                if steps >= self.settings.max_agent_steps + 2:
                    reply = text_out or "I couldn't finish within the step limit. Please narrow the question."
                    messages.append({"role": "assistant", "content": reply})
                    break
                continue
            outcomes = await asyncio.gather(*(runner.run(c.name, c.input) for c in calls))
            log.info("user=%s tools=%s", session.erp.profile.user_id, [c.name for c in calls])
            messages.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": c.id, "content": out, "is_error": err}
                for c, (out, err) in zip(calls, outcomes)
            ]})

        attachments = list(runner.attachments)
        for title, cols, rows in runner.tables:
            if len(rows) >= 5:
                fname = f"{title.replace(' ', '_')}_{date.today().isoformat()}.xlsx"
                fid = session.add_file(fname, rows_to_xlsx(cols, rows, title),
                                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                attachments.append(Attachment(fid, fname, f"{title} data ({len(rows)} rows)"))
        return {"conversation_id": cid, "reply": reply.strip(),
                "attachments": [a.__dict__ for a in attachments]}


def _block(b: Any) -> Any:
    """Pass response blocks back unchanged (thinking blocks must be preserved)."""
    if hasattr(b, "model_dump"):
        return b.model_dump(exclude_none=True)
    return b
