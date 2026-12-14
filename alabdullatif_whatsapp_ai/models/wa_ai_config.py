# -*- coding: utf-8 -*-
import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from . import llm_client

_logger = logging.getLogger(__name__)

DEFAULT_HANDOVER_MESSAGE = (
    "أبشر، بحوّلك الحين لزميلتي في خدمة العملاء وبترد عليك بأقرب وقت. "
    "يعطيك العافية على صبرك."
)
DEFAULT_ERROR_MESSAGE = (
    "المعذرة، صار عندي خلل بسيط. بحوّلك لزميلتي في خدمة العملاء وبترد عليك بأقرب وقت."
)


class WaAiConfig(models.Model):
    _name = "wa.ai.config"
    _description = "WhatsApp AI Assistant Configuration"
    _order = "sequence, id"

    name = fields.Char(required=True, default="WhatsApp AI Assistant")
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    enabled = fields.Boolean(
        "Auto-reply enabled", default=False,
        help="Master switch. When off, the assistant never replies.")
    wa_account_ids = fields.Many2many(
        "whatsapp.account", string="WhatsApp Accounts",
        help="Accounts this assistant answers on. Leave empty to answer on all accounts.")

    # Safety while testing
    test_mode = fields.Boolean(
        default=True,
        help="When on, the assistant only answers the numbers listed in 'Test numbers'.")
    test_numbers = fields.Text(
        help="One number per line with country code, e.g. 9665XXXXXXXX")

    # LLM connection (Google AI Studio / any OpenAI-compatible endpoint)
    base_url = fields.Char(
        required=True, default="https://generativelanguage.googleapis.com/v1beta/openai/")
    model_name = fields.Char("Model", required=True, default="gemini-3.8-flash")
    api_key = fields.Char("API key", groups="base.group_system", copy=False)
    reasoning_effort = fields.Selection(
        [("default", "Model default"), ("minimal", "Minimal"), ("low", "Low"),
         ("medium", "Medium"), ("high", "High")],
        default="low")
    temperature = fields.Float(default=0.3)
    max_tokens = fields.Integer("Max output tokens", default=600)
    timeout = fields.Integer("Timeout (seconds)", default=30)
    history_limit = fields.Integer("Messages of history", default=12)
    reply_delay = fields.Integer(
        "Reply delay (seconds)", default=3,
        help="Wait a little so several short customer messages are answered together.")

    # Behaviour
    system_prompt = fields.Text(required=True, default="")
    knowledge_base = fields.Text()
    handover_keywords = fields.Char(
        default="موظف,موظفة,بشري,شخص حقيقي,خدمة العملاء,agent,human")
    handover_message = fields.Text(default=DEFAULT_HANDOVER_MESSAGE)
    error_message = fields.Text(default=DEFAULT_ERROR_MESSAGE)
    resume_after_hours = fields.Integer(
        "Resume AI after (hours)", default=12,
        help="After a handover or a reply from an employee, the AI stays silent in that "
             "conversation for this many hours. 0 = until switched back on manually.")
    bot_partner_id = fields.Many2one(
        "res.partner", "Assistant contact", required=True,
        default=lambda self: self.env.ref(
            "alabdullatif_whatsapp_ai.partner_wa_ai_bot", raise_if_not_found=False))
    notify_user_ids = fields.Many2many(
        "res.users", string="Notify on handover",
        domain=[("share", "=", False)],
        help="These employees are added to the conversation when the AI hands it over.")

    # ------------------------------------------------------------------
    @api.model
    def _get_for_account(self, wa_account):
        configs = self.sudo().search([("enabled", "=", True)])
        for config in configs:
            if not config.wa_account_ids or wa_account in config.wa_account_ids:
                return config
        return self.browse()

    def _is_number_allowed(self, number):
        self.ensure_one()
        if not self.test_mode:
            return True
        allowed = llm_client.parse_number_list(self.test_numbers)
        return llm_client.normalize_number(number) in allowed

    def _handover_keywords(self):
        self.ensure_one()
        return llm_client.parse_keywords(self.handover_keywords)

    def _system_content(self):
        self.ensure_one()
        return llm_client.build_system_content(self.system_prompt, self.knowledge_base)

    def _ask(self, history):
        """history: list of (role, text). Returns (reply_text, seconds)."""
        self.ensure_one()
        config = self.sudo()
        messages = llm_client.build_messages(config._system_content(), history)
        payload = llm_client.build_payload(
            config.model_name, messages,
            temperature=config.temperature,
            max_tokens=config.max_tokens,
            reasoning_effort=config.reasoning_effort,
        )
        return llm_client.chat_completion(
            config.base_url, config.api_key, payload, timeout=config.timeout or 30)

    def action_test_connection(self):
        self.ensure_one()
        try:
            reply, seconds = self._ask([("user", "السلام عليكم، وين أقرب فرع لكم في الرياض؟")])
        except llm_client.LLMError as exc:
            raise UserError(_("Connection failed:\n%s", exc))
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Connection OK (%.1f s)", seconds),
                "message": reply[:500],
                "type": "success",
                "sticky": True,
            },
        }
