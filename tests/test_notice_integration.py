"""N1 notification contracts: AST-selected production code and fixed transports.

No app/Qt imports, QThread start, sockets, HTTP, SMTP, devices or filesystem data.
Only the source paths below are read. Image compression uses a fixed PIL model.
"""
import ast
import base64
import builtins
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from enum import IntEnum, StrEnum
import hashlib
import hmac
import html
from io import BytesIO
import json
from pathlib import Path
from queue import Queue
import re
import time
from types import SimpleNamespace
from typing import Callable, Literal, Optional
import urllib.parse
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]


def deny_import(name, *args, **kwargs):
    # CPython's regex replacement and strftime lazily request these stdlib
    # modules. Return the already imported objects without opening import access.
    if name == 're':
        return re
    if name == 'time':
        return time
    raise AssertionError('Unexpected extracted-code import: ' + name)


def load_source(relative, namespace, names=None):
    tree = ast.parse((ROOT / relative).read_text(encoding='utf-8'))
    selected = []
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if names is None:
            selected.append(node)
        elif isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name in names:
            selected.append(node)
        elif isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in names for t in node.targets):
            selected.append(node)
    if names is not None:
        found = {n.name for n in selected if isinstance(n, (ast.ClassDef, ast.FunctionDef))}
        found.update(t.id for n in selected if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name))
        assert found == names
    namespace.setdefault('__name__', __name__)
    namespace.setdefault('__builtins__', {**vars(builtins), '__import__': deny_import})
    exec(compile(ast.Module(body=selected, type_ignores=[]), relative, 'exec'), namespace)


def content_namespace():
    ns = dict(dataclass=dataclass, datetime=datetime, html=html, re=re,
              base64=base64, hashlib=hashlib, BytesIO=BytesIO)
    load_source('app/utils/notice_content.py', ns)
    load_source('app/utils/notice_image.py', ns)
    return ns


class FakeConfig:
    def __init__(self):
        self.values = {
            'Notice_Webhook_url': 'https://hook.invalid/events',
            'Notice_OneBot_url': 'http://onebot.invalid/api/',
            'Notice_OneBot_target_type': 'private', 'Notice_OneBot_target_id': '12345',
            'Notice_Gotify_priority': '2', 'Notice_Gotify_url': 'https://gotify.invalid/message',
            'Notice_DingTalk_url': 'https://oapi.dingtalk.com/robot/send?access_token=fixture',
            'Notice_Lark_url': 'https://open.feishu.cn/open-apis/bot/v2/hook/fixture',
            'Notice_SMTP_sever_port': '25', 'Notice_SMTP_user_name': 'sender@example.invalid',
            'Notice_SMTP_receive_mail': 'receiver@example.invalid',
            'Notice_SMTP_sever_address': 'smtp.invalid',
        }
    def __getattr__(self, name):
        return name
    def get(self, key):
        return self.values.get(key, False if key.endswith('_status') else '')
    def set(self, key, value):
        self.values[key] = value


class FakeQtThread:
    def __init__(self):
        self.started = 0
    def setObjectName(self, name):
        pass
    def isRunning(self):
        return self.started > 0
    def start(self):
        self.started += 1
    def quit(self):
        pass
    def wait(self, timeout):
        return True
    def terminate(self):
        raise AssertionError('No termination expected')
    def msleep(self, duration):
        raise AssertionError('Queue test must stop before an idle polling sleep')


