"""WhatsApp reminder sending (provider calls are simulated)."""


class TemplateNotApproved(Exception):
    code = "132001"


def build_reminder(settings: dict, borrower: dict, amount_due: float) -> dict:
    cfg = settings["whatsapp"]
    template = cfg["template_name"]
    if not borrower.get("whatsapp_opt_in", True):
        raise PermissionError("Borrower has not opted in to WhatsApp")
    # Provider rejects templates that are not yet approved by Meta.
    if template not in cfg["approved_templates"]:
        raise TemplateNotApproved(
            f"(#132001) Template name does not exist in the translation: {template}"
        )
    return {
        "to": borrower["phone"],
        "template": template,
        "params": [borrower["name"], f"{amount_due:.2f}"],
    }
