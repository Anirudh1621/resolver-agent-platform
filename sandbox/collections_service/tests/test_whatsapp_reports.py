import copy

import pytest

from collections_app.reports import export_collections_csv
from collections_app.whatsapp import TemplateNotApproved, build_reminder


def test_reminder_uses_configured_template(settings):
    s = copy.deepcopy(settings)
    s["whatsapp"]["template_name"] = "payment_reminder_v2"
    msg = build_reminder(s, {"name": "Asha", "phone": "+91-900"}, 1200)
    assert msg["template"] == "payment_reminder_v2"
    assert msg["params"] == ["Asha", "1200.00"]


def test_unapproved_template_rejected(settings):
    s = copy.deepcopy(settings)
    s["whatsapp"]["template_name"] = "brand_new_template"
    with pytest.raises(TemplateNotApproved):
        build_reminder(s, {"name": "Asha", "phone": "+91-900"}, 1200)


def test_opt_out_respected(settings):
    s = copy.deepcopy(settings)
    s["whatsapp"]["template_name"] = "payment_reminder_v2"
    with pytest.raises(PermissionError):
        build_reminder(s, {"name": "Asha", "phone": "+91-900", "whatsapp_opt_in": 0}, 100)


def test_export_role_gated(conn, settings):
    with pytest.raises(PermissionError):
        export_collections_csv(conn, settings, "2026-12-01", "2026-12-02", "ops_executive")
    out = export_collections_csv(conn, settings, "2026-12-01", "2026-12-02", "manager")
    assert out.startswith("payment_id,")
