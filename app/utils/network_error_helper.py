# Adapted from fixed upstream e53420f; notification errors only.
from __future__ import annotations

import json

from dataclasses import dataclass

from enum import StrEnum

from typing import Callable, Literal, Optional

import requests

from PySide6.QtCore import QCoreApplication

TranslateFn = Callable[[str], str]

_NETWORK_ERROR_I18N_CONTEXT = ""

def network_error_tr(text: str) -> str:
    """翻译网络/更新/通知类 InfoBar 文案（与 i18n .ts 中空 context 一致）。"""
    return QCoreApplication.translate(_NETWORK_ERROR_I18N_CONTEXT, text)

NoticeSource = Literal[
    "dingtalk", "lark", "smtp", "wxpusher", "qywx", "gotify", "webhook", "onebot"
]

class NetworkErrorCategory(StrEnum):
    RATE_LIMIT = "rate_limit"
    SSL_ERROR = "ssl_error"
    TIMEOUT = "timeout"
    CONNECTION_ERROR = "connection_error"
    DNS_ERROR = "dns_error"
    HTTP_4XX = "http_4xx"
    HTTP_5XX = "http_5xx"
    RESPONSE_ERROR = "response_error"
    CONFIG_ERROR = "config_error"
    UNKNOWN = "unknown_network_error"

@dataclass(frozen=True)
class NetworkErrorInfo:
    category: NetworkErrorCategory
    level: Literal["warning", "error", "info"]
    user_message: str
    tech_tag: str
    log_message: str
    status: Literal["failed", "failed_info"] = "failed"

NOTICE_CHANNEL_LABELS: dict[str, str] = {
    "dingtalk": "DingTalk",
    "lark": "Lark",
    "smtp": "SMTP",
    "wxpusher": "WxPusher",
    "qywx": "WeCom",
    "gotify": "Gotify",
    "webhook": "Webhook",
    "onebot": "OneBot",
}

SEND_FUNC_TO_CHANNEL: dict[str, str] = {
    "dingtalk_send": "dingtalk",
    "lark_send": "lark",
    "SMTP_send": "smtp",
    "WxPusher_send": "wxpusher",
    "QYWX_send": "qywx",
    "gotify_send": "gotify",
    "webhook_send": "webhook",
    "onebot_send": "onebot",
}

_notice_error_context: dict[str, NetworkErrorInfo] = {}

def _default_tr(text: str) -> str:
    return network_error_tr(text)

def classify_request_exception(
    exc: BaseException,
    *,
    response: Optional[requests.Response] = None,
) -> NetworkErrorCategory:
    if isinstance(exc, requests.exceptions.SSLError):
        return NetworkErrorCategory.SSL_ERROR
    if isinstance(exc, requests.exceptions.Timeout):
        return NetworkErrorCategory.TIMEOUT
    if isinstance(exc, requests.exceptions.ConnectionError):
        exc_text = str(exc).lower()
        if "name or service not known" in exc_text or "getaddrinfo" in exc_text:
            return NetworkErrorCategory.DNS_ERROR
        return NetworkErrorCategory.CONNECTION_ERROR
    if isinstance(exc, requests.exceptions.HTTPError):
        status = exc.response.status_code if exc.response is not None else None
        if status == 403:
            return NetworkErrorCategory.RATE_LIMIT
        if status is not None and 400 <= status < 500:
            return NetworkErrorCategory.HTTP_4XX
        if status is not None and 500 <= status < 600:
            return NetworkErrorCategory.HTTP_5XX
        return NetworkErrorCategory.HTTP_4XX
    if response is not None:
        status = response.status_code
        if status == 403:
            return NetworkErrorCategory.RATE_LIMIT
        if 400 <= status < 500:
            return NetworkErrorCategory.HTTP_4XX
        if 500 <= status < 600:
            return NetworkErrorCategory.HTTP_5XX
    if isinstance(exc, (json.JSONDecodeError, ValueError, KeyError)):
        return NetworkErrorCategory.RESPONSE_ERROR
    return NetworkErrorCategory.UNKNOWN

def _tech_tag_for_category(category: NetworkErrorCategory) -> str:
    mapping = {
        NetworkErrorCategory.RATE_LIMIT: "403",
        NetworkErrorCategory.SSL_ERROR: "SSL",
        NetworkErrorCategory.TIMEOUT: "Timeout",
        NetworkErrorCategory.CONNECTION_ERROR: "Connection",
        NetworkErrorCategory.DNS_ERROR: "DNS",
        NetworkErrorCategory.HTTP_4XX: "HTTP 4xx",
        NetworkErrorCategory.HTTP_5XX: "HTTP 5xx",
        NetworkErrorCategory.RESPONSE_ERROR: "Response",
        NetworkErrorCategory.CONFIG_ERROR: "Config",
        NetworkErrorCategory.UNKNOWN: "Network",
    }
    return mapping.get(category, "Network")

