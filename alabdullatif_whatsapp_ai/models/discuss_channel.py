# -*- coding: utf-8 -*-
import logging
from datetime import timedelta

from odoo import api, fields, models
from odoo.tools import html2plaintext, plaintext2html

from . import llm_client

_logger = logging.getLogger(__name__)

CRON_XMLID = "alabdullatif_whatsapp_ai.ir_cron_wa_ai_reply"
ATTACHMENT_PLACEHOLDER = "[أرسل العميل مرفق (صورة أو صوت أو ملف) بدون نص]"


class DiscussChannel(models.Model):
    _inherit = "discuss.channel"

    wa_ai_paused = fields.Boolean("AI paused", copy=False)
    wa_ai_paused_until = fields.Datetime("AI paused until", copy=False)
    wa_ai_pending = fields.Boolean("AI reply pending", copy=False, index=True)

    # ------------------------------------------------------------------
    # Hook: every message posted in a WhatsApp conversation
    # ------------------------------------------------------------------
    def message_post(self, *, message_type="notification", **kwargs):
        message = super().message_post(message_type=message_type, **kwargs)
        if (
            self.env.context.get("wa_ai_reply")
            or message_type != "whatsapp_message"
            or len(self) != 1
            or self.channel_type != "whatsapp"
        ):
            return message
        try:
            with self.env.cr.savepoint():
                self._wa_ai_after_message(message)
        except Exception:  # never break the WhatsApp webhook or the operator's reply
            _logger.exception("WhatsApp AI: could not process message %s", message.id)
        return message

    def _wa_ai_after_message(self, message):
        self.ensure_one()
        channel = self.sudo()
        author = message.author_id
        config = self.env["wa.ai.config"]._get_for_account(channel.wa_account_id)

        if author and author == channel.whatsapp_partner_id:
            # Inbound customer message -> queue an AI reply
            if (
                not config
                or channel._wa_ai_is_paused()
                or not config._is_number_allowed(channel.whatsapp_number)
            ):
                return
            channel.wa_ai_pending = True
            cron = self.env.ref(CRON_XMLID, raise_if_not_found=False)
            if cron:
                delay = max(config.reply_delay or 0, 0)
                cron.sudo()._trigger(at=fields.Datetime.now() + timedelta(seconds=delay))
        elif author and author.user_ids.filtered(lambda u: not u.share):
            # An employee answered from Odoo -> the human takes over
            hours = config.resume_after_hours if config else 12
            channel._wa_ai_pause(hours)

    # ------------------------------------------------------------------
    # Pause / resume
    # ------------------------------------------------------------------
    def _wa_ai_is_paused(self):
        self.ensure_one()
        if not self.wa_ai_paused:
            return False
        if self.wa_ai_paused_until and self.wa_ai_paused_until <= fields.Datetime.now():
            self.sudo().write({"wa_ai_paused": False, "wa_ai_paused_until": False})
            return False
        return True

    def _wa_ai_pause(self, hours):
        until = fields.Datetime.now() + timedelta(hours=hours) if hours else False
        self.sudo().write({
            "wa_ai_paused": True,
            "wa_ai_paused_until": until,
            "wa_ai_pending": False,
        })

    def action_wa_ai_resume(self):
        self.sudo().write({"wa_ai_paused": False, "wa_ai_paused_until": False})

    def action_wa_ai_pause(self):
        self.sudo().write({"wa_ai_paused": True, "wa_ai_paused_until": False,
                           "wa_ai_pending": False})

    # ------------------------------------------------------------------
    # Cron: generate the pending replies outside the webhook request
    # ------------------------------------------------------------------
    @api.model
    def _cron_wa_ai_process(self, limit=20):
        channels = self.sudo().search([("wa_ai_pending", "=", True)], limit=limit,
                                      order="write_date asc")
        for channel in channels:
            channel.wa_ai_pending = False
            try:
                with self.env.cr.savepoint():
                    channel._wa_ai_reply()
            except Exception:
                _logger.exception("WhatsApp AI: reply failed for channel %s", channel.id)
            if not self.env.registry.in_test_mode():
                self.env.cr.commit()
        if len(channels) == limit:
            cron = self.env.ref(CRON_XMLID, raise_if_not_found=False)
            if cron:
                cron.sudo()._trigger()

    def _wa_ai_history(self, limit):
        """Return (history, last_inbound_text).

        history: [(role, text)] oldest first.
        last_inbound_text: the customer's latest message(s) if the conversation
        currently waits for an answer, else None.
        """
        self.ensure_one()
        messages = self.env["mail.message"].sudo().search(
            [("model", "=", "discuss.channel"), ("res_id", "=", self.id),
             ("message_type", "=", "whatsapp_message")],
            order="id desc", limit=max(limit or 12, 1))
        history = []
        for msg in reversed(messages):
            text = html2plaintext(msg.body or "").strip()
            if not text and msg.attachment_ids:
                text = ATTACHMENT_PLACEHOLDER
            role = "user" if msg.author_id == self.whatsapp_partner_id else "assistant"
            history.append((role, text))

        trailing = []
        for role, text in reversed(history):
            if role != "user":
                break
            trailing.append(text)
        last_inbound = "\n".join(reversed([t for t in trailing if t])) if trailing else None
        return history, last_inbound

    def _wa_ai_reply(self):
        self.ensure_one()
        config = self.env["wa.ai.config"]._get_for_account(self.wa_account_id)
        if not config or self._wa_ai_is_paused():
            return
        if not config._is_number_allowed(self.whatsapp_number):
            return
        history, last_inbound = self._wa_ai_history(config.history_limit)
        if not last_inbound:
            return  # already answered (by an employee or a previous run)

        log_vals = {
            "channel_id": self.id,
            "config_id": config.id,
            "phone": self.whatsapp_number,
            "inbound_text": last_inbound,
            "model_name": config.model_name,
        }
        Log = self.env["wa.ai.log"].sudo()

        valid_until = self._fields.get("whatsapp_channel_valid_until") and \
            self.whatsapp_channel_valid_until
        if valid_until and valid_until < fields.Datetime.now():
            Log.create(dict(log_vals, status="skipped",
                            error="24h customer-service window is closed"))
            return

        if llm_client.contains_keyword(last_inbound, config._handover_keywords()):
            self._wa_ai_handover(config, config.handover_message, "keyword")
            Log.create(dict(log_vals, status="handover", reply_text=config.handover_message))
            return

        try:
            reply, seconds = config._ask(history)
        except llm_client.LLMError as exc:
            _logger.warning("WhatsApp AI: LLM error on channel %s: %s", self.id, exc)
            self._wa_ai_handover(config, config.error_message, "error")
            Log.create(dict(log_vals, status="error", error=str(exc),
                            reply_text=config.error_message))
            return

        reply, handover = llm_client.split_handover(reply)
        if reply:
            self._wa_ai_send(config, reply)
        if handover:
            self._wa_ai_handover(config, None, "assistant")
        Log.create(dict(log_vals, status="handover" if handover else "replied",
                        reply_text=reply, duration=seconds))

    def _wa_ai_send(self, config, text):
        """Post the reply in the conversation; the whatsapp module sends it."""
        self.ensure_one()
        body = plaintext2html(text)
        message = self.with_context(wa_ai_reply=True).sudo().message_post(
            body=body,
            message_type="whatsapp_message",
            subtype_xmlid="mail.mt_comment",
            author_id=config.bot_partner_id.id,
        )
        if "wa_message_ids" in message._fields and not message.wa_message_ids:
            # Safety net, in case the whatsapp module did not create the outbound message
            try:
                wa_message = self.env["whatsapp.message"].sudo().create({
                    "mail_message_id": message.id,
                    "message_type": "outbound",
                    "mobile_number": "+%s" % llm_client.normalize_number(self.whatsapp_number),
                    "wa_account_id": self.wa_account_id.id,
                })
                wa_message._send()
            except Exception:
                _logger.exception("WhatsApp AI: fallback send failed on channel %s", self.id)
        return message

    def _wa_ai_handover(self, config, message_text, reason):
        self.ensure_one()
        if message_text:
            self._wa_ai_send(config, message_text)
        self._wa_ai_pause(config.resume_after_hours)
        reasons = {
            "keyword": "العميل طلب موظف",
            "assistant": "المساعدة الذكية حوّلت المحادثة",
            "error": "خطأ في الاتصال بالذكاء الاصطناعي",
        }
        self.with_context(wa_ai_reply=True).sudo().message_post(
            body=plaintext2html("🔔 تحويل لخدمة العملاء: %s" % reasons.get(reason, reason)),
            message_type="notification",
            author_id=config.bot_partner_id.id,
        )
        if config.notify_user_ids:
            try:
                self.sudo().add_members(partner_ids=config.notify_user_ids.partner_id.ids)
            except Exception:
                _logger.exception("WhatsApp AI: could not add handover members on %s", self.id)
