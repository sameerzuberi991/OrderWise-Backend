"""Submit OrderWise's WhatsApp templates to Meta for review, and check their status.

The templates themselves are defined in app/whatsapp/templates.py. Needs, in .env:
WHATSAPP_TOKEN (a system-user token with whatsapp_business_management) and
WHATSAPP_BUSINESS_ACCOUNT_ID (WhatsApp Manager -> Account tools -> Phone numbers,
or the "WhatsApp Business Account ID" on the app's API Setup page).

    python -m scripts.meta_templates show      # print what would be submitted; sends nothing
    python -m scripts.meta_templates submit    # submit every template in English and Urdu
    python -m scripts.meta_templates status    # Meta's review status for each one

Review usually takes minutes to a day; a rejected template can be edited in
app/whatsapp/templates.py and submitted again under the same name once deleted
in WhatsApp Manager, or under a new name.
"""
import argparse
import json
import sys

import httpx

from app.config import get_settings
from app.whatsapp.sender import GRAPH_URL, meta_error
from app.whatsapp.templates import LANGUAGES, TEMPLATES, submission


def _endpoint() -> tuple[str, dict]:
    settings = get_settings()
    missing = [name for name, value in (("WHATSAPP_TOKEN", settings.whatsapp_token),
                                        ("WHATSAPP_BUSINESS_ACCOUNT_ID", settings.whatsapp_business_account_id))
               if not value]
    if missing:
        sys.exit(f"Set {' and '.join(missing)} in .env first.")
    url = f"{GRAPH_URL}/{settings.whatsapp_api_version}/{settings.whatsapp_business_account_id}/message_templates"
    return url, {"Authorization": f"Bearer {settings.whatsapp_token}"}


def show() -> None:
    for spec in TEMPLATES.values():
        for language in LANGUAGES:
            print(json.dumps(submission(spec, language), ensure_ascii=False, indent=2))


def submit() -> int:
    url, headers = _endpoint()
    failures = 0
    for spec in TEMPLATES.values():
        for language in LANGUAGES:
            response = httpx.post(url, headers=headers, json=submission(spec, language), timeout=30)
            data = response.json() if response.content else {}
            if response.is_success:
                print(f"{spec.name} [{language}]: submitted, id {data.get('id')}, status {data.get('status')}, "
                      f"category {data.get('category')}")
            else:
                failures += 1
                print(f"{spec.name} [{language}]: NOT submitted: {meta_error(response.status_code, data)}")
    return failures


def status() -> int:
    url, headers = _endpoint()
    response = httpx.get(url, headers=headers, timeout=30, params={
        "fields": "name,language,status,category,rejected_reason", "limit": 200})
    data = response.json() if response.content else {}
    if not response.is_success:
        print(meta_error(response.status_code, data))
        return 1
    found = {(t["name"], t["language"]): t for t in data.get("data", []) if t.get("name") in TEMPLATES}
    for spec in TEMPLATES.values():
        for language in LANGUAGES:
            t = found.get((spec.name, language))
            if t is None:
                print(f"{spec.name} [{language}]: not submitted")
            else:
                reason = t.get("rejected_reason")
                print(f"{spec.name} [{language}]: {t.get('status')} ({t.get('category')})"
                      + (f", rejected: {reason}" if reason and reason != "NONE" else ""))
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["show", "submit", "status"])
    command = parser.parse_args().command
    if command == "show":
        show()
    else:
        sys.exit(1 if (submit() if command == "submit" else status()) else 0)


if __name__ == "__main__":
    main()
