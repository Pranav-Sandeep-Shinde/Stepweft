"""Minimal synchronous workflow execution engine for the MVP.

Supports node types:
- manual_trigger: entry point, outputs the trigger payload.
- http_request: performs an HTTP request from node config.
- condition: evaluates a simple comparison and routes via true/false handles.
- email_send: sends an email through Django's configured email backend.

This is intentionally small and synchronous so the product works without a
broker/worker. The service layer records durable execution rows around it.
"""

from __future__ import annotations

import html as html_lib
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import EmailMultiAlternatives
from django.core.validators import validate_email

MAX_HTTP_BODY_CHARS = 10000
MAX_EMAIL_BODY_CHARS = 20000
DEFAULT_TIMEOUT = 10
_TEMPLATE_RE = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")


class NodeExecutionError(Exception):
    pass


def _get_path(data: Any, path: str):
    current = data
    for part in str(path).split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, (list, tuple)) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return None
    return current


def render_template(value: Any, context: dict) -> Any:
    """Render ``{{path}}`` placeholders against the execution context.

    A string that is exactly one placeholder keeps the resolved value's type.
    Embedded placeholders are interpolated as text.
    """
    if isinstance(value, str):
        stripped = value.strip()
        whole = _TEMPLATE_RE.fullmatch(stripped)
        if whole:
            resolved = _get_path(context, whole.group(1))
            if resolved is value or (isinstance(resolved, str) and resolved == value):
                return value
            return render_template(resolved, context)

        def replace(match: re.Match[str]) -> str:
            resolved = _get_path(context, match.group(1))
            if resolved is None:
                return ""
            if isinstance(resolved, (dict, list)):
                return json.dumps(resolved, separators=(",", ":"))
            return str(resolved)

        return _TEMPLATE_RE.sub(replace, value)
    if isinstance(value, dict):
        return {key: render_template(item, context) for key, item in value.items()}
    if isinstance(value, list):
        return [render_template(item, context) for item in value]
    return value


def resolve_value(spec: Any, context: dict):
    """Resolve a value spec.

    Supported forms:
    - {"from": "input.foo"} / {"path": "input.foo"}
    - {"literal": "Hello {{input.name}}"}
    - plain scalar/list/dict, with ``{{path}}`` placeholders rendered inline
    """
    if isinstance(spec, dict):
        if "literal" in spec:
            return render_template(spec["literal"], context)
        if "from" in spec:
            return render_template(_get_path(context, str(spec["from"])), context)
        if "path" in spec:
            return render_template(_get_path(context, str(spec["path"])), context)
    return render_template(spec, context)


def eval_condition(config: dict, context: dict) -> bool:
    # Preferred explicit shape
    if "left" in config or "right" in config:
        left = resolve_value(config.get("left"), context)
        right = resolve_value(config.get("right"), context)
        op = str(config.get("operator", "==")).lower()
    else:
        # Convenience shape: {field, operator, value}. A field may itself be a
        # template, e.g. "{{input.value}}" or "last.body.completed".
        field = str(config.get("field", "")).strip()
        left = render_template(field, context) if "{{" in field else (
            _get_path(context, field) if field else context.get("input")
        )
        op = str(config.get("operator", "==")).lower()
        right = resolve_value(config.get("value"), context)

    try:
        if op in ("==", "eq", "equals"):
            return left == right
        if op in ("!=", "ne", "not_equals"):
            return left != right
        if op in (">", "gt"):
            return left > right
        if op in (">=", "gte"):
            return left >= right
        if op in ("<", "lt"):
            return left < right
        if op in ("<=", "lte"):
            return left <= right
        if op == "contains":
            return right in left if left is not None else False
        if op == "not_contains":
            return right not in left if left is not None else True
        if op == "exists":
            return left is not None
        if op == "truthy":
            return bool(left)
    except TypeError as exc:
        raise NodeExecutionError(f"Condition comparison failed: {exc}") from exc
    raise NodeExecutionError(f"Unsupported condition operator: {op}")


def _addresses(value: Any, context: dict) -> list[str]:
    resolved = resolve_value(value, context)
    if resolved is None:
        return []
    if isinstance(resolved, str):
        raw_items: list[Any] = re.split(r"[,;\n]+", resolved)
    elif isinstance(resolved, (list, tuple, set)):
        raw_items = list(resolved)
    else:
        raw_items = [resolved]

    addresses: list[str] = []
    for item in raw_items:
        if isinstance(item, (list, tuple, set)):
            addresses.extend(_addresses(item, context))
            continue
        address = str(item).strip()
        if not address:
            continue
        try:
            validate_email(address)
        except ValidationError as exc:
            raise NodeExecutionError(f"Invalid email address: {address}") from exc
        if address not in addresses:
            addresses.append(address)
    return addresses