@pytest.fixture
def notice():
    ns = content_namespace()
    class ConnectionError(Exception):
        pass
    class Timeout(Exception):
        pass
    class SSLError(Exception):
        pass
    class HTTPError(Exception):
        response = None
    exceptions = SimpleNamespace(ConnectionError=ConnectionError, Timeout=Timeout,
                                  SSLError=SSLError, HTTPError=HTTPError)
    requests = SimpleNamespace(post=Mock(side_effect=AssertionError('Transport not configured')),
                               exceptions=exceptions, Response=object)
    clock = SimpleNamespace(time=lambda: 0, sleep=Mock(), strftime=lambda *a: 'fixed', localtime=lambda *a: None)
    config = FakeConfig()
    smtp_client = SimpleNamespace(login=Mock(), sendmail=Mock(), quit=Mock())
    ns.update(requests=requests, json=json, StrEnum=StrEnum, Callable=Callable, Literal=Literal,
              Optional=Optional, QCoreApplication=SimpleNamespace(translate=lambda context, text: text))
    load_source('app/utils/network_error_helper.py', ns)
    ns.update(cfg=config, logger=Mock(), IntEnum=IntEnum, time=clock, hmac=hmac,
              urllib=urllib, MIMEImage=MIMEImage, MIMEMultipart=MIMEMultipart, MIMEText=MIMEText,
              smtplib=SimpleNamespace(SMTP=Mock(return_value=smtp_client), SMTP_SSL=Mock(return_value=smtp_client)),
              QThread=FakeQtThread, Queue=Queue, threading=SimpleNamespace(Lock=nullcontext),
              crypto_manager=SimpleNamespace(decrypt_payload=lambda text: b'fixture-token'),
              signalBus=SimpleNamespace(notice_finished=SimpleNamespace(emit=Mock()),
                                        info_bar_requested=SimpleNamespace(emit=Mock())))
    classes = {'DingTalk', 'Lark', 'SMTP', 'WxPusher', 'QYWX', 'Gotify', 'Webhook', 'OneBot'}
    functions = {'_notice_tr', '_normalize_message_dict', '_truncate_utf8', 'decode_key',
                 'dingtalk_send', 'lark_send', 'SMTP_send', 'WxPusher_send', 'QYWX_send',
                 'gotify_send', 'webhook_send', 'onebot_send', 'should_send_notice',
                 'broadcast_enabled_notices', 'send_notice', 'send_all_enabled_channels'}
    load_source('app/utils/notice.py', ns, classes | functions | {
        'NoticeErrorCode', 'NoticeTiming', 'NoticeSendThread', 'NOTICE_CHANNEL_STATUS', 'NOTICE_EVENT_CONFIG'})
    for name in classes:
        ns[{'DingTalk': 'dingtalk', 'Lark': 'lark', 'SMTP': 'smtp', 'WxPusher': 'wxpusher',
            'QYWX': 'qywx', 'Gotify': 'gotify', 'Webhook': 'webhook', 'OneBot': 'onebot'}[name]] = ns[name]()
    ns['send_thread'] = SimpleNamespace(add_task=Mock())
    return SimpleNamespace(ns=ns, cfg=config, http=requests, smtp=smtp_client)


def message(notice, image=False):
    return notice.ns['build_custom_message']('Title <&>', 'body\n[next]', timestamp='fixed',
                                            image_bytes=b'png fixture' if image else None).as_message_dict()


def response(status=200, data=None):
    return SimpleNamespace(status_code=status, text='fixture', json=Mock(return_value=data or {}))


@pytest.mark.parametrize('kind', ['build_simple_message', 'build_custom_message', 'build_log_summary'])
def test_content_formats_share_timestamp_and_escape_html(kind):
    ns = content_namespace()
    payload = ns[kind]('<title>', '[12:00][ERROR]<script>&', timestamp='fixed', image_bytes=b'image')
    assert payload.plain_text.startswith('fixed: ')
    assert '<script>' not in payload.html_body and '&lt;script&gt;' in payload.html_body
    assert '&lt;title&gt;' in payload.html_body
    assert payload.as_message_dict()['image_bytes'] == b'image'
    assert 'markdown' in payload.as_message_dict()


def test_image_encoding_uses_bytes_and_detects_jpeg_without_import():
    ns = content_namespace()
    encoded = ns['encode_image_payload'](b'\xff\xd8\xfffixture')
    assert encoded.filename == 'screenshot.jpg'
    assert encoded.base64_data == base64.b64encode(encoded.data).decode('ascii')
    assert encoded.md5 == hashlib.md5(encoded.data).hexdigest()
    assert encoded.data_uri.startswith('data:image/jpeg;base64,')


def test_oversized_image_compresses_using_only_fixed_pil_model():
    ns = content_namespace()
    class Image:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def convert(self, mode): return self
        def save(self, stream, **kwargs): stream.write(b'\xff\xd8\xffsmall')
    imports = []
    def fake_import(name, *args, **kwargs):
        imports.append(name)
        assert name == 'PIL'
        return SimpleNamespace(Image=SimpleNamespace(open=lambda stream: Image()))
    ns['__builtins__']['__import__'] = fake_import
    assert ns['compress_for_notice'](b'x' * 100, max_bytes=20) == b'\xff\xd8\xffsmall'
    assert imports == ['PIL']


