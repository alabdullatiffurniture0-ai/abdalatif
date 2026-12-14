# -*- coding: utf-8 -*-
{
    "name": "WhatsApp AI Assistant (Gemini)",
    "summary": "Auto-reply to inbound WhatsApp messages with Google Gemini, "
               "with human takeover, handover keywords and a test-number whitelist.",
    "version": "17.0.1.0.0",
    "category": "Marketing/WhatsApp",
    "author": "ALABDULLATIF FURNITURE - IT",
    "license": "Other proprietary",
    "depends": ["whatsapp"],
    "external_dependencies": {"python": ["requests"]},
    "data": [
        "security/ir.model.access.csv",
        "data/res_partner_data.xml",
        "data/ir_cron_data.xml",
        "data/wa_ai_config_data.xml",
        "views/wa_ai_config_views.xml",
        "views/wa_ai_log_views.xml",
        "views/discuss_channel_views.xml",
        "views/menus.xml",
    ],
    "installable": True,
    "application": False,
}
