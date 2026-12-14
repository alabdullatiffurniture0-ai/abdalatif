# -*- coding: utf-8 -*-
from odoo import fields, models


class WaAiLog(models.Model):
    _name = "wa.ai.log"
    _description = "WhatsApp AI Assistant Log"
    _order = "id desc"
    _rec_name = "phone"

    channel_id = fields.Many2one("discuss.channel", ondelete="set null", index=True)
    config_id = fields.Many2one("wa.ai.config", ondelete="set null")
    phone = fields.Char()
    inbound_text = fields.Text("Customer message")
    reply_text = fields.Text("Assistant reply")
    status = fields.Selection(
        [("replied", "Replied"), ("handover", "Handed over"),
         ("error", "Error"), ("skipped", "Skipped")],
        required=True, index=True)
    error = fields.Text()
    duration = fields.Float("LLM time (s)", digits=(6, 2))
    model_name = fields.Char("Model")