@pytest.mark.parametrize('status', [200, 201, 204])
def test_webhook_json_success_and_bearer(notice, status):
    notice.cfg.values['Notice_Webhook_token'] = 'encrypted'
    notice.http.post.side_effect = None
    notice.http.post.return_value = response(status)
    assert notice.ns['webhook_send'](message(notice, True), True) == 0
    kwargs = notice.http.post.call_args.kwargs
    assert kwargs['headers']['Authorization'] == 'Bearer fixture-token'
    assert kwargs['timeout'] == 15
    assert {'title', 'message', 'text', 'html', 'markdown', 'image_base64', 'image_md5', 'image_content_type'} <= kwargs['json'].keys()


@pytest.mark.parametrize('status', [400, 413, 415, 422])
def test_webhook_image_fallback_uses_multipart_without_json_header(notice, status):
    notice.http.post.side_effect = [response(status), response(204)]
    assert notice.ns['webhook_send'](message(notice, True), True) == 0
    kwargs = notice.http.post.call_args.kwargs
    assert kwargs['files']['image'][1] == b'png fixture'
    assert 'Content-Type' not in kwargs['headers'] and 'json' not in kwargs


@pytest.mark.parametrize('image,status', [(False, 415), (True, 500)])
def test_webhook_does_not_retry_non_image_or_server_errors(notice, image, status):
    notice.http.post.side_effect = None
    notice.http.post.return_value = response(status)
    assert notice.ns['webhook_send'](message(notice, image), True) == 5
    notice.http.post.assert_called_once()


@pytest.mark.parametrize('target,field,endpoint', [('private','user_id','send_private_msg'), ('group','group_id','send_group_msg')])
def test_onebot_target_and_segment_images(notice, target, field, endpoint):
    notice.cfg.values.update(Notice_OneBot_target_type=target, Notice_OneBot_token='encrypted')
    notice.http.post.side_effect = None
    notice.http.post.return_value = response(data={'status':'ok','retcode':0})
    assert notice.ns['onebot_send'](message(notice, True), True) == 0
    kwargs = notice.http.post.call_args.kwargs
    assert kwargs['url'] == 'http://onebot.invalid/api/' + endpoint
    assert kwargs['json'][field] == 12345
    assert [s['type'] for s in kwargs['json']['message']] == ['text','image']
    assert kwargs['json']['message'][1]['data']['file'].startswith('base64://')
    assert kwargs['headers']['Authorization'] == 'Bearer fixture-token'


@pytest.mark.parametrize('status,data', [(200,{'status':'failed','retcode':1}), (500,{'status':'ok','retcode':0}), (200,['bad'])])
def test_onebot_rejects_api_and_http_failure(notice, status, data):
    notice.http.post.side_effect = None
    notice.http.post.return_value = response(status, data)
    assert notice.ns['onebot_send'](message(notice), True) == 5


@pytest.mark.parametrize('key,value,code', [('Notice_Webhook_url','',2), ('Notice_Webhook_url','file://bad',3),
                                         ('Notice_OneBot_url','',2), ('Notice_OneBot_target_id','bad',3)])
def test_new_channel_invalid_configuration_never_posts(notice, key, value, code):
    notice.cfg.values[key] = value
    sender = 'webhook_send' if 'Webhook' in key else 'onebot_send'
    assert notice.ns[sender](message(notice), True) == code
    notice.http.post.assert_not_called()


@pytest.mark.parametrize('sender', ['dingtalk_send','lark_send','SMTP_send','WxPusher_send','QYWX_send','gotify_send','webhook_send','onebot_send'])
def test_disabled_channels_never_reach_transports(notice, sender):
    assert notice.ns[sender](message(notice), False) == 1
    notice.http.post.assert_not_called()
    notice.smtp.sendmail.assert_not_called()