def _append_tag(message: str, tech_tag: str) -> str:
    tag = tech_tag.strip()
    if not tag:
        return message
    return f"{message} ({tag})"

def _notice_message(
    channel: str,
    category: NetworkErrorCategory,
    tr: TranslateFn,
) -> str:
    label = NOTICE_CHANNEL_LABELS.get(channel, channel)
    if category == NetworkErrorCategory.SSL_ERROR:
        return tr(
            "{channel} send failed: SSL error. Check certificate or proxy settings."
        ).format(channel=label)
    if category == NetworkErrorCategory.TIMEOUT:
        return tr("{channel} send failed: request timed out. Check your network.").format(
            channel=label
        )
    if category == NetworkErrorCategory.DNS_ERROR:
        return tr(
            "{channel} send failed: domain could not be resolved. Check DNS settings."
        ).format(channel=label)
    if category == NetworkErrorCategory.CONNECTION_ERROR:
        return tr(
            "{channel} send failed: connection error. Check server address and network."
        ).format(channel=label)
    if category == NetworkErrorCategory.HTTP_4XX:
        return tr(
            "{channel} send failed: request rejected. Check URL, token, or webhook key."
        ).format(channel=label)
    if category == NetworkErrorCategory.HTTP_5XX:
        return tr(
            "{channel} send failed: remote service error. Try again later."
        ).format(channel=label)
    if category == NetworkErrorCategory.RESPONSE_ERROR:
        return tr(
            "{channel} send failed: invalid response from server. Check configuration."
        ).format(channel=label)
    return tr("{channel} send failed due to a network error.").format(channel=label)

def set_notice_error_context(channel: str, info: NetworkErrorInfo) -> None:
    _notice_error_context[channel] = info

def pop_notice_error_context(channel: str) -> NetworkErrorInfo | None:
    return _notice_error_context.pop(channel, None)

def channel_from_send_func(send_func_name: str) -> str:
    return SEND_FUNC_TO_CHANNEL.get(send_func_name, send_func_name)

def format_notice_result_message(
    send_func_name: str,
    error_code: int,
    tr: TranslateFn | None = None,
) -> str:
    translate = tr or _default_tr
    channel = channel_from_send_func(send_func_name)
    label = NOTICE_CHANNEL_LABELS.get(channel, channel)

    if error_code == 0:
        return translate("{channel} sent successfully.").format(channel=label)
    if error_code == 1:
        return translate("{channel} notifications are disabled.").format(channel=label)
    if error_code == 2:
        return translate("{channel}: required settings are empty.").format(channel=label)
    if error_code == 3:
        return translate("{channel}: invalid URL or parameter format.").format(channel=label)
    if error_code == 4:
        cached = pop_notice_error_context(channel)
        if cached is not None:
            return cached.user_message
        return translate("{channel} send failed due to a network error. (Network)").format(
            channel=label
        )
    if error_code == 5:
        return translate(
            "{channel} send failed: server returned an error. Check webhook or token."
        ).format(channel=label)
    if error_code == 7:
        return translate("{channel}: SMTP port must be a valid number. (Config)").format(
            channel=label
        )
    if error_code == 8:
        cached = pop_notice_error_context(channel)
        if cached is not None:
            return cached.user_message
        return translate(
            "{channel} SMTP connection failed. Check server address, port, and credentials. (Connection)"
        ).format(channel=label)
    return translate("{channel} send failed with an unknown error. (Unknown)").format(
        channel=label
    )


def normalize_network_error(
    exc: BaseException,
    *,
    source: NoticeSource | str,
    tr: TranslateFn | None = None,
    response: Optional[requests.Response] = None,
) -> NetworkErrorInfo:
    translate = tr or _default_tr
    category = classify_request_exception(exc, response=response)
    tech_tag = _tech_tag_for_category(category)
    return NetworkErrorInfo(
        category=category,
        level="warning",
        user_message=_append_tag(_notice_message(source, category, translate), tech_tag),
        tech_tag=tech_tag,
        # Exception URLs can contain channel credentials; log the type/category.
        log_message=f"[{source}] {category.value}: {type(exc).__name__}",
    )