def run_http_request(config: dict, context: dict) -> dict:
    method = str(config.get("method", "GET")).upper()
    url = resolve_value(config.get("url"), context)
    if not url or not isinstance(url, str):
        raise NodeExecutionError("HTTP node requires a string url.")

    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise NodeExecutionError("Only http/https URLs are allowed.")

    headers = resolve_value(config.get("headers", {}), context) or {}
    if not isinstance(headers, dict):
        raise NodeExecutionError("HTTP headers must be an object.")
    headers = {str(k): str(v) for k, v in headers.items()}

    body = resolve_value(config.get("body"), context)
    data = None
    if body is not None and method not in ("GET", "HEAD"):
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")
        elif isinstance(body, str):
            data = body.encode("utf-8")
        else:
            data = json.dumps(body).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")

    timeout = config.get("timeout", DEFAULT_TIMEOUT)
    try:
        timeout = float(timeout)
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT
    timeout = max(1.0, min(timeout, 30.0))

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(MAX_HTTP_BODY_CHARS + 1)
            truncated = len(raw) > MAX_HTTP_BODY_CHARS
            raw = raw[:MAX_HTTP_BODY_CHARS]
            text = raw.decode("utf-8", errors="replace")
            content_type = resp.headers.get("Content-Type", "")
            parsed_body: Any = text
            if "application/json" in content_type:
                try:
                    parsed_body = json.loads(text)
                except Exception:
                    parsed_body = text
            return {
                "ok": 200 <= resp.status < 400,
                "status": resp.status,
                "headers": dict(resp.headers.items()),
                "body": parsed_body,
                "truncated": truncated,
            }
    except urllib.error.HTTPError as exc:
        raw = exc.read(MAX_HTTP_BODY_CHARS + 1)
        truncated = len(raw) > MAX_HTTP_BODY_CHARS
        raw = raw[:MAX_HTTP_BODY_CHARS]
        text = raw.decode("utf-8", errors="replace")
        body_out: Any = text
        try:
            body_out = json.loads(text)
        except Exception:
            pass
        return {
            "ok": False,
            "status": exc.code,
            "headers": dict(exc.headers.items()) if exc.headers else {},
            "body": body_out,
            "truncated": truncated,
            "error": str(exc),
        }
    except Exception as exc:
        raise NodeExecutionError(str(exc)) from exc


def run_email_send(config: dict, context: dict) -> dict:
    """Send an email using Django's configured backend and return a safe summary."""
    recipients = _addresses(config.get("to"), context)
    if not recipients:
        raise NodeExecutionError("Email node requires at least one recipient in 'to'.")

    subject_value = resolve_value(config.get("subject", "(no subject)"), context)
    subject = "" if subject_value is None else str(subject_value).strip()
    if not subject:
        raise NodeExecutionError("Email node requires a subject.")

    body_value = resolve_value(config.get("body", ""), context)
    if body_value is None:
        body = ""
    elif isinstance(body_value, (dict, list)):
        body = json.dumps(body_value, indent=2)
    else:
        body = str(body_value)
    if not body.strip():
        raise NodeExecutionError("Email node requires a message body.")
    if len(body) > MAX_EMAIL_BODY_CHARS:
        raise NodeExecutionError(
            f"Email body is too large ({len(body)} chars; limit {MAX_EMAIL_BODY_CHARS})."
        )

    from_value = config.get("from_email") or settings.DEFAULT_FROM_EMAIL
    from_email = str(resolve_value(from_value, context) or settings.DEFAULT_FROM_EMAIL)
    cc = _addresses(config.get("cc"), context)
    bcc = _addresses(config.get("bcc"), context)
    content_type = str(config.get("content_type", "plain")).lower()
    if content_type not in ("plain", "html"):
        raise NodeExecutionError("content_type must be 'plain' or 'html'.")

    try:
        if content_type == "html":
            plain = html_lib.unescape(re.sub(r"<[^>]+>", " ", body))
            plain = re.sub(r"\s+", " ", plain).strip() or "(HTML email)"
            message = EmailMultiAlternatives(
                subject, plain, from_email, recipients, cc=cc, bcc=bcc
            )
            message.attach_alternative(body, "text/html")
        else:
            message = EmailMultiAlternatives(
                subject, body, from_email, recipients, cc=cc, bcc=bcc
            )
        sent = message.send(fail_silently=False)
    except Exception as exc:
        raise NodeExecutionError(f"Could not send email: {exc}") from exc

    return {
        "ok": bool(sent),
        "sent": sent,
        "to": recipients,
        "cc": cc,
        "bcc": bcc,
        "subject": subject,
        "from": from_email,
        "content_type": content_type,
        "preview": body[:300],
    }


def execute_node(node, context: dict) -> dict:
    node_type = node.node_type
    config = node.configuration or {}
    if node_type == "manual_trigger":
        payload = config.get("payload", {})
        # merge runtime input over configured payload
        if isinstance(payload, dict) and isinstance(context.get("input"), dict):
            merged = {**payload, **context["input"]}
        else:
            merged = context.get("input") if context.get("input") is not None else payload
        return {"triggered": True, "payload": merged}
    if node_type == "http_request":
        return run_http_request(config, context)
    if node_type == "condition":
        result = eval_condition(config, context)
        return {"result": bool(result)}
    if node_type == "email_send":
        return run_email_send(config, context)
    raise NodeExecutionError(f"Unsupported node type: {node_type}")