def test_existing_channel_formats_and_email_inline_attachment(notice):
    msg = message(notice, True)
    assert notice.ns['dingtalk'].msg(msg)['msgtype'] == 'markdown'
    assert notice.ns['lark'].msg(msg)['msg_type'] == 'interactive'
    assert notice.ns['wxpusher'].msg(msg)['contentType'] == 2
    assert 'data:image/png;base64,' in notice.ns['wxpusher'].msg(msg)['content']
    assert notice.ns['qywx'].msg(msg)['msgtype'] == 'markdown'
    assert notice.ns['gotify'].msg(msg)['message'] == msg['text']
    mail = notice.ns['smtp'].msg(msg)
    assert mail.get_content_subtype() == 'related'
    assert [p.get_content_disposition() for p in mail.get_payload()] == [None,'inline','attachment']
    assert 'cid:screenshot' in mail.get_payload()[0].get_payload(decode=True).decode('utf-8')


def test_smtp_sends_using_fixed_client_and_closes_it(notice):
    assert notice.ns['SMTP_send'](message(notice), True) == 0
    notice.smtp.login.assert_called_once()
    notice.smtp.sendmail.assert_called_once()
    notice.smtp.quit.assert_called_once()


def test_qywx_body_then_image_and_size_limit(notice):
    notice.cfg.values['Notice_QYWX_key'] = 'encrypted'
    notice.http.post.side_effect = [response(data={'errcode':0}), response(data={'errcode':0})]
    assert notice.ns['QYWX_send'](message(notice, True), True) == 0
    assert [c.kwargs['json']['msgtype'] for c in notice.http.post.call_args_list] == ['markdown','image']
    notice.ns['encode_image_payload'] = lambda data: SimpleNamespace(data=b'x' * (notice.ns['DEFAULT_MAX_IMAGE_BYTES'] + 1))
    assert notice.ns['qywx'].image_msg(b'fixture') is None


def test_error_context_is_read_without_echoing_url_credentials(notice):
    error = notice.http.exceptions.Timeout('https://secret.invalid/?token=secret')
    notice.http.post.side_effect = error
    assert notice.ns['webhook_send'](message(notice), True) == 4
    result = notice.ns['format_notice_result_message']('webhook_send', 4)
    assert 'timed out' in result
    assert not notice.ns['_notice_error_context']
    assert 'token=secret' not in str(notice.ns['logger'].mock_calls)


def test_events_and_custom_broadcast_use_same_queue_contract(notice):
    notice.cfg.values.update(when_post_task=True, Notice_OneBot_status=True, Notice_Gotify_status=True)
    notice.ns['send_notice'](notice.ns['NoticeTiming'].WHEN_POST_TASK, 'Logs', '[12:00][ERROR]bad', b'img')
    queued = notice.ns['send_thread'].add_task.call_args_list
    assert [c.args[0] for c in queued] == ['gotify','onebot']
    assert all(c.args[2] is True and c.args[1]['image_bytes'] == b'img' for c in queued)
    assert '<strong' in queued[0].args[1]['html']
    notice.ns['send_thread'].add_task.reset_mock()
    notice.ns['send_notice'](notice.ns['NoticeTiming'].WHEN_FLOW_STARTED, 'Title', 'Body')
    notice.ns['send_thread'].add_task.assert_not_called()
    notice.ns['send_all_enabled_channels']('Custom', '<tag>', b'img')
    assert '&lt;tag&gt;' in notice.ns['send_thread'].add_task.call_args.args[1]['html']


def test_queue_executes_one_fake_sender_and_drains_for_exit_wait(notice):
    worker = notice.ns['NoticeSendThread']()
    captured = []
    def fake_sender(msg, enabled):
        captured.append(msg)
        worker._stop_flag = True
        return notice.ns['NoticeErrorCode'].SUCCESS
    worker.notice_mapping = {'fixture': fake_sender}
    worker.add_task('fixture', {'title':'Title','text':'Body'}, True)
    assert worker.started == 1 and not worker.is_idle()
    worker.run()
    assert worker.is_idle() and worker.queue.unfinished_tasks == 0
    assert 'html' in captured[0] and 'markdown' in captured[0]
    assert worker.wait_until_idle(5) is True
    notice.ns['time'].sleep.assert_called_once_with(0.05)
    notice.ns['signalBus'].notice_finished.emit.assert_called_once_with(0,'fake_sender')


def test_queue_failure_still_finishes_task_and_clears_active_count(notice):
    worker = notice.ns['NoticeSendThread']()
    def failed_sender(msg, enabled):
        worker._stop_flag = True
        raise ValueError('fixture')
    worker.notice_mapping = {'fixture': failed_sender}
    worker.add_task('fixture', {'title':'Title','text':'Body'}, True)
    worker.run()
    assert worker.is_idle() and worker.queue.unfinished_tasks == 0
    notice.ns['signalBus'].notice_finished.emit.assert_called_once_with(6,'failed_sender')


def extract_dialog_methods(owner_name, names, namespace):
    tree = ast.parse((ROOT / 'app/view/setting_interface/widget/NoticeType.py').read_text(encoding='utf-8'))
    owner = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == owner_name)
    methods = [n for n in owner.body if isinstance(n, ast.FunctionDef) and n.name in names]
    assert {n.name for n in methods} == names
    cls = ast.ClassDef(name=owner_name, bases=[], keywords=[], body=methods, decorator_list=[])
    exec(compile(ast.fix_missing_locations(ast.Module(body=[cls], type_ignores=[])), 'notice_dialog_methods', 'exec'), namespace)
    return namespace[owner_name]


@pytest.mark.parametrize('channel', ['Webhook','OneBot'])
def test_dialog_saves_encrypted_token_and_current_target_without_ui(notice, channel):
    ns = notice.ns
    ns['crypto_manager'] = SimpleNamespace(encrypt_payload=lambda text: ('sealed:' + text).encode(),
                                            decrypt_payload=lambda text: text.removeprefix('sealed:').encode())
    ns['InvalidToken'] = type('InvalidToken', (Exception,), {})
    base = extract_dialog_methods('BaseNoticeType', {'encrypt_key','decode_key'}, ns)()
    cls = extract_dialog_methods(channel + 'NoticeType', {'save_fields'}, ns)
    widget = cls()
    widget.encrypt_key = base.encrypt_key
    lower = channel.lower()
    for field, value in [('url',' https://endpoint.invalid/ '), ('token','secret')]:
        setattr(widget, lower + '_' + field + '_input', SimpleNamespace(text=lambda value=value: value))
    setattr(widget, lower + '_status_switch', SimpleNamespace(isChecked=lambda: True))
    if channel == 'OneBot':
        widget.onebot_target_type_combo = SimpleNamespace(currentData=lambda: 'group')
        widget.onebot_target_id_input = SimpleNamespace(text=lambda: ' 12345 ')
    widget.save_fields()
    assert notice.cfg.get('Notice_' + channel + '_token') == 'sealed:secret'
    assert notice.cfg.get('Notice_' + channel + '_status') is True
    assert base.decode_key(lower) == 'secret'
    if channel == 'OneBot':
        assert notice.cfg.get('Notice_OneBot_target_type') == 'group'
        assert notice.cfg.get('Notice_OneBot_target_id') == '12345'


def test_test_button_saves_current_edits_before_enqueuing(notice):
    cls = extract_dialog_methods('BaseNoticeType', {'on_test'}, notice.ns)
    widget = cls()
    events = []
    widget.save_fields = lambda: events.append('save')
    widget.notice_type = 'OneBot'
    widget.testButton = SimpleNamespace(setEnabled=Mock())
    notice.ns['send_thread'].add_task.side_effect = lambda *a: events.append('queue')
    widget.on_test()
    assert events == ['save','queue']
    assert notice.ns['send_thread'].add_task.call_args.args[0] == 'onebot'
    widget.testButton.setEnabled.assert_called_once_with(False)


def test_setting_cards_have_creation_signal_and_status_seams():
    source = (ROOT / 'app/view/setting_interface/setting_interface.py').read_text(encoding='utf-8')
    tree = ast.parse(source)
    owner = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'SettingInterface')
    methods = {n.name: ast.get_source_segment(source,n) for n in owner.body if isinstance(n,ast.FunctionDef)}
    for channel in ('webhook','onebot'):
        assert channel + '_noticeTypeCard' in methods['initialize_notice_settings']
        assert channel + '_noticeTypeCard.clicked.connect' in methods['connect_notice_card_clicked']
        assert channel + '_noticeTypeCard.setContent' in methods['_update_notice_card_status']
        assert '_on_' + channel + '_notice_clicked' in methods
    assert 'notice_send_format' not in methods['initialize_notice_settings']
